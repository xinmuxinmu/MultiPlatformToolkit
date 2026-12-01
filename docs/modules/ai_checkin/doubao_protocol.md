# 豆包签到协议核查

核查日期：2026-11-29 至 2026-12-01，Asia/Shanghai。最新结论：12 月 1 日原生客户端已成功签到，独立 HTTP 只读查询确认当日状态及新增 200 点奖励；生产 HTTP 流程也能正确返回“今日已签到”。此前 `710010702` 的触发原因仍未确定，今天尚未取得未签到状态下的 HTTP 领取成功回执，不能据此宣布自动领取已修通。

## 已核实的官方调用链

当前 V3 活动页将 `daily_signin` 映射为每日任务，状态读取：

```text
POST /alice/ug/campaign/v3/detail/
{"campaign_group_code":"pc_incentive_task_mvp_v3"}

data.tasks[campaign_code=daily_signin].daily_checkin.checked_in_today
```

每日任务未签到时，官方按钮调用 `onCheckIn`，以活动组标识作为 `scene`：

```text
POST /alice/ug/campaign/landing/checkin
{"scene":"pc_incentive_task_mvp_v3"}
```

官方页面此处没有传 `biz_params` 或 `AgwCommonParam`。SDK 虽然提供 `/alice/ug/campaign/item/reward/claim/`，但每日签到分支在进入通用领奖逻辑前已返回；没有证据可以把该接口作为签到替代接口，或把 `scene` 改为 `daily_signin`。

对应官方前端资源（本次实时页面仍引用这些 hash）：

- `agent-explore_page.6a40f859.js`：每日任务归一化、任务按钮分发、`onCheckIn` 与 `DailyCheckIn` 调用。
- `2702.094858be.js`：`ugCampaign` 服务初始化与通用奖励领取逻辑。
- `6534.3ffc4351.js`：`DailyCheckIn` 与 `ClaimCampaignReward` SDK 定义。

## 真实客户端核验

此前的隔离 Chromium 活动页测试只能证明该网页环境的结果。本次通过已安装豆包客户端的本地诊断接口捕获了真实客户端按钮请求：

- 客户端运行版本 `2.37.18`，前端 runtime `3.46.11`，Chromium `147.0.7727.149`。排查期间磁盘安装资源发生更新，磁盘 manifest 后续版本不能覆盖此次请求中实际记录的版本。
- 在内存中对比客户端与 HTTP 实现的 `sessionid`、`sessionid_ss`、`uid_tt`、`sid_tt`，四项均一致；未保存其值或摘要。
- 13:49:43 左右，对唯一可见的“立即签到”按钮提交一次点击，捕获到一次领取请求。
- 请求路径、`scene` 与上述官方调用链一致。请求查询参数含客户端生成的 `a_bogus`、`msToken`、`fp`，线上请求头含原生网络层附加字段。只记录字段名，不记录这些参数的值。
- 该请求使用 HTTP/2，返回 HTTP 200、业务码 `710010702`、消息“系统错误”。没有收到 `data.checked_in=true`。
- 原生前端日志同样记录 `sidebar_card_popup_check_in_failed` / `ApiError`，未提供更具体的 `cause` 或 `error_details`。

与捕获匹配的原生失败日志时间为 2026-11-29 13:49:43.969 +08:00，`logId=20261129134943A1193E8DEC5E179D3CE0`（本机 `saman_frontend_2026.1129.0.log` 第 502 行）。此编号已加入脱敏报告，可供平台侧按日志追查；它本身未给出失败原因。

这证明本次错误也出现在真实客户端通道。现有证据不足以确定其具体后端原因，也不能据此断言账号不支持签到或官方接口永久无法使用。

后续只读检查磁盘 `2.38.12` 安装资源：`side_panel.js`、`async/chat-startup.js` 中的签到 SDK 仍使用相同接口和字段，新气泡入口仍分发 `targetCardGroupId`。未找到签到专用的 `710010702` 定义或实质协议变化；未再次启动客户端或提交领取。此项静态检查不代表已经实测 `2.38.12` 的领取结果。

