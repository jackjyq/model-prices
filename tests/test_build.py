#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml", "markdown"]
# ///
"""Tests for build.py. Run with: uv run tests/test_build.py"""

from __future__ import annotations

import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import build

NOW = datetime(2026, 12, 25, tzinfo=timezone.utc)


def make_snapshot(schema: int = 2) -> dict:
    return {
        "schema": schema,
        "updated_at": "2026-12-25T00:00:00Z",
        "prices": {
            "deepseek": {
                "deepseek-flash": {
                    "standard": [
                        {
                            "start": None,
                            "rates": {
                                "input": 0.15,
                                "output": 0.6,
                                "cache_read": 0.003,
                                "valid_from": "2026-09-10T00:00:00Z",
                            },
                        },
                        {
                            "start": "2027-01-01T00:00:00Z",
                            "rates": {
                                "input": 9.0,
                                "output": 9.0,
                                "cache_read": 0.03,
                                "valid_from": "2027-01-01T00:00:00Z",
                            },
                        },
                    ]
                }
            },
            "openai": {
                "gpt-test": {
                    "standard": [
                        {
                            "start": None,
                            "rates": {
                                "input": 1.0,
                                "output": 4.0,
                                "valid_from": "2026-01-01T00:00:00Z",
                                "tiers": [
                                    {"above": 272000, "input": 2.0, "output": 8.0},
                                ],
                            },
                        }
                    ]
                }
            },
            "acme": {
                "edge-model": {
                    "standard": [
                        {
                            "start": None,
                            "rates": {
                                "input": 2.0,
                                "output": 6.0,
                                "valid_from": "2026-01-01T00:00:00Z",
                                "tiers": [{"input": 3.0}],
                            },
                        }
                    ]
                }
            },
        },
        "schedules": {
            "schedule": [
                {
                    "provider": "deepseek",
                    "valid_from": "2026-08-16T00:00:00Z",
                    "peak_multiplier": 2.0,
                    "peak_hours_utc": [["01:00", "04:00"]],
                    "weekdays_only": True,
                }
            ]
        },
    }


