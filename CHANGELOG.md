# Changelog

All notable changes to this project will be documented in this file.

The format is intentionally simple and optimized for release notes and repository readers.

## [Unreleased]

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

- 当天一页关键词都没取到时，`run_monitor.py` 会报 `KeyError: 'window'`，当天日报出不来。现在照常出，关键词总数写「未知」，状态记为 `partial_data`。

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
