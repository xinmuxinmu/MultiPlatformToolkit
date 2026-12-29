# QQ 音乐“卡了个卡”HTTP 协议与单局实现

## 2026-12-29 公开资源预检与免费单局实测

当日入口引用的三个启动文件均已更新。新版为 `src/settings.966db.js`、`main.20588.js`、`cocos2d-js-min.c0156.js`，主包为 `assets/main/index.dc856.js`，资源清单为 `assets/resources/config.a3a0b.json`。逐项校验值在 `match_card_game.py` 的 `_DECEMBER_ASSETS` 中。两版资源清单的 JSON 字段值一致，升级动画和两张地图的字节摘要未变。对照主包后，关卡控制、计时、地图适配和牌面操作相关模块在统一局部变量名后相符。新增的额外奖励功能未接入。

预检只接受完整、同一版本的启动文件组合。公开 GET 在超时、断连或 HTTP 502、503、504 时最多重读一次。未知版本、混合版本、资源摘要和地图校验失败均在生成订单前停止。日志分别说明入口、资源读取、资源校验或具体地图校验错误。没有调整账号请求、开局和结算的重试规则。

当日先使用不带登录态的正式公开入口跑通 `_verify_assets()`，取得两关已核对的地图。随后在当前所选歌手的普通卡池 `974419-1` 实测一局，双关通关后服务端确认奖励 10 次抽卡机会，独立回读余额 632 → 642、当日免费机会 1 → 0。没有抽卡。外层勋章仍为 14/35，Type15 的特殊 0/0 计数保留原值。

## 2026-11-30 第二日实测

当日独立读取确认免费机会1，卡池普通免费且开放；当天歌词卡签到和3局免费翻卡后余额为282。仅执行一局既有免费挑战，两关共327次合法点击、消除327张，实际耗时156203ms，Playing154656ms，13次实时心跳。服务端成功结算奖励5次抽卡机会；独立回读余额282→287、免费机会1→0。特殊Type15计数仍为0，不补造完成计数，没有再开局或消费抽卡机会。当天汇总见 [本轮记录](http_free_verified_20261130.md)。

## 2026-11-29 实测与自动接入

单局真实 HTTP 实验已通关两关，共实际点击并消除 327 张牌，峰值卡槽 7；实际会话 156,531 毫秒，其中 Playing 154,983 毫秒，成功心跳 12 次。服务端确认本局奖励为 5 次歌词卡抽卡机会；独立读取余额由 271 增至 276，今日游戏次数由 1 变为 0。没有抽卡、广告、购买、兑换或第二次开局。

同一歌词卡任务回读仍为 AchievedTimes=0（原 TotalTimes=0），保留原值；外层所选乐迷勋章再次回读为 9/34。这项收益属于歌词卡余额，不能写成勋章任务完成数增加。

core.MusicClient.match_card_challenge 已接入 _run_card_pools。它沿用当前歌手/卡池选择，仅在已有“全部免费任务、勋章、勋章任务、歌词卡池”开关门槛内执行，每池每轮最多一局。只有服务端成功且真实通关、奖励到账均确认时计完成 1 局；不按奖励张数计任务，不把待确认计成未处理。独立签到、访问、翻卡失败不阻断匹配游戏；未知状态保留安全数字回读并停止本局写入。今日已无次数，后续执行只会读取状态。

完整 QQ 离线回归为 270 项：258 项通过，12 项旧浏览器测试跳过。

核对日期：2026-11-29。资料来自正式公开页面及其静态 JS、Cocos 地图和动画资源。账号交互仅使用 HTTPS；牌局规划和规则回放为普通 Python 数值运算，不调用浏览器、桌面控制、本机 QQ 接口或原生 SDK。文中的字段名保持官方大小写。

## 核对范围与入口

