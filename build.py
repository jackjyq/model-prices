#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml", "markdown"]
# ///
"""Build a static HTML table of LLM prices in CNY from config.yaml.

Price data comes from https://github.com/wakamex/model-prices (published snapshot).
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import markdown
import yaml

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.yaml"
PROVIDERS_PATH = ROOT / "providers.md"
OUTPUT_PATH = ROOT / "public" / "index.html"

SNAPSHOT_INDEX = "https://raw.githubusercontent.com/wakamex/model-prices/data/v2/latest.json"
SNAPSHOT_URL = "https://raw.githubusercontent.com/wakamex/model-prices/data/v2/{sha}.json"


class BuildError(Exception):
    """A build failure with a message meant for the user."""


def fetch_bytes(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read()


def parse_time(value: str | None) -> datetime:
    """Parse an ISO time; a missing start means the beginning of time."""
    if not value:
        return datetime.min.replace(tzinfo=timezone.utc)
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def load_snapshot(path: str | None) -> tuple[dict, str]:
    """Return (snapshot, published_at). `path` reads a local snapshot JSON."""
    if path:
        snapshot = json.loads(Path(path).read_text(encoding="utf-8"))
        updated = snapshot.get("updated_at", "")
    else:
        index = json.loads(fetch_bytes(SNAPSHOT_INDEX))
        expected = index["sha256"]
        data = fetch_bytes(SNAPSHOT_URL.format(sha=expected))
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected:
            raise BuildError(f"快照校验失败：期望 {expected}，实际 {actual}")
        snapshot = json.loads(data)
        updated = index.get("published_at", snapshot.get("updated_at", ""))
    if snapshot.get("schema") != 2:
        raise BuildError(f"不支持的快照 schema：{snapshot.get('schema')}（需要 2）")
    if not isinstance(snapshot.get("prices"), dict):
        raise BuildError("快照缺少 prices 字段")
    return snapshot, updated


def current_rates(entries: dict, now: datetime) -> dict | None:
    """The standard rates in effect now, from the model's price timeline."""
    best: tuple[datetime, dict] | None = None
    for entry in entries.get("standard", []):
        rates = entry.get("rates")
        if not rates:
            continue
        start = parse_time(entry.get("start"))
        if start <= now and (best is None or start > best[0]):
            best = (start, rates)
    return best[1] if best else None


def money(usd: float, rate: float) -> str:
    """Format a USD price as CNY, trimming trailing zeros."""
    value = usd * rate
    if value == 0:
        return "免费"
    if value >= 1:
        text = f"{value:.2f}"
    elif value >= 0.1:
        text = f"{value:.3f}"
    elif value >= 0.01:
        text = f"{value:.4f}"
    else:
        text = f"{value:.5f}"
    return text.rstrip("0").rstrip(".")


def tier_note(tiers: list[dict], rate: float) -> str:
    """Tooltip text for the long-context column."""
    parts = []
    for tier in sorted(tiers, key=lambda item: item.get("above", 0)):
        above = tier.get("above")
        if above is None:
            continue
        prices = []
        if tier.get("input") is not None:
            prices.append(f"输入 ¥{money(tier['input'], rate)}")
        if tier.get("cache_read") is not None:
            prices.append(f"缓存输入 ¥{money(tier['cache_read'], rate)}")
        if tier.get("output") is not None:
            prices.append(f"输出 ¥{money(tier['output'], rate)}")
        if prices:
            parts.append(f"超过 {above // 1000:,}K tokens：{'，'.join(prices)}")
    return "；".join(parts)


def active_schedule(snapshot: dict, provider: str, model: str, now: datetime) -> dict | None:
    """The time-of-day pricing schedule in effect now for this model, if any."""
    best: tuple[datetime, dict] | None = None
    for schedule in snapshot.get("schedules", {}).get("schedule", []):
        if schedule.get("provider") != provider:
            continue
        start = parse_time(schedule.get("valid_from"))
        until = schedule.get("valid_until")
        if start > now or (until and parse_time(until) <= now):
            continue
        pattern = schedule.get("models")
        if pattern and not re.search(pattern, model):
            continue
        if best is None or start > best[0]:
            best = (start, schedule)
    return best[1] if best else None


PRICE_FIELDS = ("input", "output", "cache_read", "cache_write", "cache_read_explicit")


def scaled_rates(rates: dict, factor: float) -> dict:
    """Rates with every token price multiplied by a factor (peak or off-peak pricing)."""
    scaled = dict(rates)
    for key in PRICE_FIELDS:
        if rates.get(key) is not None:
            scaled[key] = rates[key] * factor
    if rates.get("tiers"):
        scaled["tiers"] = [
            {**tier, **{key: tier[key] * factor for key in PRICE_FIELDS
                        if tier.get(key) is not None}}
            for tier in rates["tiers"]
        ]
    return scaled


