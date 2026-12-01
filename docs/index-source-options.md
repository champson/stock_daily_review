# 三类特色指数的数据来源备选

当前已接入并验证集思录转债等权公开历史、Wind MCP 万得微盘股日频等权指数；其余条目为接入候选，不代表已经订阅或已经验证可取得行情。站点不会把不同发布者的指数当成同一个序列，也不会为这些候选自动增加付费依赖。

| 指标 | 供应商及代码 | 接入条件及口径 |
| --- | --- | --- |
| 微盘股 | 米筐 `866006.RI` 价格版；`866007.RI` 全收益版 | RQData账户及对应权限；价格版与全收益版分开选择。公开规则为沪深最小市值400只等权，并有风险证券过滤。 |
| 微盘股 | 万得 `8841431.WI`（已接入） | 已通过真实 Wind MCP profile 与日线核验，名称为万得微盘股日频等权指数，400只成份每日调仓等权，Wind 标注为全收益指数；不与 `868008.WI` 或其他调仓频率版本混用。 |
| 微盘股 | 同花顺 `883418` | 同花顺官方快讯确认名称及代码；日线、成分与授权接口需用iFinD账户核验。 |
| 可转债等权 | 米筐 `866005.RI` | RQData权限；价格指数，不计利息；可取得历史序列及成分的数据权限需实测。 |
| 可转债等权 | 集思录转债等权（已接入） | 公开 `https://www.jisilu.cn/webapi/cb/index_history/` 已通过真实响应验证，使用 `price_dt` / `price` 点位列；不使用均价、中位价或成交额替代指数。按集思录规则编制，不计利息；持续校验报告日覆盖和字段结构，接口失败明确留空。 |
| 正股等权 | 转债映射正股去重，自编 | 可以基于现有行情做样本统计；要产生连续指数，须保存历史成分、复权与调仓规则。不能称为同花顺指数。 |
| 正股等权 | 同花顺现成序列 | 可检索“含可转债” `883980`，但目前只确认名称及代码，未证明它等于参考图的“同花顺正股等权”；须在iFinD检索准确条目和编制规则。 |

不增加数据订阅时，可沿用通达信行情自编三个序列，并明确标为自编；这需要补齐历史成分、市值及一致复权行情，不能仅将每日样本均值当成已有指数。如果采用米筐，可以统一取得微盘与转债等权，正股等权仍需自编或确认同花顺序列。严格复刻参考图需确认原图发布者使用的具体版本。

第一方资料：

- [米筐特色指数及编制规则](https://www.ricequant.com/doc/rqdata/python/ricequant-index)
- [RQData指数总表](https://www.ricequant.com/doc/rqdata/python/indices-mod.html)、[HTTP认证](https://www.ricequant.com/doc/rqdata/http/data-process)
- [Wind官方指数详情](https://www.windindices.com/indices/zh/IndexF9/1a073179a3f0bebf923a0259cee963e4)
- [同花顺微盘股官方快讯](https://stock.10jqka.com.cn/20260622/c677604440.shtml)
- [同花顺“含可转债”官方内容](https://yuanchuang.10jqka.com.cn/20260608/c677289811.shtml)
- [集思录官方编制规则](https://app.jisilu.cn/data/cbnew/cb_index/)
- [iFinD接口与额度说明](https://quantapi.51ifind.com/gwstatic/static/ds_web/quantapi-web/help-center.html)