正式入口：`https://game.y.qq.com/tmegames/qm_match_card/index.html`。真实歌词卡任务是数值 `TaskType=15`，并非外层勋章“参与翻卡挑战”的合成游戏入口。已只读核对的按钮 URL 参数键为 `_button/_hidehd/_miniplayer/biz/cardPoolId`，`biz=lyrics`，`cardPoolId` 与当前卡池一致。示例卡池为公开活动编号 `974419-1`。

真实记录的 `TaskID` 是正整数，`UniqueID` 为非空字符串，`AchievedTimes=0`、`TotalTimes=0`；`Btn.ContentType` 与 `Btn.Content` 均为空字符串。`TotalTimes=0` 不提供无限游戏授权：是否可开本次游戏只依据 `GetStartPage.LeftPlayTimes`。不通过猜测 `CgiTaskReport` 或伪造任务凭据报告游戏完成。

已确认的只读行为包括：现有登录态可以读取游戏首页与奖励配置；公开资源版本校验通过；两张地图为第 1 关 12 张、第 2 关 315 张；当前奖励配置名为“歌词卡抽卡机会”，数量为 5/10/15/20/25/30。本文档和离线测试本身不代表已经真实结算到账。

## 正式源码与固定资源

主游戏 bundle：`https://game.y.qq.com/tmegames/qm_match_card/assets/main/index.62521.js`，358900 字节，SHA256 为 `c1840f817be43bf6dce58e512b175d0646b6b8f804e68e0e59a76435bc78d6b8`。

| 相对入口目录的资源 | SHA256 |
| --- | --- |
| `src/settings.2c21c.js` | `258b2a60baa3f5636c40d9abf8299589178d039ad6dbe3f92f78a25ca94acafe` |
| `main.4929c.js` | `c2b4434f76cde42ac3377f4b64cbb8d7b9e6bbcd3cc76fae0a6401e5f86808b2` |
| `cocos2d-js-min.15c89.js` | `76b1d1d705f23043f9b0ffcaafa9bd2ea220be9c159ed23aca4f932f31bf0978` |
| `assets/resources/config.da966.json` | `d8648b968a90d2116e810424195afe3efd15a53ccb1bd541b449d4b147b39dd7` |
| `assets/resources/import/0c/0ceced919.92914.json` | `bdbd09dad4a175e75fc4e5f1fefa97a2cab30ea6749c8af88b8691ac60d39bb8` |
| `assets/resources/import/28/28ef27df-90c9-4dfa-b901-a53570128eb4.f4d81.json` | `71417f17c080dae5edbf4ac3f25b38657165d9e589c3c1bd57d3209eb5448534` |
| `assets/resources/import/78/783ca031-46ad-4ccc-baf3-1fd618b5d9bf.22d2e.json` | `8131b677b409e5b8d6a3f5f4348510cc7acc1b42a8b7b65c5947d38b38e4b218` |

上述动画 pack 中首个 asset 为 `popup_update_enter`，其 `_duration=34/24` 秒。地图解析和碰撞规则的来源及离线原 JS 对照说明另见 `tests/fixtures/qq_match_card/README.md`。运行时先检查当前 HTML 仍引用已核对的 settings/main/engine，再核对所有固定资源字节；资源变化时在生成订单前停止，不采用旧规则猜测新版。公开资源 GET 不携带 Cookie 或账号认证头。

平台 HTTP 包装来自公开 `tmegame-ext-gift-qm-v9.0.9-58190814-release.js`，548003 字节，SHA256 为 `79c1f2ade6af1e0b74edad80937404f7ac447f5203ce01c4ba450ff535a5e10b`；它由入口的 `/tmegames/common/` 路径加载。

## 服务、认证与状态判定

服务根地址为 `https://mapi.y.qq.com/`。游戏服务是 `match_card.MatchCardApi`，真实心跳服务是 `behavior_anti_cheat.AntiCheatApi`。请求为 JSON POST，使用现有登录态 Cookie 与对应 `X-Auth-Uid`，`X-Auth-App-ID=201915`、`X-Auth-Ticket` 与官方 QQ 平台分支保持一致。`temconfig` 明确规定歌词业务 `x-gopen-app-id=30000057`，星光卡业务为 30000058；本模块只支持歌词卡，不能沿用盖楼的 30000061。