class BuildTests(unittest.TestCase):
    def test_money_format(self):
        self.assertEqual(build.money(0, 7.2), "免费")
        self.assertEqual(build.money(0.15, 7.2), "1.08")
        self.assertEqual(build.money(0.003, 7.2), "0.0216")
        self.assertEqual(build.money(0.0028, 7.2), "0.0202")

    def test_current_rates_ignores_future_prices(self):
        entries = make_snapshot()["prices"]["deepseek"]["deepseek-flash"]
        self.assertEqual(build.current_rates(entries, NOW)["input"], 0.15)
        future = datetime(2027, 1, 2, tzinfo=timezone.utc)
        self.assertEqual(build.current_rates(entries, future)["input"], 9.0)

    def test_peak_schedule_splits_off_peak_and_peak_rows(self):
        rows = build.collect_rows(
            {"models": {"deepseek": ["deepseek-flash"]}}, make_snapshot(), NOW
        )
        self.assertEqual(
            [row["display"] for row in rows],
            ["deepseek-flash（闲）", "deepseek-flash（峰）"],
        )
        self.assertEqual(rows[0]["rates"]["input"], 0.15)
        self.assertAlmostEqual(rows[1]["rates"]["input"], 0.3)
        self.assertAlmostEqual(rows[1]["rates"]["cache_read"], 0.006)

    def test_off_peak_schedule_splits_peak_and_off_peak_rows(self):
        snapshot = make_snapshot()
        snapshot["schedules"]["schedule"] = [
            {
                "provider": "deepseek",
                "valid_from": "2026-01-01T00:00:00Z",
                "off_peak_multiplier": {"deepseek-flash": 0.5},
                "off_peak_hours_utc": [["16:30", "00:30"]],
            }
        ]
        rows = build.collect_rows(
            {"models": {"deepseek": ["deepseek-flash"]}}, snapshot, NOW
        )
        self.assertEqual(
            [row["display"] for row in rows],
            ["deepseek-flash（闲）", "deepseek-flash（峰）"],
        )
        self.assertAlmostEqual(rows[0]["rates"]["input"], 0.075)
        self.assertAlmostEqual(rows[1]["rates"]["input"], 0.15)

    def test_duplicate_models_are_ignored(self):
        with redirect_stderr(io.StringIO()) as err:
            rows = build.collect_rows(
                {"models": {"openai": ["gpt-test", "gpt-test"]}}, make_snapshot(), NOW
            )
        self.assertEqual(len(rows), 1)
        self.assertIn("重复配置", err.getvalue())

    def test_missing_cache_prices_fall_back_to_input_price(self):
        rows = build.collect_rows(
            {"models": {"openai": ["gpt-test"]}}, make_snapshot(), NOW
        )
        rates = rows[0]["rates"]
        self.assertEqual(build.effective_price(rates, "cache_read"), (1.0, True))
        self.assertEqual(build.effective_price(rates, "cache_write"), (1.0, True))
        self.assertEqual(build.effective_price(rates, "output"), (4.0, False))
        self.assertEqual(build.effective_price(rates, "input"), (1.0, False))

        html = build.render_html(rows, 7.2, "2026-12-25T00:00:00Z")
        self.assertIn('title="未单独定价，按输入价计费"', html)
        self.assertIn('<td class="num derived"', html)
        # 输入、缓存输入、缓存写入都按 1 USD × 7.2 显示（后两项为回退价）
        self.assertGreaterEqual(html.count(">7.2</td>"), 3)

    def test_tiers_without_above_do_not_crash(self):
        rows = build.collect_rows(
            {"models": {"acme": ["edge-model"]}}, make_snapshot(), NOW
        )
        html = build.render_html(rows, 7.2, "")
        self.assertIn("edge-model", html)
        self.assertNotIn("&gt; ", html)

    def test_html_escapes_model_names(self):
        snapshot = make_snapshot()
        model = "<img src=x onerror=1>"
        snapshot["prices"]["openai"][model] = snapshot["prices"]["openai"].pop("gpt-test")
        rows = build.collect_rows({"models": {"openai": [model]}}, snapshot, NOW)
        html = build.render_html(rows, 7.2, "")
        self.assertIn("&lt;img src=x onerror=1&gt;", html)
        self.assertNotIn("<img", html)

    def test_empty_selection_renders_message(self):
        html = build.render_html([], 7.2, "")
        self.assertIn("配置中没有启用的模型", html)

    def test_load_snapshot_rejects_bad_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshot.json"
            path.write_text(json.dumps(make_snapshot(schema=1)), encoding="utf-8")
            with self.assertRaises(build.BuildError):
                build.load_snapshot(str(path))

    def test_load_snapshot_verifies_published_hash(self):
        payload = json.dumps(make_snapshot()).encode()
        index = json.dumps(
            {
                "sha256": hashlib.sha256(payload).hexdigest(),
                "published_at": "2026-12-25T00:00:00Z",
            }
        ).encode()
        with mock.patch.object(build, "fetch_bytes", side_effect=[index, payload]):
            snapshot, updated = build.load_snapshot(None)
        self.assertEqual(snapshot["schema"], 2)
        self.assertEqual(updated, "2026-12-25T00:00:00Z")

        bad_index = json.dumps({"sha256": "0" * 64}).encode()
        with mock.patch.object(build, "fetch_bytes", side_effect=[bad_index, payload]):
            with self.assertRaises(build.BuildError):
                build.load_snapshot(None)

    def test_main_rejects_bad_exchange_rate(self):
        for value in (".nan", ".inf", "0", "-1", "abc"):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                cfg = Path(tmp) / "config.yaml"
                snap = Path(tmp) / "snapshot.json"
                out = Path(tmp) / "index.html"
                cfg.write_text(f"exchange_rate: {value}\nmodels: {{}}\n", encoding="utf-8")
                snap.write_text(json.dumps(make_snapshot()), encoding="utf-8")
                with redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as ctx:
                        build.main(
                            [
                                "--config", str(cfg),
                                "--snapshot", str(snap),
                                "--output", str(out),
                            ]
                        )
                self.assertNotEqual(ctx.exception.code, 0)
                self.assertFalse(out.exists())

    def test_main_reports_bad_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.yaml"
            snap = Path(tmp) / "snapshot.json"
            out = Path(tmp) / "index.html"
            cfg.write_text("exchange_rate: 7.2\nmodels: {}\n", encoding="utf-8")
            snap.write_text(json.dumps(make_snapshot(schema=1)), encoding="utf-8")
            with redirect_stderr(io.StringIO()) as err:
                code = build.main(
                    [
                        "--config", str(cfg),
                        "--snapshot", str(snap),
                        "--output", str(out),
                    ]
                )
            self.assertEqual(code, 1)
            self.assertIn("schema", err.getvalue())
            self.assertFalse(out.exists())

    def test_main_writes_page_with_peak_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.yaml"
            snap = Path(tmp) / "snapshot.json"
            out = Path(tmp) / "index.html"
            cfg.write_text(
                "exchange_rate: 7.2\nmodels:\n  deepseek:\n    - deepseek-flash\n",
                encoding="utf-8",
            )
            snap.write_text(json.dumps(make_snapshot()), encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                code = build.main(
                    [
                        "--config", str(cfg),
                        "--snapshot", str(snap),
                        "--output", str(out),
                    ]
                )
            self.assertEqual(code, 0)
            html = out.read_text(encoding="utf-8")
            self.assertIn("deepseek-flash（闲）", html)
            self.assertIn("deepseek-flash（峰）", html)


if __name__ == "__main__":
    unittest.main()