## 到账复核

此次点击后，独立 HTTP 只读复核仍为：

```json
{
  "checked_in_today": false,
  "last_checkin_date": "2026-11-25",
  "total_days": 9
}
```

`POST /alice/ug/campaign/quota/records/` 的官方奖励记录共 9 笔每日签到，每笔 200，来源 `pc`；最近一次为 2026-11-25 21:17:43 +08:00。本次未出现新增奖励。这些记录确认该账号过去签到成功，不能把过去成功与今天失败混为一谈。

## 实现边界与证据

生产流程保留严格状态和领取回执判断，保留业务错误码，不自动重复领取。V3 领取返回 `710010702` 后，仅追加一次相同活动的只读详情复核：明确 `checked_in_today=true` 时报告“回执异常，复核确认今日已签到”；为 `false` 时继续报告失败并注明未签到；活动不匹配、状态缺失或读取异常时保留原错误并注明状态未确认。此复核不代表奖励到账，也不再次发送领取请求。其他错误、401/403 和旧版活动不增加复核。

本次没有加入未经证实的备用领奖接口、额外身份头、签名猜测或 GUI 回退。

另修正了陈旧的前端运行时参数：生产原先固定 `runtime_version=3.42.0`，现从活动安装目录中 `entry-moa/main.js` / `entry-main/main.js` 的共享上下文注册读取固定值。当前磁盘客户端 `2.38.12` 对应 runtime `3.47.3`；原生捕获中的 `3.46.11` 属于当时运行的 `2.37.18`，不能直接照抄到新版本。读取缺失、无效或入口冲突时使用原有 fallback，避免任意版本字符串匹配。

14:52 +08:00 使用修正后的 HTTP 实现及 `2.38.12` / `3.47.3` 上下文只提交一次领取，仍返回 `710010702`。新增的只读复核随后确认同一活动 `checked_in_today=false`，没有再次提交领取。这是 HTTP 兼容性验证，不是运行 `2.38.12` 原生界面的验证；运行时字段修正未使本次签到成功。

## 活动规则与只读原因排查

2026-11-29 14:53 +08:00 的七项官方只读查询均返回 HTTP 200、业务码 0；此诊断脚本未提交领取：

- `basic/launch` 确认已登录且仍返回同一 V3 活动组。
- V3 详情仍为今日未签到、最近签到日期 `2026-11-25`、累计 9 天，每日奖励 200。每日任务实际没有 `reason_code`、`toast`、`action` 或资格限制字段。
- `campaign/list/` 仍列出活动并给出活动规则链接，没有明确的失效或受限原因。
- `campaign/quota/records/` 仍为 9 条历史签到记录，没有新增。
- `activity_reward_quota/` 返回空 `entitlements`，但官方余额页所用 `quota_balance/detail/`（`product_line=membership`）返回赠送额度 `1,600`、8 笔未到期“活动赠送额度”。前一接口的空数组不能解释为没有活动奖励余额，也不能解释当前失败原因。
- `error_display_config/` 的 16 项映射不包含 `710010702`，无法从中得到该错误的签到含义。

余额查询参数及显示语义取自官方 `member/quota-usage-detail` 页面引用的 `member_quota-balance-detail_page.ec028016.js` 和枚举模块 `15805`：默认 ProductLine 为 `membership`，Gift 类别为 `3`，余额直接显示服务端的 `total_remaining_amount`；页面说明仅展示未到期额度。本次未猜测产品线，也未将历史奖励总数直接当作当前有效余额。

官方《豆包激励活动三期规则》明确每日签到每天可领取一次、次日刷新，未列出“签到 9 次”或“累计 1800”上限；规则中的“最多同时持有 10 次”指邀请奖励的额度重置机会，每笔活动赠送额度的 30 天是有效期。不能把这些规则误用于解释当前失败。规则也说明 PC 双端共享任务进度与奖励。

