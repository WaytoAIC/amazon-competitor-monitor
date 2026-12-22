# Changelog

All notable changes to this project will be documented in this file.

The format is intentionally simple and optimized for release notes and repository readers.

## [v1.2.0] - 2026-12-22

### Evidence Workflow v2 - 2026-10-16

- 新增精确父子体校验、原始响应留存、完整词表与分组对照；用去重、有效期和独立观测日替代累计复读确认。保留历史记录，新增行动验收、周/月复盘、幂等发布及 HTML/PNG 展示卡测试。
- Added strict ASIN/parent matching, original response retention, complete keyword pagination checks and separate source timestamps.
- Added fixed peer cohorts, explicit unknown financial dimensions, provisional relative alerts and an action/outcome ledger.
- Replaced lifetime evidence counting with source-event deduplication, independent observation days, expiry and conflict handling; legacy evidence remains auditable.
- Added idempotent daily publishing, weekly/monthly reviews, data-driven HTML/PNG cards and regression tests.

### Changed

- 卖家精灵换新版接口：`sellersprite-mcp` 要接 `https://mcp.sellersprite.com/v2/mcp`（旧版已于 2026-12-08 停用），四种监控类型的工具名、参数和字段说明全部更新。
- 两处接口变化没有替代：「指定 ASIN + 指定词」单独查排名要手动；自然排名不再带观测时间，只作描述性观察，不计入假设确认。
- `run_monitor.py` 能直接读新版返回，快照和报告的字段不变；以前存下的旧格式输入包照常能读。

### Fixed

- 重装不再清掉监控数据。以前 `install.sh` 会清空整个技能目录，按旧示例把工作区放在里面的，任务配置、快照、记忆、日志和报告会一起没掉。现在只整个换掉 `agents/`、`assets/`、`references/`、`scripts/`，不是技能自带的文件都留着，并说明留了什么、建议搬到哪。v1.1.1 及更早的安装脚本仍会清空，用它们重装前先把数据搬出来。
- 所有示例里的工作区都改到技能目录外面（`$HOME/competitor-monitor`）；`init_monitor_workspace.py` 发现工作区在技能目录里会提醒一句，不拦。
- 当天一页关键词都没取到时，`run_monitor.py` 会报 `KeyError: 'window'`，当天日报出不来。现在照常出，关键词总数写「未知」，状态记为 `partial_data` 并提醒，日常轻量模式也一样。那天该出的周报、月报先不写，同一日期补跑成功后再写。
- 周报、月报第一次没取全，同一日期补跑取全后会换成完整的那份，以前换不掉；旧版写成「0 / None」的也能换。你写在报告上面、后面和周报动作行之间的内容都留着。先取全、后来又跑一次没取到时，写好的不动，日报和返回结果也不再说「先不写」。返回结果的 `periodic` 只列这次真写了的。
- 某个周一或 1 号的周报、月报一直没写（那天没跑，或没取到后没补），后面 6 天的日报会在「数据质量」里提醒用原日期补跑。
- 用原日期补跑时，日报、周报、月报会写明数据实际是哪天取的，不再看着像当天取的。
- 本品或对照竞品没有价格时（比如缺货），`run_monitor.py` 会报 `TypeError`，当天日报出不来。现在照常出，价格写「未知」；第二天有价格了，和上一个有价格的日子比；价格是 0 的照样显示 $0.00，但不拿来比。日报表格里其他没拿到的数字也写「未知」，不再印出 None。
- 失败的页留在 `traffic_page*` 名下时仍会停下，但报错会写明是哪一页、怎么改名；返回的不是 JSON、内容是空的、少字段，也都写明页名。`detail`、`lookup_exact`、`reviews`、`peer_lookup` 少不了，只提示重试，不建议改名。
- 数据源还没分析这个 ASIN 时，词数写「未知」，不再写 0。
- 关键词没取全的那天，价格变化也会提醒了，以前会漏掉。只要价格变了，日报的告警那句就写明比哪天、从多少变到多少；一页关键词都没取到时，写的是「关键词当天没和历史比」，价格照样比。
- 展示卡：关键词一个都没取到写「没取到」，不再写「局部采样」；对照组没有的数字写 N/A，不再印出 None。周报卡写明是哪一周，要的那周还没写时屏幕上会提醒；`2026-W13` 这种旧文件名也不再总被当成最新一份。
- 动作或事件的文字里带特殊换行符时，下一次运行会报 `JSONDecodeError`，现在能正常读回来。
- 日报的「完整词表变化」写明和哪一天比；周报、月报写明当期关键词取没取全，以前没取全也写「完整采集」。

### Added

- Added report-card generation rules for converting monitor daily and weekly outputs into compact HTML + PNG presentation cards
- Added `references/card-playbook.md` for visual, content, and evidence rules for display cards
- Added `scripts/generate_report_card.py` to render daily and weekly snapshots as single-file HTML cards and optional 1280 x 820 PNG screenshots

## [v1.1.1] - 2026-04-20

### Changed

- Switched daily, weekly, and rolling-memory templates to Chinese section titles and Chinese placeholders
- Strengthened skill and reporting rules so monitor outputs use Chinese by default while preserving ASINs, brand names, seller names, keywords, MCP names, and machine-readable status values
- Updated `update_memory.py` to append Chinese labels in `rolling-memory.md`

## [v1.1.0] - 2026-04-20

### Added

- Long-term task memory with `rolling-memory.md`, `signal-ledger.jsonl`, and `hypotheses.yaml`
- Profit-model radar guidance for traffic efficiency, conversion efficiency, supply-chain efficiency, and capital strength
- `memory-playbook.md` and `profit-model-playbook.md` references
- `--radar` and `--analysis-layer` support in the workspace initializer
- `update_memory.py` helper for repeatable signal lifecycle updates

### Changed

- Daily and weekly report templates now include memory impact, long-term pattern updates, hypotheses, and strategy radar sections
- Task schema now includes `memory` and `analysis_layers` while remaining compatible with v1.0.0 task configs

## [v1.0.0] - 2026-03-27

First public release.

### Added

- Initial `amazon-competitor-monitor` skill
- Support for `asin`, `multi-asin`, `seller`, and `brand` monitoring tasks
- One-task-one-MCP rule with `sellersprite-mcp` default and `sorftime_mcp` option
- Daily and weekly reporting templates
- Workspace bootstrap script for `tasks/`, `docs/`, `snapshots/`, and `logs/`
- Bilingual README, installer, and source-available licensing files
