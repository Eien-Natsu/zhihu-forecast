# 知乎预测监控

从知乎数据开放平台搜索和回查回答，也可以导入本地内容。用 DeepSeek Flash 在一次请求中判断是否含有预测并提取原句，保存到 SQLite。

## 运行

需要 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。先把 `DEEPSEEK_API_KEY` 注入运行环境。扫描知乎还需要在[知乎开放平台个人中心](https://developer.zhihu.com/profile)生成 Access Secret 并通过 `ZHIHU_ACCESS_SECRET` 注入环境。交互式 Shell 可以用 `read -rs` 输入密钥，再用 `export` 导出该变量。

```bash
uv sync --locked
uv run --locked python -m zhihu_forecast --help
```

使用本地文本时，每行传一个 JSON 对象。必需字段为 `url`、`text` 和 `evidence_scope`。后者取 `summary` 或 `full_text`。可选字段为 `title`、`author`、`created_at`、`published_at`、`edited_at`。时间使用带时区的 ISO 8601。

```bash
uv run --locked python -m zhihu_forecast ingest - <<'JSONL'
{"url":"https://zhuanlan.zhihu.com/p/123","text":"如果今年库存继续下降，我预计明年二手房成交量会增加一成。","published_at":"2026-12-30T13:00:00+08:00","evidence_scope":"full_text"}
JSONL
```

自动运行时，定时执行 `scan`。下面两轮分别发现新发内容和已有帖子的更新。可以用 `--since`、`--until` 指定闭合的 Unix 秒级窗口来补扫。默认窗口为最近 6 小时。

```bash
uv run --locked python -m zhihu_forecast scan \
  --query '明年 降息' --query '三年内 电池 量产'
uv run --locked python -m zhihu_forecast scan --time-field EditTime \
  --query '明年 降息' --query '三年内 电池 量产'
```

每轮查询每个词至少一次。达到知乎每次 10 条的上限后，在 `--extra-searches` 预算内拆分窗口，预算用尽或缩到一秒仍打满时向标准错误报告可能漏报的窗口。使用真实账号时按账号额度安排轮次和预算。

可以用 `--question` 回查已知问题的回答摘要。该参数可与搜索一起用，也可单独用。用 `--answer-pages` 限制每个问题的调用量。每轮从第一页开始，按知乎返回的 `NextOffset` 翻页。官方文档未承诺返回顺序。

```bash
uv run --locked python -m zhihu_forecast scan \
  --question 'https://www.zhihu.com/question/123' --answer-pages 2
```

## 读取结果

`ingest` 和 `scan` 向标准输出逐行写出新入库的记录。默认库文件为 `forecasts.sqlite3`。如需指定其他路径，把 `--db <路径>` 放在子命令前。

```bash
uv run --locked python -m zhihu_forecast export --status prediction
uv run --locked python -m zhihu_forecast export --status insufficient_evidence
```

一条记录对应一份内容快照。同链接、同快照重跑时会跳过，输入变化会另存一份记录。同一个帖子可以包含多条独立预测。每条预测包含概括 `claim`、支持该判断的原句数组 `evidence`、目标时间 `target_time`、前提 `condition` 和到期可核验条件 `resolution_criterion`。`evidence` 中每句都会在保存前与输入文字核对。摘要无法确认时可用 `insufficient_evidence` 标记。每条记录保留来源链接、证据范围和观测时间。知乎未返回的时间和作者字段留空。

只收录满足以下条件的预测：有可被公开事实明确判定的核验条件（如具体事件、数量或阈值，而非主观评价），能解析出明确的目标日期，且目标日期距原帖发布时间或创建时间（均缺失时按首次观测时间）不超过一年。不满足条件的预测会在入库和生成报告时被过滤；一篇内容若没有剩下的预测，快照按 `no_prediction` 保存。

API 错误和无效抽取会停止当前命令并返回非零状态。每条成功记录单独提交。重试时使用原查询窗口，已保存的快照会跳过。自动采集目前依赖知乎搜索及问题回答摘要，可用本地导入补充已获得的正文。

## 生成日报和周报

```bash
uv run --locked python -m zhihu_forecast report
```

打开 `site/index.html` 查看日报，`site/weekly.html` 查看周报。可用 `--date YYYY-MM-DD` 重做指定日期的报告，用 `--output` 改输出目录。报告直接读取已有 SQLite，无需 API 密钥。部署到 GitHub Pages 时发布生成的静态目录即可。

报告按北京时间统计，周报覆盖周一到周日。新增按本项目首次发现的日期计算，同一来源里重复观察到的相同预测只计一次。周报的待检验列表覆盖整周，包括本周稍后到期的预测，新增列表统计到报告日期为止。

待检验列表按预测的目标日期排期。明确年月日按当日，年月、季度和年份按期末，常见相对日期按原帖发布时间或创建时间换算。缺少时间锚点、含糊表达或原句里找不到时间的预测不收录。公开报告按原帖分组展示该帖的全部预测、支持原句、核验条件和原帖链接，每个列表每页 10 个原帖。

## GitHub Pages 定时更新

Pages 的发布来源选择 GitHub Actions。每次推送到 `main` 会发布当前报告。在仓库 Actions Secrets 中设置 `DEEPSEEK_API_KEY`、`ZHIHU_ACCESS_SECRET` 和 `FORECAST_STATE_KEY`，再把仓库 Actions Variable `FORECAST_COLLECT` 设为 `true`，即可在 Actions 中手动运行首次采集。后续任务尝试每天北京时间 07:17 扫描并发布。

`FORECAST_STATE_KEY` 使用独立的高熵随机值，例如 `openssl rand -hex 32` 的输出。它保护跨运行保存的 SQLite 历史。Actions artifact 只保存加密后的文件，保留 90 天。Pages 只收到生成的 HTML 和 CSS。保留该密钥和历史归档以便恢复数据。若采集失败，线上保留最近一次成功发布的报告。