可重复执行的脱敏诊断脚本为 `data/ai_checkin/probes/doubao_diagnostics_readonly.py`。它只允许上述七个读取路径，凭据仅留在内存，保存经过字段白名单筛选的状态摘要；导入脚本不会加载凭据或发起请求。另一个 `doubao_runtime_verify_once.py` 明确包含一次真实领取，不能作为只读诊断脚本运行。

脱敏现场报告：

- `data/ai_checkin/doubao-native-verification-2026-11-29.json`：真实客户端请求、响应摘要。
- `data/ai_checkin/http-verification-2026-11-29.json`：此前测试与本次复核结果。
- `data/ai_checkin/doubao-reason-verification-2026-11-29.json`：七项官方只读查询、任务字段、历史奖励与有效余额摘要，领取次数为 0。
- `data/ai_checkin/doubao-runtime-verification-2026-11-29.json`：修正运行时后的单次 HTTP 领取及只读复核，领取次数为 1。

离线回归：`src/modules/ai_checkin/tests/` 共 35 项通过（豆包 29 项、Qoder 6 项）；`tests/test_ai_checkin_config.py` 3 项通过。测试使用模拟响应，不提交领取。诊断脚本已通过编译检查。

## 2026-11-30 跨日复核

用户提供的 00:00:50 运行结果仍为 `710010702`，新增的一次只读复核确认今日未签到。00:07 +08:00 再次独立执行七项只读查询，没有提交领取，结果为：

- 客户端上下文仍为 `2.38.12`，runtime `3.47.3`；服务端时间为 2026-11-30 00:07:20 +08:00。
- 登录状态正常，活动组仍为 `pc_incentive_task_mvp_v3`。
- 今日奖励由 11 月 29 日的 200 变为 400，但状态仍为 `checked_in_today=false`、`last_checkin_date=2026-11-25`、`total_days=9`。奖励数额变化本身不能说明领取失败原因。
- 历史签到奖励仍为 9 笔，没有新增；余额页仍显示 8 笔未到期活动赠送额度，合计 `1,600`。

这次跨日结果不能视为昨日已签，也不能解释为已解决。新证据保存在 `data/ai_checkin/doubao-reason-verification-2026-11-30.json`；诊断脚本现按北京时间生成报告日期，不会覆盖前一天的证据文件。

本地活动安装目录和版本信息与昨日记录一致：`Doubao.ini` 仍指向 `app`，manifest 为 `2.38.12`，两个入口的 runtime 注册仍为 `3.47.3`；没有昨日逐文件哈希，不能据此认定整个安装目录内容完全未变。官方任务页将 `reward_summaries`（缺省为 `daily_checkin.reward`）中的金额用于显示，未发现按周一或日期在前端翻倍的计算；领取仍仅传 `{scene: campaignGroupCode}`，不传奖励金额或连续天数。因此 400 目前只能记录为服务端数值变化，不能据此猜测新的领取参数。

00:20 +08:00 另核实官方页面使用的独立 V3 入口开关：同源 `POST https://www.doubao.com/biz/get_campaign/v3/status/`，请求体为 `{"app_id":582478,"pc_version_num":23812}`，路径没有 `/alice` 前缀。返回 HTTP 200、业务码 0、`hit_v3=true`，与 launch 的 V3 活动组一致。官方页面仅在 `hit_v3===true` 时选择该组，否则显示不可用；这是入口开关，不是领取资格或成功到账的保证。此查询未提交领取，脱敏记录为 `data/ai_checkin/doubao-gate-verification-2026-11-30.json`，可重复执行脚本为 `data/ai_checkin/probes/doubao_gate_readonly.py`。

