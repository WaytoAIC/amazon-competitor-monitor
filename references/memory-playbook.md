# 证据记忆 v2

## 文件与读取

- `current-state.md`：自动生成的短版当前判断，运行时优先读。
- `rolling-memory.md`：历史事件与升级说明保留，不让旧结论覆盖当前复核。
- `signal-ledger.jsonl`：追加独立源事件，作为重放来源。
- `hypotheses.yaml`：JSON 兼容 YAML；版本化声明、有效证据、反证和状态。
- `action-ledger.jsonl`：动作提案、依赖、执行证据和结果，不能只登记建议不复盘。

再读最近日报/周报和快照；无需反复全文读取半年报告。数据源故障记在运行质量中，不充当竞品业务信号。

## 独立事件

```json
{
  "signal_key": "core-ad-rank-visible-v2",
  "version": 2,
  "statement": "固定核心词组保持广告位前十可见度",
  "claim_kind": "observable",
  "criterion": "同一固定词组至少三个词广告排名不高于10",
  "direction": "support",
  "dimension": "keyword",
  "summary": "核心词广告位仍靠前",
  "evidence": "填写源字段、值和观测时间",
  "source": {
    "mcp": "sellersprite-mcp",
    "tool": "keyword_asin_list",
    "entity": "目标ASIN",
    "scope": "child_keyword_ad_rank",
    "observed_at": "2026-10-16 00:00:00",
    "payload": {"keyword": "example", "adRank": 2},
    "reference": "snapshots/任务/原始响应.json"
  }
}
```

示例日期和指标只是格式，不可当真实证据。`source.observed_at` 使用源观测日期，不是采集日期。无源时间不参与独立次数确认；仍可作为描述性观察留在报告。新版 `keyword_asin_list` 只给广告排名的观测时间（`matchedAsins[].adRankTime`），不给自然排名的，所以自然排名只作描述性观察。

事件 ID 根据假设版本、MCP、工具、实体、scope、源日期与 payload 生成；重复读取、报告改写和周报引用都不会产生新证据。payload 只保留相关原始指标，不包含本次生成时间、总结、点赞数等会虚增事件的字段。评论没有原 ID 时使用父体、作者、日期、标题、内容、SKU 的指纹；点赞变化不算新评论。

评论事件须有 `source.type:review`、主题的 `source.polarity:positive/negative` 和 `claim_polarity`。混合评价必须拆成不同主题，不能按星级代替主题判断。正向拉链评价不能支持“拉链缺陷”假设；每条证据写明具体变体。

## 状态与版本

- `new`：一个独立观察，尚未确认。
- `watching`：证据不足、过期、支持/反证冲突或历史结论待审查。
- `confirmed`：只针对 observable 声明，默认至少 3 个独立源观测日、跨度至少 7 天、都在 45 天有效期内且无反证。
- `reversed`：独立反证达到同等门槛且有效期内没有支持；单条反证不立即推翻。
- `archived`：人工复盘归档，保留全部历史。

`causal/financial` 不因公开代理重复出现自动确认。业务因果需另外记录对照实验、实测结果与复盘；监控脚本不代替验证。证据过期重新待观察，不以 lifetime 次数瞬间恢复 confirmed。

旧假设含义改变时新建 signal_key/version，不改旧 statement 继承旧次数。归档或人工纠错需追加审计说明，不删除旧证据。

## 更新与迁移

```bash
python3 scripts/update_memory.py --workspace <workspace> --task-id <task-id> \
  --date YYYY-MM-DD --events <events.json>
```

events.json 为事件数组。无新事件可省略 `--events`，仅复核到期状态。旧 `--summary --confidence` 等无来源计数接口已移除。

首次升级加 `--migrate-legacy`：备份原 hypotheses，保留旧 evidence、notes 和 legacy 计数；新证据计数归零、未归档的旧状态改为 watching。历史 ledger 和报告不重写。

写入使用任务锁、原子文件替换，ledger 先提交后重放生成视图。中途失败重跑同一输入，不重复计数。不修改原始源事件方向来覆盖历史；纠错使用新的版本并明确被纠正事件。
