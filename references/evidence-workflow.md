# v2 证据与决策工作流

## 运行边界

Python 3 + PyYAML。`run_monitor.py` 目前仅处理 `sellersprite-mcp` 的 `asin` 任务；其他监控类型仍按各自工具映射执行，复用证据纪律和 `update_memory.py`。不伪称支持其他数据结构。

保留原始响应、历史报告和旧快照。升级不重写旧日报，不把补写报告当历史实测。当天已有日报时，升级试跑使用独立 `run_id`（例如 `YYYY-MM-DD-v2-trial`），同一 ID 重跑为 no-op，输入变化必须换 ID。

## 采集与身份

1. 读配置、current-state、近期 signal-ledger、行动账本、最近报告和有效快照。
2. 只调用配置内 MCP。工具不可用时记录运行失败/缺失，不冒充新业务观察。
3. 按下面的参数获取 `asin_detail`、`asin_list`、`asin_review_list`、`keyword_asin_list`；对照组使用同一 `asin_list`。
4. `asin_list` 传 `asins` 时返回所列的每个 ASIN；按关键词、品牌或店铺查时，返回的可能是代表子体或兄弟变体。必须按 `item.asin == target` 精确匹配；未找到则同源分页补取，禁止用首条替代。父体变化重建可比基线。
5. 关键词日常 `collection_mode:light` 取 Top20；首次、每周与异常深查使用 `full`。分页参数和排序保持一致，按 `page.nextCursor` 翻到 `hasMore` 和 `truncated` 都是 false，验证各页 `summary.keywordCount` 相同、页码连续、关键词唯一、retrieved_count == `summary.keywordCount`。失败最多重试 2 次，可缩到 size20；改变 size 后整套分页重启。取不到全量标 partial，不推断丢失词。
6. 固定词只在已取回的页里找；没取全时找不到的词记 `unknown_partial`。单独查「某个 ASIN 在某个词下的排名」，这一步目前没有替代，需要手动到卖家精灵网页上看，或者改跑 `full`。
7. `includeFields` 只返回点名的字段；响应缺少 `items`、`page` 或 `summary` 不是采集成功。重试去掉字段过滤，并保留失败响应。`summary.asins[].analyzed` 为 false 表示源还没分析这个 ASIN，空结果是未知，不是零。

```text
asin_detail(marketplace="US", asins=[目标])
asin_list(marketplace="US", asins=[目标, 对照…],
          includeFields=["title","brand","imageUrl","parent","price","monthlySales","amzUnit","amzUnitDate",
                         "bsr","rating","reviewCount","fulfillment","sku","nodeIdPath"])
asin_review_list(marketplace="US", asin=目标, sortField="DATE", sortOrder="DESC", size=100)
keyword_asin_list(marketplace="US", asins=[目标], dataRange="LAST_30_DAYS", orderField="trafficShare",
                  includeFields=["keyword","trafficShare","searchesRank","matchedAsins"],
                  page={"cursor":0,"size":20})
```

`amzUnit` 不点名不返回。`asin_review_list` 的 `allStarsDone` 为 false 表示评论还没抓完，稍后再查一次。

## 字段契约

| 字段 | 实际含义 | 禁止推论 |
| --- | --- | --- |
| asin_list.monthlySales | 父体月销量估计 | 子体实际销量、精确当日订单 |
| amzUnit / amzUnitDate | 子体近 30 日销量源值及日期，可能为平台估计/档位 | 精确真实订单 |
| price | 所返回子体报价 | 整个父体统一成交价 |
| keyword_asin_list 默认 `LAST_30_DAYS` | 近 30 天搜索曝光收录词 | 昨日流量 |
| trafficShare | 估计曝光份额 | 点击率、转化率、订单份额 |
| searchesRank | ABA 周搜索频率排名，返回里没有是哪一周 | 整份流量数据的周期 |
| matchedAsins[].rank | 目标 ASIN 的自然排名，源不给观测时间 | 把采集时间当成排名时间 |
| matchedAsins[].adRank / adRankTime | 广告排名及其观测时间 | 本次采集时间 |
| asin_review_list | 父体评论采样，保留 skus | 统一归到目标子体、总体缺陷率 |

评论 `date` 是 ISO 时间（如 `2026-10-16T00:00:00.000Z`），日期部分就是评论的日历日，直接取用，不做时区换算；`dateOriginal` 是页面原文，可用来核对。以前存下的毫秒时间戳仍按 `collection.source_calendar_timezone: Asia/Shanghai` 换算，不能直接截 UTC 日期造成少一天。若平台再改日期编码，先核对再调整配置。