00:00:50 的历史日志和状态文件未保存响应头，无法恢复那一次请求的追踪编号。生产实现现仅在失败的 JSON 对象响应中，保留响应头 `x-tt-logid` 中通过长度和字符校验的编号，并在错误消息中追加 `logId=...`；不保存其他响应头，响应体中的同名内部字段不能冒充编号。HTTP 正常返回和 HTTPError 两条路径均覆盖，领取请求的编号不会被详情复核覆盖，没有新增请求或领取重试。长驻应用需要重启后加载此模块改动。这项改动仅补充追查证据，未解决 `710010702`。

本日离线回归：`src/modules/ai_checkin/tests/` 共 40 项通过（豆包 34 项、Qoder 6 项），`tests/test_ai_checkin_config.py` 3 项通过，合计 43 项。新增覆盖失败响应追踪编号、异常响应头、响应体伪造字段以及复核不能覆盖原领取编号。本轮仅发送上述只读查询，未提交真实领取。

报告不含 Cookie、令牌、签名值、设备标识或私钥。后续若获取平台错误码含义或新的成功请求，应优先对照同一活动、同一账号、同一日期的服务端状态和到账记录，再决定修改实现。

## 2026-12-01 原生成功与 HTTP 状态识别复核

用户反馈今天客户端签到成功，活动页截图累计获得 2,000 点。本轮先运行原有七项只读诊断，再以生产 `core._run_doubao(dry=False)` 入口复核；诊断包装器仅放行读取路径，任何领取路径都会在发出请求前被阻止。本轮真实领取次数为 0。

20:34 +08:00 官方服务端返回：

```json
{
  "campaign_code": "pc_incentive_task_mvp_v3",
  "checked_in_today": true,
  "last_checkin_date": "2026-12-01",
  "continuous_days": 1,
  "total_days": 10
}
```

与 11 月 30 日的累计 9 天、最近签到 11 月 25 日相比，签到天数新增 1 天。奖励记录共 10 笔，每笔 `amount="200"`、`unit="POINT"`、`source_platform="pc"`，分页 `has_more=false`；最新一笔时间为 **2026-12-01 20:31:19 +08:00**。这 10 笔合计 2,000 点，与截图累计值一致，证明今天确实新增了 200 点签到奖励。

余额页同次查询显示 8 笔未到期活动赠送额度，合计 1,600。累计获得额度与当前可用余额是不同口径，不应把截图 2,000 当作当前有效余额，也不能因有效余额仍为 1,600 而否定今天新增的奖励记录。

本机 `saman_frontend_2026.1201.0.log` 第 739—741 行记录：

- 20:31:18.235：`sidebar_card_popup_action`，`buttonId=checkin`、`interactionType=CheckIn`，活动组仍为 V3，任务仍为 `daily_signin`。
- 20:31:19.153：`sidebar_card_popup_action_result`，`outcome=exit`、`durationMs=918`；紧接着 `sidebar_card_popup_emptied`。该日志与奖励记录时间相符。`exit` 只说明此 UI 操作退出，成功依据仍是服务端签到状态与奖励记录。

这些事后日志没有保存成功请求的完整网络上下文或领取响应，无法恢复这次成功请求的签名，也不能证明签名、请求头或后端规则发生了什么变化。安装资源 `side_panel.js`、`async/chat-startup.js` 的签到 SDK 仍使用 `/alice/ug/campaign/landing/checkin`，没有发现改用领取接口或新增必传字段的证据。

安装目录客户端版本仍为 `2.38.12`，两入口注册的 runtime 仍为 `3.47.3`。同日本地 `gecko_cache` 的 `desktop2_web_resource/7712705984896024602_unzip/cn/apps` 两入口则注册 `3.47.4`，文件字节数与安装副本不同；缓存存在不能证明它已用于成功请求，也不应据此直接替换生产请求版本。当天 20:30:46.960 的前端日志第 608 行仍记录 `pc_version=2.38.12`、`runtime_version=3.47.3` 的上下文；这条启动期日志同样不是 20:31:19 领取请求的捕获。上述版本差异作为线索保留，不用于判断 `710010702` 的根因。

