# 大模型价格表

一个部署在 GitHub Pages 上的静态网页，展示人民币计价的大模型价格表。

价格数据来自 [wakamex/model-prices](https://github.com/wakamex/model-prices)，由 GitHub Actions 每天自动拉取最新快照并重新生成页面。

## 配置

所有配置都在 [`config.yaml`](config.yaml)：

```yaml
exchange_rate: 7.2   # 美元兑人民币汇率，表格价格 = 美元价格 × 汇率

models:
  deepseek:
    - deepseek-flash        # 启用（会显示在表格中）
    # - deepseek-v4-flash   # 注释掉即不显示
  openai:
    - gpt-5.6
    # - gpt-5.4-mini
```

- 配置文件中按厂商列出了所有支持的模型，默认只启用了主流模型的一小批。
- **取消某行前面的 `#`** 即可把该模型加入表格；**行首加 `#`** 即可从表格中移除。
- 修改汇率后表格自动按新汇率换算（保留在 GitHub 上的数据仍为美元）。
- 表格下方的大模型供应商列表在 [`providers.md`](providers.md) 中编辑（Markdown 格式）。

表格列与 model-prices 网站一致：模型、输入、缓存输入、缓存写入、输出、长上下文、生效日期；价格单位为 **人民币元 / 百万 tokens**，按输入价格从低到高排序。

对于分时段计价的模型（如 DeepSeek），表格会自动分别列出「闲」和「峰」两行，峰时价格按倍率计算。

未单独提供缓存输入或缓存写入价格的模型，按数据源规则以输入价计费展示（单元格下方虚线、悬停有提示）。

## 本地预览

需要 [uv](https://docs.astral.sh/uv/)：

```sh
uv run build.py
# 生成 public/index.html，直接用浏览器打开即可
```

也可以用本地快照离线构建：

```sh
uv run build.py --snapshot snapshot.json
```

运行测试：

```sh
uv run tests/test_build.py
```

## 发布到 GitHub Pages

1. 推送到 `main` 分支。
2. 打开仓库的 **Settings → Pages → Build and deployment**，把 **Source** 设为 **GitHub Actions**。
3. 等待 `Deploy price table to GitHub Pages` 工作流完成，页面地址为 `https://<用户名>.github.io/<仓库名>/`。

之后每次修改 `config.yaml` 推送、或每天定时任务运行，都会自动更新页面。