def collect_rows(config: dict, snapshot: dict, now: datetime) -> list[dict]:
    selected = config.get("models") or {}
    prices = snapshot.get("prices", {})
    rows = []
    seen: set[tuple[str, str]] = set()
    for provider, models in selected.items():
        if not models:
            continue
        provider_prices = prices.get(provider, {})
        for model in models:
            model = str(model)
            key = (str(provider), model)
            if key in seen:
                print(f"warning: {provider}/{model} 重复配置，已忽略", file=sys.stderr)
                continue
            seen.add(key)
            entries = provider_prices.get(model)
            if not entries:
                print(f"warning: {provider}/{model} 不在价格数据中，已跳过", file=sys.stderr)
                continue
            rates = current_rates(entries, now)
            if not rates:
                print(f"warning: {provider}/{model} 没有可用价格，已跳过", file=sys.stderr)
                continue
            schedule = active_schedule(snapshot, str(provider), model, now)
            if schedule and schedule.get("peak_multiplier") is not None:
                # 基准价为闲时价，峰时价 = 基准价 × 倍率
                factor = float(schedule["peak_multiplier"])
                rows.append({"provider": str(provider), "model": model,
                             "display": f"{model}（闲）", "rates": rates})
                rows.append({"provider": str(provider), "model": model,
                             "display": f"{model}（峰）", "rates": scaled_rates(rates, factor)})
            elif schedule and schedule.get("off_peak_multiplier", {}).get(model) is not None:
                # 基准价为峰时价，闲时价 = 基准价 × 折扣倍率
                factor = float(schedule["off_peak_multiplier"][model])
                rows.append({"provider": str(provider), "model": model,
                             "display": f"{model}（峰）", "rates": rates})
                rows.append({"provider": str(provider), "model": model,
                             "display": f"{model}（闲）", "rates": scaled_rates(rates, factor)})
            else:
                rows.append({"provider": str(provider), "model": model,
                             "display": model, "rates": rates})
    rows.sort(key=lambda row: (
        row["rates"].get("input") or 0,
        row["rates"].get("output") or 0,
        row["model"].lower(),
    ))
    return rows


def effective_price(rates: dict, field: str) -> tuple[float | None, bool]:
    """The price shown for a column, and whether it falls back to the input price.

    model-prices bills a cache read or cache write with no stated price at the input price.
    """
    value = rates.get(field)
    if value is not None:
        return value, False
    if field in ("cache_read", "cache_write") and rates.get("input") is not None:
        return rates["input"], True
    return None, False


def price_cell(rates: dict, field: str, rate: float) -> str:
    usd, fallback = effective_price(rates, field)
    if usd is None:
        return '<td class="num muted">-</td>'
    if fallback:
        return (
            '<td class="num derived" title="未单独定价，按输入价计费">'
            f"{html.escape(money(usd, rate))}</td>"
        )
    return f'<td class="num">{html.escape(money(usd, rate))}</td>'