`TmeUtil.requestWithPlatform` 只传递路径、请求体与 `x-gopen-app-id`；正式 SDK 决定 QQ 平台的 mapi 主机及账号认证头。SDK 默认底层超时为 `e.timeout || 10000` 毫秒。游戏 `net.NetBase.httpRequest` 默认有 2 次重试，`ReportHeartbeat/CheckGameResult` 包装显式 `retryTimes=0`。这些是官方网页行为，不是本适配器的写请求策略。

适配器对账号请求设置 15 秒 socket 超时、响应体上限 2000000 字节，检查 HTTP 200、`x-error-code`、`grpc-status` 及可见业务错误码，拒绝验证跳转和全部 HTTP 重定向。公开资源超时为 25 秒。所有写请求最多发送一次；超时只意味着未确认，不意味着服务端没有执行。错误文本为固定安全描述，不向日志返回原始响应、认证值、完整带签名 URL、订单号或任务凭据。

## 请求与响应字段

所有下表游戏方法的完整路径是 `/match_card.MatchCardApi/<方法>`，心跳除外。

| 方法 | 请求体 | 官方客户端使用的响应字段 |
| --- | --- | --- |
| `GetStartPage` | `{"CardPoolID":"<当前卡池>"}` | `RuleDesc`, `LeftPlayTimes`, `RankID`, `RuleID` |
| `GetRewardInfo` | `{"CardPoolID":"<当前卡池>"}` | `RewardRule.RuleDesc`; `RewardList[].RewardName/RewardImg/RewardNum` |
| `GenerateOrderID` | `{}` | `OrderID` |
| `StartGame` | `{"OrderID":"<原订单>","CardPoolID":"<当前卡池>"}` | `CreatedAt`, `LevelInfos`, `GlobalConf` |
| `SettleGame` | `{"OrderID":"<原订单>","ClearInfo":{...}}` | `ClearStatus`, `SettleInfo.RewardInfo` |
| `ReportHeartbeat` | `{"RuleId":<首页RuleID>,"UniqueId":"<原订单>"}` | `RetCode`, `RetMsg`, `NextHeartbeatMs` |

`ReportHeartbeat` 完整路径为 `/behavior_anti_cheat.AntiCheatApi/ReportHeartbeat`。这里是 `RuleId/UniqueId`，不能拼成 `RuleID/UniqueID`；首页是大写 `RuleID`。客户端要求 `Number(RetCode)===0`。本实现严格要求可解析的显式 `RetCode=0`，字段省略时保守停止，不将缺省值擅自当心跳已成功。

`LevelInfos` 中每关使用 `LevelNo`、`DurationSeconds`、`CardList`。牌面使用 `CardList[].CardID` 与 `ThumbnailImgLink`。`GlobalConf.UserPropList`、`MaxReviveTimes/MaxReviveTime`、`ReviveAddTime` 只影响道具或复活分支；当前单局实现不使用广告、道具、复活或牌组重排。正式首关地图名为 `levels/beginner-12`，第二关为 `levels/advanced-90030`，后者实际 315 张，不是 90030 张。测试域的 30 张 mock 地图不是正式关卡。

`ClearInfo` 的确切字段为：

```json
{
  "LevelNo": 2,
  "IsClear": true,
  "ClearTime": "实际结束时 Date.now() 对应的毫秒整数",
  "PauseTime": "实际总会话毫秒减实际 Playing 毫秒，再向下取整"
}
```

上例两个时间值的引号只是说明占位，线上发送的是整数。`ClearTime` 是当前墙上时钟的 epoch 毫秒，不是持续秒数，也不从服务端 `CreatedAt` 加一个编造的固定时长。`PauseTime` 单位同样是毫秒。未完成第二关而实际超时时，`IsClear=false` 且 `LevelNo` 为真实超时关卡。

