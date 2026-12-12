# Wind 缺失项补充

Wind 使用用户已连接的 Wind Data MCP；没有新增 Wind HTTP 地址、密钥或定时任务。
a-stock-data 和已验收通达信来源保持优先，Wind 仅补缺。2026-11-30 实测补齐
11 只 ETF 单位净值及 8 个港股行业/主题价格指数；原有恒生科技数据保留。
微盘股已按用户选择接入万得微盘股日频等权指数 `8841431.WI`，并补回同日报告。
已核验 35 个内地和 9 个港股板块的 Wind 代码与价格指数身份，包括科创新药
`950161.CSI` 和恒生科技 `HSTECH.HI`。具体报告能否补齐取决于当次返回的
身份资料、币种和完整日线。

## 同一日报运行步骤

1. 按 `CLOUD_RUN.txt` 运行 `review.daily`。休市或主命令失败时不发布，不使用旧输出。
2. `python -m review.wind plan --report work/report.json --output work/wind/YYYY-MM-DD/requests.json`。
3. 使用已连接 Wind Data 的 `market_search_tools` 核对 `fund_get_nav`、
   `securities_get_profile`、`get_index_kline` 参数；按 requests.json **串行**执行
   `market_call_tool`，每次间隔至少 1.3 秒。真实响应原样保存至同日私有 captures 目录，
   文件名使用请求中的 `file`。格式如下：

   ```json
   {"tool_name":"请求的工具名","arguments":{},"captured_at":"带时区的实际获取时间","result":{"content":[],"isError":false}}
   ```

   `arguments` 必须是实际传入工具的完整参数，`result` 必须是实际工具响应，不能转录、
   编造或先修改数值。工具错误也留存。429 可在稍后重试；失败不能视为成功空列表。
   不猜测连接器 URL，不另行设置 Wind token。
4. `python -m review.wind apply --report work/report.json --captures work/wind/YYYY-MM-DD/captures --output work/report.json`。
   查看输出计数及私有 diagnostics.json。板块按 `cn_indices_filled` 和
   `hk_indices_filled` 分别统计。每项独立校验，失败保留原市场模块和 SEPA；
   全部补齐失败也不丢失有效日报。未填项目继续显示缺失。
5. 使用原 `review.publish` 隐藏 stdin 写入同一 `/api/reports` 并完整读回校验。
   `/sepa` 仍读取这一日报，不运行第二个 SEPA 任务。

## 接受的数据

- ETF：精确证券代码、有效基金简称、实际净值日等于报告日、人民币公布单位净值（元/份）；
  不用累计/复权净值或 IOPV。折溢价仍为 `100*(收盘价/同日NAV-1)`。
  返回旧净值日时保留缺失；不得用请求的 asOfDate 冒充实际日期。
- 板块：`config/wind.json` 按市场和原指数标识映射到经 Wind 身份资料核验的指数。
  只请求主源缺失项，每次检查 profile 名称、代码、价格指数属性和币种。
  内地板块使用人民币价格指数，港股板块使用港币价格指数，分别核对日线
  `TURNOVER` 的「元」「港币」标注。每日 `MATCH` 为收盘点位，
  不导入含义/单位未验证的成交量字段。
- 内地历史使用主报告按官方日历生成的 `history_dates`，港股另按港交所日历复核。
  对未保存预热交易日序列的旧内地板块，需先重新运行主报告以取得完整日历。
  缺少交易日历时不发起板块请求。Wind 偶有非交易日记录，按官方日历排除；
  日线标签实测既有 `00:00+08:00` 也有 `00:00+00:00`，转换后须仍为同一香港日期。
  旧缺口只能连同前缀整体弃用，接受的后缀必须逐交易日连续，至少 259 根，
  使最近 10 日每一日都有 250 根预热。近期缺口、过期尾日或不足预热均拒绝。
  沿用 `100*[LN(close)-EMA20(LN(close))]`，不改变公式。
- 微盘股：使用 `config/wind.json` 的 `microcap` 映射和同一组 profile/kline 工具；
  名称为万得微盘股日频等权指数 `8841431.WI`，400只成份每日调仓等权，
  Wind profile 标注为全收益指数。必须验证名称、代码、发布机构、等权方式及全收益属性，
  不与普通万得微盘股指数 `868008.WI` 混用。请求上年12月1日至报告日的日线，年初必要时向前扩展至官方25日窗口起日；
  以 `MATCH` 点位填入 `special_indices`，保留人民币口径、点位单位和全收益说明。
  前收盘使用官方25日窗口的倒数第二日，年/月/周使用精确锚点；缺哪一日只留空依赖该日的指标，
  不用临近日或前值代替。BIAS25只使用官方最近25个交易日的同一指数点位。
- 公共报告只存规范化数据、实际日期、单位、获取时间和原始捕获的 SHA256；
  原始工具响应、诊断和请求清单仅在 gitignored `work/`。

## 尚未验收的数据

Wind 通用财务查询已返回中金所期权记录，但广泛查询恰为 100 条、没有完整性证明；
成交量标注“股”，IV 未标明单位，明确询问到期日仍只返回“最后交易日期”。
这些记录不用于补到期日、IV 或计算 PCR，也不替代现有官方完整合约行情。
ETF 期权链、同花顺正股等权仍需独立验证工具字段和身份；不使用近似指标替代。

`python -m unittest discover -s tests/python -p test_wind.py -v` 覆盖过期净值、币种、
身份、近期缺日、旧前缀裁剪、失败隔离、重复导入与 SEPA 不变；站点端独立复算 EMA
并验证 Wind 来源和净值口径。发布包中不包含 `work/`。