def render_html(rows: list[dict], rate: float, updated: str, providers_html: str = "") -> str:
    body = []
    for row in rows:
        rates = row["rates"]
        tiers = rates.get("tiers") or []
        thresholds = [tier["above"] for tier in tiers if tier.get("above")]
        if thresholds:
            above = min(thresholds)
            note = tier_note(tiers, rate)
            longer = (
                f'<td class="num" title="{html.escape(note)}">&gt; {above // 1000:,}K</td>'
                if note else f'<td class="num">&gt; {above // 1000:,}K</td>'
            )
        else:
            longer = '<td class="num muted">-</td>'
        since = (rates.get("valid_from") or "")[:10]
        body.append(
            "<tr>"
            f'<td><span class="model">{html.escape(row["display"])}</span>'
            f'<span class="provider">{html.escape(row["provider"])}</span></td>'
            f'{price_cell(rates, "input", rate)}'
            f'{price_cell(rates, "cache_read", rate)}'
            f'{price_cell(rates, "cache_write", rate)}'
            f'{price_cell(rates, "output", rate)}'
            f"{longer}"
            f'<td class="num muted">{html.escape(since) if since else "-"}</td>'
            "</tr>"
        )

    if body:
        table_html = (
            '<div class="table-wrap"><table>\n'
            "<thead><tr><th>模型</th><th>输入</th><th>缓存输入</th><th>缓存写入</th>"
            "<th>输出</th><th>长上下文</th><th>生效日期</th></tr></thead>\n"
            "<tbody>\n" + "\n".join(body) + "\n</tbody>\n</table></div>"
        )
    else:
        table_html = '<p class="empty">配置中没有启用的模型，请编辑 config.yaml 取消注释想要展示的模型。</p>'

    updated_text = ""
    if updated:
        dt = parse_time(updated)
        updated_text = f"（数据更新于 {dt.strftime('%Y-%m-%d %H:%M')} UTC）"
    rate_text = f"{rate:g}"
    providers_section = (
        f'<section class="providers">{providers_html}</section>' if providers_html else ""
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>大模型价格表</title>
<style>
:root {{
  color-scheme: light dark;
  --bg: #f6f7f9; --card: #fff; --text: #1f2328; --muted: #656d76;
  --border: #d8dee4; --head: #f0f3f6; --hover: #f6f8fa; --accent: #0969da;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #0d1117; --card: #161b22; --text: #e6edf3; --muted: #8b949e;
    --border: #30363d; --head: #1c2128; --hover: #1f2630; --accent: #58a6ff;
  }}
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; background: var(--bg); color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans SC",
    "PingFang SC", "Microsoft YaHei", sans-serif;
  line-height: 1.5;
}}
main {{ max-width: 1080px; margin: 0 auto; padding: 2rem 1rem 3rem; }}
h1 {{ font-size: 1.5rem; margin: 0 0 .35rem; }}
.subtitle {{ margin: 0 0 1.25rem; color: var(--muted); font-size: .9rem; }}
.table-wrap {{
  overflow-x: auto; background: var(--card);
  border: 1px solid var(--border); border-radius: 10px;
}}
table {{ width: 100%; border-collapse: collapse; font-size: .92rem; }}
th, td {{
  padding: .6rem .75rem; border-bottom: 1px solid var(--border);
  text-align: right; white-space: nowrap;
}}
th:first-child, td:first-child {{ text-align: left; white-space: normal; }}
thead th {{ background: var(--head); font-weight: 600; }}
tbody tr:last-child td {{ border-bottom: none; }}
tbody tr:hover {{ background: var(--hover); }}
.model {{ font-weight: 600; }}
.provider {{ display: block; font-size: .8rem; color: var(--muted); font-weight: 400; }}
.num {{ font-variant-numeric: tabular-nums; }}
.derived {{
  text-decoration: underline dotted; text-underline-offset: 3px; cursor: help;
}}
.providers {{
  margin-top: 1.25rem; padding: 1rem 1.25rem; background: var(--card);
  border: 1px solid var(--border); border-radius: 10px; font-size: .92rem;
}}
.providers h2 {{ font-size: 1.15rem; margin: 0 0 .75rem; }}
.providers .table-wrap {{ border: none; border-radius: 0; background: transparent; }}
.providers th, .providers td {{
  text-align: left; white-space: nowrap; padding: .5rem .6rem;
}}
.providers th:first-child, .providers td:first-child {{ white-space: nowrap; }}
.providers th:last-child, .providers td:last-child {{ white-space: normal; overflow-wrap: anywhere; }}
.providers code {{
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: .85em; background: var(--head); padding: .1rem .35rem; border-radius: 4px;
}}
.muted {{ color: var(--muted); }}
.empty {{ color: var(--muted); padding: 1.5rem; background: var(--card);
  border: 1px solid var(--border); border-radius: 10px; }}
footer {{ margin-top: 1rem; font-size: .8rem; color: var(--muted); }}
a {{ color: var(--accent); text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
</style>
</head>
<body>
<main>
  <header>
    <h1>大模型价格表</h1>
    <p class="subtitle">单位：人民币元 / 百万 tokens · 按 1 USD = {rate_text} CNY 换算 · 按输入价格从低到高排序 · 分时段计价的模型分别列出闲时和峰时</p>
  </header>
  {table_html}
  {providers_section}
  <footer>
    <p>价格数据：<a href="https://github.com/wakamex/model-prices">wakamex/model-prices</a>{updated_text}
       · 汇率：1 USD = {rate_text} CNY</p>
  </footer>
</main>
</body>
</html>
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(CONFIG_PATH), help="配置文件路径")
    parser.add_argument("--output", default=str(OUTPUT_PATH), help="输出 HTML 路径")
    parser.add_argument("--snapshot", help="本地 snapshot JSON 路径（默认在线下载最新数据）")
    args = parser.parse_args(argv)

    try:
        config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as error:
        parser.error(f"无法读取配置文件：{error}")
    if not isinstance(config, dict):
        parser.error("config.yaml 格式错误：顶层应为映射")
    if not isinstance(config.get("models") or {}, dict):
        parser.error("config.yaml 格式错误：models 应为按厂商分组的映射")
    try:
        rate = float(config.get("exchange_rate", 7.2))
    except (TypeError, ValueError):
        parser.error("exchange_rate 必须是数字")
    if not math.isfinite(rate) or rate <= 0:
        parser.error("exchange_rate 必须是大于 0 的有限数字")

    try:
        snapshot, updated = load_snapshot(args.snapshot)
    except (BuildError, OSError, ValueError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 1
    rows = collect_rows(config, snapshot, datetime.now(timezone.utc))

    providers_md = PROVIDERS_PATH.read_text(encoding="utf-8") if PROVIDERS_PATH.exists() else ""
    providers_html = (
        markdown.markdown(providers_md, extensions=["tables"])
        .replace("<table>", '<div class="table-wrap"><table>')
        .replace("</table>", "</table></div>")
        if providers_md.strip() else ""
    )

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_html(rows, rate, updated, providers_html), encoding="utf-8")
    print(f"已生成 {output}（{len(rows)} 个模型，汇率 1 USD = {rate:g} CNY）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