`match_card_impl.EClearStatus`：0 Unknown、1 Success、2 Fail、3 CheckFail、4 OverClearLimit、5 EEClearResultEnergyNotEnough。官方包装还把数字字符串与 `EClearResultSuccess/Success`、`EClearResultFail/Fail`、`EClearResultCheckFail/CheckFail` 归一化；不能把任意非零值都当成功。

`CheckGameResult` 虽在 API 包装中定义且预期响应有 `Status`，但已核对的正式游戏生命周期没有调用点，未得到请求字段及恢复语义的证据，当前不猜测该方法。`GetRewardInfo` 是奖励展示配置，不是领取或到账查询。

## 心跳和真实时间

`GameSessionService.markPlaying()` 启动心跳，首个调用不延时。每次请求开始时记录时间，成功后用正且有限的 `NextHeartbeatMs` 替换上次间隔；缺省或无效时沿用上次有效值，初始为 3000 毫秒。下一次延迟为 `max(0, 当前间隔 - 本次请求实际耗时)`，即按请求开始到下次请求开始调度。网页失败后等待下一周期；适配器在未确认的心跳后停止本局并只读回查，不再提交通关结果。

配置中的 `minimumHeartbeatCount=3` 在当前 bundle 中仅用于日志，`settleOnce` 没有按该值额外等待的客户端门槛；不能为凑三次心跳而伪造时长或空等。正常 327 张逐张游玩自然覆盖多个真实周期。升级过场期间 store 的 game status 仍为 `playing`，所以心跳继续；`GameSessionClock` 的 Playing 计时则按关卡 phase 暂停。两者不可混为一谈。

`GameLevelController` 的倒计时使用单调时钟 `performance.now()`，每关开始时设定 `deadline=now+DurationSeconds*1000`，每 250 毫秒检查并在可见性恢复时刷新。其单位与最终 `Date.now()` 不同。适配器也以单调时钟推进实际 deadline：入场、求解计算、点击飞行及期间 HTTP 阻塞都消耗该关 Playing 时间，绝不把求解预算当游戏时长，也不通过暂停时钟挽回已经超时的局。

固定动画节奏：

- 首关入场最迟 `0.25+5*(2/24)=2/3` 秒，第 2 关为 0.25 秒；关卡倒计时已开始，因此属于 Playing。
- 每次卡牌点击到进入卡槽为 `3/24+8/24=11/24` 秒。本实现顺序等待真实到达后才点击下一张。
- 三消逻辑在到达后立即发生；`0.1+0.1+0.2=0.4` 秒的放大/缩回/淡出并行，不阻塞逻辑移除。
- 首关完成后 `GamePage.onLevelCompleted` 等待第二关图片预载和 `showDifficultyUpgrade(0, preloadPromise)`。升级动画最短 `34/24` 秒，退出淡出 0.12 秒；这段以及实际额外加载耗时计入 PauseTime。
- 第 2 关最后一次逻辑三消后立即 Complete，再 `onGameCompleted` 记录 `Date.now()`，不再等末三张的淡出。

单局实际时间由运行时推进与请求耗时决定，不硬编码提交某个完成时长。正常保守节奏约两分半；若服务端下发的真实时限不足以完成该节奏，会自然失败，不提交通关。

## 牌局生成、合法移动与结果来源

生产 `OfficialMapAdapter` 没有从 StartGame 获取固定 board seed，而是使用服务端牌面列表和公开地图在客户端随机生成牌组。`match_card_rules.build_board` 按原 JS 的随机调用次序生成一次；不反复重生成来挑容易的牌。对同一不可变牌局，`solve` 可做有界规划，但规划完成不等于已经玩过。

实际回放先检查高层或同层后绘制卡牌的矩形遮挡，再进行真实飞行等待，之后把牌加入 7 格卡槽、执行同面三消并更新已消张数。每一步都验证剩余牌与槽位状态。求解无解/超预算返回 None 时停止，不凭空通关。结束还用 `replay` 校验已经实际执行的动作，只有两关均清场才能产生 `IsClear=true`。

