# MCP 工具映射

## 选择规则

先做这个判断：

1. 默认选 `sellersprite-mcp`
2. 只有当任务更偏“实时商品搜索、类目榜单、轻量卖家/品牌扫描”时再选 `sorftime_mcp`
3. 一旦选定，就不要在该任务里混用另一个 MCP

## MCP 选择启发

| 场景 | 推荐 MCP | 原因 |
| --- | --- | --- |
| 需要更丰富的品牌、卖家、关键词、流量和竞争结构分析 | `sellersprite-mcp` | 工具面更全，适合做深度竞品监控 |
| 需要更偏实时的商品列表、趋势和评论巡检 | `sorftime_mcp` | 商品检索和实时产品视角更直接 |
| 需要品牌集中度、卖家池、流量结构这类深指标 | `sellersprite-mcp` | `sorftime_mcp` 不适合作为单任务唯一数据源完成这些结论 |
| 需要多个 ASIN 的轻量对比和当前榜单位置巡检 | `sorftime_mcp` 或 `sellersprite-mcp` | 看任务重点；若要更深关键词或流量分析，仍优先 `sellersprite-mcp` |

## Sellersprite 使用规则

`sellersprite-mcp` 要接新版地址 `https://mcp.sellersprite.com/v2/mcp`，请求头 `secret-key` 不变。旧版接口已于 2026-12-08 停用，工具名、参数和返回格式都换了；以前接过的先改地址，重启后再用。

每个工具都要传 `marketplace`。列表按 `page.nextCursor` 往下翻，`hasMore` 和 `truncated` 都是 false 才算取完；只有 `asin_review_list` 用页码（`page`、`size`）翻。传了 `includeFields` 就只返回点名的字段。

### `asin`

优先组合：

- `asin_detail(asins=[ASIN])`：当前价格、Coupon、BSR、评分、变体
- `asin_prediction_sales(asin=ASIN)`：近 14 个月逐日、逐月的销量和价格估算
- `keepa_trend(asin=ASIN)`：价格、BSR、评分、评论数历史；Coupon 历史要点名 `metrics=["couponHistory","oneTimeCouponHistory"]`
- `keyword_asin_list(asins=[ASIN])`：流量词明细；返回里的 `summary` 有各类型词数（`typeStats`）和自然词、广告词占比（`organicShare`、`adShare`）
- `asin_review_list(asin=ASIN, sortField="DATE")`：按时间倒序取评论

适合回答：

- 这个 ASIN 最近有没有价格或 Coupon 变化
- 销量、价格、BSR 和评论趋势是否异常
- 流量更依赖自然还是广告
- 新评论里有没有集中吐槽或卖点变化

### `multi-asin`

优先组合：

- `asin_list(asins=[…])`：一次最多 40 个
- `asin_related_list(asin=ASIN)`：关联商品；一次查一个 ASIN，只有近 30 天
- `keyword_asin_list(asins=[…])`：一次最多 20 个，`matchedAsins` 标明每个词命中了哪些 ASIN；要按周或按月看 ABA 反查词和转化类型，用 `keyword_aba_list(asins=[…])`
- 必要时对关键 ASIN 单独补 `asin_prediction_sales`

适合回答：

- 一组竞品里谁在拉开差距
- 哪些 ASIN 在价格、评分、销量上领先或掉队
- 谁的流量词覆盖更强
- 是否出现了新的头部或尾部掉队者

### `seller`

优先组合：

- `asin_list(keyword=店铺名, searchType="SELLER")`：返回后用 `sellerName`、`sellerId` 核对是不是目标店铺
- `asin_list` 换成价格、销量、评分等筛选条件，作为补充筛查

适合回答：

- 卖家名下有哪些主力商品
- 是否有上新、下架或明显调价
- 该卖家商品池的评分、销量和价格结构如何变化

### `brand`

优先组合：

- `asin_list(brandInclude=[品牌名], orderField="total_amount")`
- 已知类目时用 `category_top_list(categoryId=完整路径, dimension="brand")`；完整路径先用 `category_search(keyword=类目名)` 查，只传末级节点 ID 会查空
- 必要时补 `keyword_batch_info(keywords=[…])`（查已知词）或 `keyword_related_list(seedKeyword=种子词)`（扩词）