依据：各工具自带的入参和返回说明。字段改变时重新核对。

## 原始输入包

JSON 顶层含 `schema_version:2, source, marketplace, asin, collection_mode, calls`。
每个 call 原样保存 `{tool,args,retrieved_at,result}`，result 为 MCP 响应，数据块和 billing 块都留着。
`run_monitor.py` 直接读新版返回，不用先转换；以前存下的旧格式输入包照常能读。
必需 call 名称：`detail`、`lookup_exact`、`reviews`；关键词各页 `traffic_page1` 等；已设对照需 `peer_lookup`。失败尝试另命名保留（如 `failed_traffic_page2`），不混入有效分页，否则当天整份停下，报错会写明是哪一页。必需的几页和 `peer_lookup` 要重试成功才行，只改名不够。
所有文件保存在任务 snapshots，不进入技能仓库。源数据更新时间缺失要写 null，不以抓取时间代替。

`assessment.json` 包含 `headline`、`findings`（label/text/kind/evidence，可加 card_text）、`events` 数组和 `actions` 数组。事实/推断/提案分别标明，不由模板硬编码竞争策略。事件格式见 memory-playbook。

```bash
python3 scripts/run_monitor.py --workspace <workspace> --task-id <task-id> \
  --input <raw.json> --assessment <assessment.json> --baseline <previous.daily.json> \
  --run-id <unique-run-id> --date YYYY-MM-DD
```

旧任务首次升级额外加 `--migrate-legacy`。发布后用 `generate_report_card.py --snapshot <new.daily.json> --cadence daily --date YYYY-MM-DD --screenshot` 生成成对 HTML+PNG；同日试跑显式指定输出名称，避免覆盖早前卡片。

## 对照和预警

固定 3-5 个候选竞品，保留筛选时的类目、父体、价位、配送、结构和尺寸证据。直接对照与邻近场景分组；同父体不能重复计算，换组必须重建基线。少于三个合格直接对照时明确样本限制，不用不匹配产品凑数。首次只建档，不判断份额转移。

不采用无依据的“100 个词恢复线”。关键词告警先建立 28 天窗口内至少 3 个不同日期、不同源数据指纹的完整观测基线，适配每周全量的采集频率；重复抓取不扩充样本。跌幅 25% 为初始待回测阈值，且需连续两次独立更新；本规则描述异常，不证明提前预测。积累期间正常报告变化但不触发统计确认。价格 5% 也是可配置待校准阈值。

## 报告和行动

- 每日：快照、变化、数据质量、当前动作；无重要变化时简短摘要，不反复升级假设。
- 每周一：7 天覆盖、同组对照、完整关键词进出、假设反证、最多 3 个动作和验收。
- 每月首日：30 天覆盖、预测及结果配对、误报/提前量、实际执行与收益。没有预测登记或结果时为未知，不用日报条数替代价值。
- 周报/月报的观测日期与生成日期分开，错过的周期可补报告但不得补造观测；正常试跑不伪造一份完整周度结论。
- 当天一页关键词都没取到：日报照出，状态 `partial_data`；该出的周报、月报先不写（结果里的 `periodic_held`），同一日期换个 `run-id` 补跑成功后再写。
- 该出周报、月报的那天没跑，或没取到后一直没补：后面 6 天的日报会在「数据质量」里提醒用原日期补跑。补跑时 `retrieved_at` 照实写取数那一刻，不改成原日期。取数日期和报告日期不是同一天时，日报、周报、月报会写明数据实际是哪天取的（按任务的 `source_calendar_timezone`）。
- 只取到一部分：周报、月报照写，标「不完整」；同一日期换个 `run-id` 补跑取全后，换成完整的那份：写在它上面（`<!-- weekly:… -->` 或 `<!-- monthly:… -->` 那行之上）和后面的内容都留着；周报动作行之间的也留着，会挪到新动作行后面；写在正文里的批注会一起换掉，月报动作行之间的也算正文。已经写好的，不会被取得更少的一次改掉。结果里的 `periodic` 只列这次真写了的。

动作必含 `id/status/owner/trigger/action/baseline/metric/acceptance/review_on`；`completed` 必须有 `execution_evidence` 和 `outcome`。成本、订单、广告数据缺失时，先登记依赖，不自动执行任何经营写操作。

## 验证

`python3 -B -m unittest discover -s scripts -p test_monitor.py -v`。
检查目标 ASIN 精确匹配、分页完整性、零/未知、父子体口径、事件去重、正负证据方向、过期/冲突降级、旧记录保留、重跑不追加、行动完成要有结果。展示卡须检查桌面/手机溢出及商品图加载，PNG 不截断。