## 免费性、奖励回读与不确定性

开局前独立读取：

1. `music.medalCard.MedalCardSrv/GetCardHomepage {PoolID}`：要求 `SVipPoolInfo.SVipPool=false`、`SinglePrice=0`、`TenPrice=0`、`StatusInfo.Status=0`，并记录 `RemainDraws`。
2. `music.medalCard.MedalCardTaskSrv/GetTaskList {GroupKeyType:1,GroupKey:<pool>,From:1}`：要求唯一匹配真实 Type15/歌词业务/同卡池入口，记录 TaskID 与 UniqueID。这里 `Svip` 是账户身份布尔值，为 true 不等于该池收费。
3. 游戏 `GetStartPage`：剩余次数为 0 时只返回状态，不生成订单；有次数但 RuleID 缺失时停止。
4. `GetRewardInfo`：保留候选奖励名与数量，不把公开文字概率当到账凭据。
5. 校验全部正式公开资源版本后，才生成一个订单并开一局。

结算后只读回查一次 `GetStartPage`、`GetCardHomepage` 和同 TaskID+UniqueID 的 `GetTaskList`。确认成功必须同时满足：本地真实双关清场、服务端 ClearStatus=1、SettleInfo.RewardInfo 与预检候选一致、游戏次数正好减一、卡池 RemainDraws 正好增加 RewardNum。任务计数不更新时保留实际读到的值，特别是 TotalTimes=0 的特殊记录，不伪造任务“1/1”。

成功弹窗的“收下奖品”只关闭弹窗并回首页，已核对的 `Main.onGameSessionEnded` 没有独立领奖 HTTP；不再猜测调用一次领奖接口。也不消费已到账的抽卡次数。

网页 `startWithReusableOrder` 在同一内存会话中保留 OrderID，StartGame 失败后可以沿用它；`settleOnce` 缓存成功响应并禁止改变已经记录的四个 ClearInfo 字段。网页 `Main.settleWithRetry` 允许用户手工选择以同一 OrderID 和同一 ClearInfo 重试。这说明不能随意更换订单或修改结算数据，但并未证明任意网络失败都可安全自动重发。

本适配器更保守：GenerateOrderID/StartGame/Heartbeat/SettleGame 任一不确定后，不重发写、不生成替代订单、不重排牌、不再开另一局。外层会独立只读回查安全次数、余额和任务进度一次，存入 `MatchCardGameError.readback`；已经完成结算后回读的异常不再二次回读。即使回读发现余额增加，也不把缺失的服务端结算确认补造成“成功”。

## 代码入口与验证

- `src/modules/qq_tasks/match_card_game.py`：`parse_match_card_target(url)`、`play_free_match_card_game(client,pool_id)`、`MatchCardGameError(message,changed=False,readback={})`。
- `src/modules/qq_tasks/match_card_rules.py`：公开地图 pin、一次牌组生成、遮挡、7 槽三消、有界求解和合法回放。
- `tests/test_qq_match_card_game.py`：28 项离线测试通过，包括正式双图 327 张逐张计时、真实求解耗时导致超时、阻塞心跳导致超时、实际 TotalTimes=0、只生成一次、未知写后回读、结算不重试、奖励余额增量、AppID/服务/JSON、重定向/HTTP/gRPC/异常体拒绝和凭据不外泄。

成功返回含 `ok/verified/already/played/cleared/earned/remaining`、前后抽卡余额以及实际点击数/消除数/时长/心跳数，不返回订单、任务身份、牌面资源链接或凭据。真实超时且服务端 Fail 与只读状态一致时返回 `ok=false,verified=true,cleared=false`；这不是任务完成。任何异常的 `changed=true` 表示本局可能已有服务端状态变化，调用方不得据此自动重开。