当日本地自动签到日志仍保留 00:04:29、15:44:03、15:49:55 的 `710010702` 及“复核确认今日未签到”。因此今天的恢复发生在这些失败记录之后；仅凭原生成功和此后的已签状态查询，尚不能判定 HTTP 领取已恢复或确定旧错误的原因。

20:38 与 20:42 +08:00 的生产入口复核均返回：

```json
{"ok": true, "status": "already", "message": "今日已签到"}
```

生产入口只调用 `basic/launch` 和 `campaign/v3/detail/` 两个读取接口；奖励明细由诊断脚本独立读取，没有触发重复领取。证据保存在：

- `data/ai_checkin/doubao-reason-verification-2026-12-01.json`：七项只读状态、奖励条数和有效余额。
- `data/ai_checkin/doubao-success-verification-2026-12-01.json`：生产入口结果、逐笔脱敏奖励金额/时间/来源、累计金额和本地签到事件摘要。
- `data/ai_checkin/doubao-runtime-observation-2026-12-01.json`：安装与缓存入口的静态运行时版本、字节数，以及启动期日志中的版本摘要；该项未发出网络请求。
- `data/ai_checkin/probes/doubao_success_readonly.py`：可重复执行的只读复核工具，凭据仅在内存中使用，不保存原始日志行或奖励记录标识。

另修正了 V3 成功判断的一处误报：此前失败响应只要文案包含 `already` 或“已领取”，可能在检查 HTTP/业务码前被当作已签；`checked_in="yes"` 等非布尔回执也可能被当成成功。现在 V3 必须先通过 HTTP/业务状态校验，再以 `data.checked_in is True` 确认领取；缺少有效回执时明确显示未确认，接口文案仅作为提示。原有 `710010702` 单次只读复核及旧版协议兼容行为保持原样。这项修正防止误报，不解释此前系统错误，也不代表已取得 HTTP 自动领取成功证据。

本轮离线回归：`src/modules/ai_checkin/tests/`、`tests/test_ai_checkin_config.py`、`tests/test_ai_checkin_core_live_results.py` 共 53 项通过，另有 49 项参数子测试通过。新增覆盖错误响应文案、非布尔回执、布尔真值回执和旧版协议兼容。后续领取验证应从服务端明确未签到的当天状态开始，取得 HTTP 成功回执并独立复核奖励新增，才能判断自动领取是否恢复。

## 2026-12-01 截图中其他任务的接入

根据截图所示“拉上团队”“每日工作任务”“选择工作领域”“整理资料成文档”等卡片，扩展 V3 流程以读取同一份实时任务详情。当前只读快照返回 `c2b_guide`（状态 Unknown）、`select_work_fields`（Created，CompleteThenClaim）、`xpert_entry`（Unknown）和 `daily_signin`（Rewarded）；截图中的每日工作与文档任务本次没有出现在服务端列表中。因此本次没有真实领取其他任务奖励。

领取条件和字段遵循当前客户端 `async/94241.js` 的任务卡片逻辑：CompleteThenClaim 仅在状态 Completed 且服务端返回实例 `task_id` 时领取；DirectClaim 仅在状态不是 Unknown 或 Rewarded 时领取，并要求活动组与任务代码；`pc_task_complete_work_task_daily` 还必须使用服务端返回的实例 ID、活动组和任务代码。领取后重新请求 V3 详情，只有同一活动中的任务状态变为 Rewarded 才记为确认。缺任务字段、未知状态、或任务仅处于 Created 时跳过；不发送 `/alice/ug/event/report` 来伪造完成，也不自动操作团队邀请、领域选择或第三方页面。

生产流程会在已签到或本次签到结果中附带其他任务的已确认、失败和待确认计数。模拟回归覆盖普通文档任务、每日工作特殊参数、团队 DirectClaim 参数、未知/未完成任务跳过、失败回执和已签到后继续处理；`src/modules/ai_checkin/tests/` 共 50 项通过。此次新增仅用模拟领取响应验证，没有对真实账号发送其他任务领奖请求。