适合回答：

- 品牌商品池是否扩张
- 头部款是否更集中
- 品牌是否在某个类目形成更高集中度
- 是否出现新的高潜或弱势款

## Sorftime 使用规则

### `asin`

优先组合：

- `product_detail`
- `product_report`
- `product_trend`
- `product_reviews`
- `product_traffic_terms`

适合回答：

- 当前产品详情、价格、评分和销量趋势
- 最近评论情绪和关键词曝光变化

### `multi-asin`

优先组合：

- `product_detail` 或 `product_report` for each ASIN
- `product_search` 用于补商品池对照

适合回答：

- 多个 ASIN 的当前价格、评分、销量对照
- 轻量化的赢家和输家比较

### `seller`

优先组合：

- `product_search` with `seller_name`
- `product_report` for the top SKUs

适合回答：

- 指定卖家当前在卖什么
- 哪些 SKU 排名、价格或销量表现最强

### `brand`

优先组合：

- `product_search` with `brand`
- `category_report` or `category_trend` only when the task is category-centric and still stays within Sorftime

适合回答：

- 品牌当前产品池
- 热卖款和价格带变化
- 轻量化的类目位置巡检

## 日报与周报口径提醒

- `sellersprite-mcp` 的很多数据是月度、滚动窗口或近似口径。
  - 用它做日报时，应表达为“相较上次抓取快照的变化”
  - 不要写成“昨日销量精确变化”，除非工具明确提供该口径
- `sorftime_mcp` 更适合做实时商品巡检，但深度品牌或流量结构分析较弱。
- 如果日报需要“实时巡检”，周报需要“深度流量结构”，不要在一个任务里混用两个 MCP。
  - 应拆成两个任务
  - 或统一降到一个 MCP 能稳定支持的分析深度

## 最小输出包

每次监控至少确保拿到这些信息：

| 监控类型 | 最小信息包 |
| --- | --- |
| `asin` | 价格/优惠、趋势、评论摘要、流量结构或曝光关键词 |
| `multi-asin` | 对比表、头部与尾部变化、至少 3 个最重要差异点 |
| `seller` | 商品池列表、主力 SKU、上新/下架、价格或评分变化 |
| `brand` | 品牌商品池、头部款、价格带、口碑结构、上新节奏 |

如果当前 MCP 拿不到最低输出包中的关键证据，应在报告中明确写出能力边界，不要假设或脑补。

## 盈利模型雷达映射

当任务启用 `profit-model` 或 `strategy-radar` 时，仍然遵守单任务单 MCP 规则。不要为了补齐雷达维度临时混用另一个 MCP。

| 雷达维度 | Sellersprite 代理指标 | Sorftime 代理指标 | 置信度规则 |
| --- | --- | --- | --- |
| 流量效率 | `keyword_asin_list`（含 `summary` 的各类型词数）、`keyword_aba_list`、关键词排名和流量占比 | 商品流量词、商品搜索表现、商品榜单位置 | 仅证明可见度；缺获客成本时效率未知 |
| 转化效率 | 评分、评论数、Review 内容、价格带、Coupon、Listing 质量 | 评分、评论、价格、商品详情和趋势 | 仅证明口碑/内容状态；缺真实点击订单时效率未知 |
| 供应链效率 | 上新节奏、变体结构、品类聚焦、价格带稳定性、断货或 BSR 波动 | 商品池、上新、价格趋势、类目趋势 | 默认不超过 `medium`，除非用户补内部供应链数据 |
| 资金实力 | 库存深度代理、低价持续时间、补货节奏、广告覆盖、产品矩阵 | 商品池深度、榜单持续性、价格策略 | 默认不超过 `medium`，除非用户补库存和资金数据 |

雷达输出必须写：

- 分数：1-5
- 证据：具体指标和日期口径
- 代理指标：说明为什么该指标能代表对应维度
- 置信度：`high`、`medium`、`low`

如果证据不足，`score: null`，显示“未知 / 不评分”；禁止默认 3。排名、评分、变体数不能直接证明转化、供应链或资金效率。具体字段和时间口径以 `evidence-workflow.md` 为准。
