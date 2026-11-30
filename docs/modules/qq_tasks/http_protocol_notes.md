# QQ 音乐免费任务 HTTP 协议研究

研究日期：2026-11-29。本文区分官方生产代码、只读账号响应、离线规则验证和真实账号写操作。离线游戏结果不代表账号完成或奖励到账。

## 当前范围与账号状态

- 已保存的 QQ 音乐 Cookie 可以读取游戏首页，不需要重复登录。
- 合成勋章使用 mapi.y.qq.com 平台认证协议，与农场 apigame.y.qq.com 的 quickSession/HMAC 协议不同。之前走错协议的失败不能解释为登录失效。
- 研究阶段仅调用合成游戏 GetStartPage。当时实际读到免费体力 1/1、AntiCheatRuleID=6、RankID=24、8 个 MergeItems。本文初次编写时尚未开局、报告心跳或提交结算，后续真实测试由主任务统一执行。
- 任务来自所选勋章 974436，但 mini_game_singer 的官方入口 id=974419。游戏 ObjectID 必须取 URL 的 id，不能替换成所选勋章编号。
- 不执行广告领取体力、广告复活或广告奖励翻倍，不伪造广告 token，也不付费。

## 官方资源与版本固定

生产入口：https://game.y.qq.com/tmegames/qm_merge_arena/index.html

| 资源 | 官方 URL |
| --- | --- |
| 游戏主包 | https://game.y.qq.com/tmegames/qm_merge_arena/assets/main/index.10ae9.js |
| 引擎 | https://game.y.qq.com/tmegames/qm_merge_arena/cocos2d-js-min.c8011.js |
| SDK | https://game.y.qq.com/tmegames/common/tmegame-ext-gift-qm-v9.0.9-58190814-release.js |
| 游戏设置 | https://game.y.qq.com/tmegames/qm_merge_arena/src/settings.2ed1e.js |

引擎自报 cc.ENGINE_VERSION=2.4.7，内嵌纯 JavaScript Box2D 自报 2.3.2。main.184ab.js 的 Creator 2.4.11 注释与引擎自报版本不同，不能根据注释假定物理引擎版本。

生产适配器在应用 data/qq_tasks/merge_assets 缓存完整公开资源包，不缓存认证信息。Python 启动前和 Node 加载前均校验 SHA256：

    cocos2d-js-min.c8011.js
    1195fbb17f8a7376cf154a872e8112b77d1aaea78dce8cbbebc18b87e35c955d

    assets/main/index.10ae9.js
    ad47ea45dd25723f6d35c91617d95cf2a4a10d79b806847e145a494bda1443d3

缺资源时只下载上述固定公开版本，不追随版本升级、不执行未知代码。下载/hash/离线物理预检失败时不开局。依赖为系统 Node.js，通过 shutil.which 检测，不依赖 Codex 临时目录或专属 Node 路径。Windows 子进程使用 CREATE_NO_WINDOW。

merge_runner.js 在隔离 VM 捕获 Browserify 模块表，不执行网页启动项，只加载：

- 引擎模块 368：无模块依赖的纯 JavaScript Box2D；
- merge_arena_protocol、merge_arena_tuning、merge_arena_runtime；
- cc._RF 只提供空模块登记函数；cc.sys 不提供 localStorage，因此始终使用官方默认调参。

没有浏览器、DOM、画布、QQ 音乐客户端、本机应用接口依赖。Node 不接收 Cookie、UIN、session、订单号或任意认证响应，只接收白名单关卡规则、CreatedAt 和公开显示字段。认证与 HTTP 留在 Python 进程。

## 平台认证与响应判定

官方 TmeGameSdk.request 使用 SDK requestWithPlatform：

    POST https://mapi.y.qq.com/{serviceName}/{method}
    Content-Type: application/json
    Origin: https://game.y.qq.com
    Referer: https://game.y.qq.com/tmegames/qm_merge_arena/index.html
    Cookie: 已保存的 Cookie
    X-Auth-App-ID: 201915
    X-Auth-Ticket: 已保存的 Cookie（官方 SDK 传 document.cookie）
    X-Auth-Uid: 账号 UIN
    x-gopen-app-id: 30000060
    devopsid: 0

禁止记录认证头的实际值。无需为合成游戏创建 quickSession 或构造农场 HMAC。

HTTP 200 不代表业务成功。官方 SDK 同时检查响应头 x-error-code / grpc-status 与 x-error-message / grpc-message，以及响应体预期字段。适配器拒绝非零状态头、业务错误码、验证地址、非对象或超大响应，错误只输出安全摘要，不输出响应体/认证信息。

## 游戏协议

服务名 merge_arena.MergeArenaApi，全部在 mapi.y.qq.com。

### GetStartPage：已验证

    {"ObjectID":"974419"}

返回 Stamina.CurrentStamina / MaxStamina、广告体力信息、AntiCheatRuleID、RankID、MergeItems[]，可能有 AdBlindBoxBid。

首页不返回实际关卡目标、时限、掉落权重或分值，不能用预览/Mock 配置替代。

### 订单与开局：源码核对，研究阶段未调用

    GenerateOrderID {}
    → OrderID

    StartGame {OrderID:服务器订单, ObjectID:URL中的id}

开局返回 CreatedAt、LevelInfos[]、GameConf：

    LevelInfos[]:
      LevelNo, TargetScore, DurationSeconds
      MergeItemRules[]: Level, DropPercent, MergeScore
      Award: AwardNum, AwardName
    GameConf:
      ReviveConf: MaxTimes, AddSeconds, ClearTopPercent
      ObjectInfo: Name, SupportColor
      RewardMultiplier

如果一组 MergeItemRules 中任意 Level=0，官方 Host 对整组等级加 1。适配器复现该行为。GameConf 保留实际服务端值，不改写成有利规则；只是不调用广告复活或翻倍分支。

StartGame 官方 retryTimes=0。适配器对订单、开局、结算均不自动重试；不确定写入标记 changed=True，交由任务回读确认。

### 结算：源码核对，研究阶段未调用

    SettleGame {
      OrderID,
      LevelResults: [{
        LevelNo, Score, EndReason,
        StartedAt, EndedAt, TotalPausedDuration
      }]
    }
    → PassedLevelCount, TotalLevel, Award, CanDoubleAward

官方当前代码没有逐次“落子 HTTP”或“合成 HTTP”接口。落子、碰撞、随机、计分和关卡判定在本地进行，因此必须运行实际本地规则，不能编造分数直接结算。

官方 MergeArenaSession.settle 在通过关卡数为 0 时不调用 SettleGame，只创建本地零奖励结果。适配器同样不提交零通过局。

结算后独立重新读取首页，验证体力是否精确减 1，settled 与 stamina_confirmed 分别返回。最终勋章完成与奖励到账仍须 task_list 对应任务 AchievedTimes 回读，不以本地分数或 HTTP 200 代替。

## 心跳

服务 behavior_anti_cheat.AntiCheatApi，方法 ReportHeartbeat：

    {"RuleId":6,"UniqueId":"实际服务器OrderID"}

- 使用首页实际规则号和本局真实订单，不能复用另一局或预览值。
- 响应 RetCode=0 才通过。
- StartGame 成功后立即开始，默认间隔 3000ms。
- 响应 NextHeartbeatMs 为正数时按服务器值调度，扣除本次请求耗时。
- 官方 retryTimes=0，退出/结算停止。
- 适配器心跳失败即停止，不继续提交未验证结果，不盲目重发。
- 服务端反作弊详情未公开，不能声称知道阈值、保证验证通过或绕过校验。

## 实际本地规则与物理

merge_arena_runtime 不积分物理运动，生产游戏视图用 Cocos/Box2D 维护真实坐标与接触。只运行 runtime 并任意挑两个同级 piece 调用 mergeBadges 不能视为实际游玩。

### 官方默认配置

    board width=570, floorY=-442, spawnY=426
    deathLineY=198, warningLineY=98, warningY=64
    MAX_MEDAL_LEVEL=8
    radii=[0,45,60,75,90,112.5,135,157.5,180]

    gravity=1200, dropSpeed=20, mergeKick=80, mergeDrift=0.35
    badgeFriction=0.05, badgeRestitution=0.1, badgeDensity=1
    wallFriction=0.1, wallRestitution=0.05
    bullet=false, fixedRotation=true
    dropCooldownSeconds=0.55, levelPassDelaySeconds=0.85
    medalSettleAgeSeconds=2, enteredFallbackAgeSeconds=2
    overLineFailSeconds=1, maxRuleDeltaSeconds=0.25

Box2D 比例 PTM_RATIO=32，速度/重力/位置均按此换算；速度和位置迭代均为 10。公开主启动脚本 frameRate=60。PhysicsManager.enabledAccumulator 默认 false，因此每真实显示帧固定 Step(1/60,10,10)，不按大 dt 快进多次积分。

运行器按 performance.now 的绝对 60Hz 截止时间排真实帧，丢掉赶不上的额外帧、不做快进补步。session 计时按每帧实际单调时间，并按官方 0.25s 上限截断。不能先瞬间算分再等待补时间。Python 另外用 time.monotonic 测量。

### 墙面、随机与落子

左右静态墙中心 x=±335、宽 100、高 1468、y=-8；地板中心 (0,-492)、宽 970、高 100。

下一枚等级按本关真实 DropPercent 权重，由 Math.random 选择；初始化两枚预告，落子推进队列再抽下一枚。当前协议没有发现服务器随机种子或预设序列。生产运行不替换/操纵随机数。

仅 phase=running、未暂停、冷却归零时允许落子。x 限制在左右边缘减半径范围内，y=426，速度 (0,-20)。合法落点策略只读取当前棋盘和下枚等级，优先与同级可见勋章接触，否则选择较低堆叠表面。

### 真实接触合成

- Box2D BeginContact 检测两枚勋章后调用官方 board.mergeBadges。
- 必须是不同、仍在 board 的同级 piece，等级小于 8。
- 按源等级实际 MergeScore 加分；缺少该等级规则时才使用官方源等级数值回退。
- 新位置为两个旧 piece 平均位置；水平速度 (vx1+vx2)*0.35、向上速度 80；entered 继承两者或值。
- 旧 piece 立即从 board 删除，同一步多接触不能重复加分。
- Cocos 在 Step 后刷新延后创建，在 EVENT_AFTER_UPDATE 回收旧节点；运行器也只在 Box2D 解锁后增删 body。
- 合成到 8 级播放动画，不把新 piece 留在 board；不能误加一个找不到 body 的顶级节点。

### 计时、失败与记录

第一枚实际落下才启动关卡计时。每关开始重置棋盘、冷却和随机队列。

每帧先同步真实物理坐标/速度并增加 age；当 top<198 时 entered=true。top>198 且 entered 或 age>2 即越线，连续 1 秒失败，恢复线下则累计归零。age>2 且 top>98 显示警告线。

Session.update 优先级：分数达到目标→Passed；否则时间归零→Timeout；否则连续越线 1 秒→OverLine。枚举 Unknown=0、Passed=1、Timeout=2、OverLine=3、Quit=4。

官方 clockOffset=StartGame.CreatedAt-Date.now，serverNow=Date.now+clockOffset。时间字段为毫秒，第一落子记录 StartedAt，真实关卡结束记录 EndedAt，真实暂停计入 TotalPausedDuration。运行器直接使用官方 Session 记录，不倒推、改写或编造时间。实际游戏模式不用假时钟；假时钟仅存在于离线 self-test。

## 离线验证与实际限制

测试覆盖入口归属/拒绝外站重复参数、平台认证、grpc错误头、免费体力/依赖检查、开局不重试、白名单子进程输入、心跳schema、真实计时、结算一致性、零关不结算、体力独立回读、官方实际碰撞计分、不同等级不合成、最高级消失、hash篡改拒绝。

离线纯规则 probe 另查权重队列、暂停计时、Timeout/OverLine 原始判定。真实墙钟离线局运行约 6.2 秒，11 次实际落子、7 次真实合成，得分 9，自然通过目标 8；不是快进后等待。这些目标/分值只属离线夹具，不是实际账号关卡配置。

资源缓存时官方物理测试无需联网；未缓存时该测试组跳过，普通单测不会下载资源。生产预检下载固定资源并通过离线 probe 后才可创建订单。

后续主任务已实际完成免费开局、按真实关卡规则运行、心跳、结算发奖及任务回读，结果见下一节。外层勋章未记入的具体原因仍未确认。不能把离线通关当成真实账号完成；任何请求或验证失败均停止，不靠重开、伪造得分/广告/时间补救。

## 2026-11-29 实际结算与外层任务复核

主任务已完成一局真实 HTTP 合成：47 次落子、34 次实际物理合成，26.833 秒通过 2/2 关，分数分别为 21、81；`SettleGame` 返回 10 乐迷值，独立首页回读体力从 1 变为 0。此记录更新前文研究阶段尚未执行的状态。

该次结算后，所选勋章的合成任务仍为 `AchievedTimes=0, TotalTimes=1, Status=0`，总完成数保持 `9/34`。`NeedReportCondition=0`，`ExtInfoStr` 为空。原因尚不能从公开客户端代码确定，不能把服务端奖励与外层任务进度视为同一件事。

官方 `MergeArenaTmeHost.settleGame` 只发送 `OrderID` 与实际 `LevelResults`，不额外发送 MedalID 或条件上报；ObjectID 来自真实入口的 `id`，本例为 `974419`。`merge_arena_host.settleGame` 之后的 `track(game-settle)` 是统计埋点，不是勋章任务领取接口。勋章官方控制器 `handlePostTask` 则明确在 `NeedReportCondition` 为零时跳过 `reportTask`。因此没有为凑任务数追加猜测的 `CgiReportCondition`，也没有重开消耗为零的免费体力。

## 2026-11-29 农场剩余免费来源只读核查

当日实际种收已令外层乐迷花任务从 `0/3` 变为 `2/3`；一颗来自原有库存，一颗来自每日免费商品。后续通过保存的有效登录态、仅 HTTP 读取 `SeedList` 与 `ShopList` 再次确认：

- 普通乐迷花 `pId=212` 的库存为空。
- `shopT=18` 中免费商品 `gId=99992` 为 `buyType=0, lNum=0, alBuyNum=1`，当日 1 次免费额度已领取。
- 另外两项乐迷花商品分别为 `buyType=3` 和 `buyType=2`。官方 `music_goods_buy` 分别进入 `onAdBuy`（真实广告）和 `ticketBuy`（丰收券购买）；不能把有剩余数量误认成额外免费种子。
- 官方 `GetQuestList` 的 `cateGoryType=1` 与 `3`、`activityType=0` 只读返回中均未发现 `itemType=100, itemId=212` 的直接乐迷花种子奖励。此结论只覆盖本次返回的任务和直接奖励，不声称穷尽所有未来活动。

还核对了农场签到：`SignInPage {}` 返回当日为 29 日、今日行未签到，基础预览奖励为 1 个 `itemType=104, itemId=1011`。官方配置 `Cnf.propBoxCnfList` 将它定义为「优良道具箱」，说明为「随机获得1个优良品质的道具。」它不是乐迷花种子；`1007/1008` 才分别是优良/稀有种子袋。未为补第三朵而领取或盲目打开此箱。

农场基础签到本身存在已核对的免费 HTTP 路径：`POST /game_smanor.Api/SignIn`，请求体 `{}`。官方 `sign_in_mgr.OpenSignInPop` 在未签到时先 `GetSignInReward → HttpSignIn({})`；`adMultiplier=2` 时也先领基础奖励，随后才弹出广告翻倍选项。因此基础签到不需要广告凭证，但这不代表可增加乐迷花进度。本文的剩余来源研究阶段仅调用读取接口，未执行签到、补签、开箱、购买、兑换、广告或条件上报。

现有证据未找到当天第三颗可确定获得的免费普通乐迷花。保留真实 `2/3`，后续应按新一天实际免费库存/活动重新读取，而不是重放领取或伪造任务完成。

## 2026-11-29 旧版“自动分享/广告”历史复核

只读检查 Git 中 QQ 模块的九个历史版本，未发现可复用的真实 HTTP 听歌时长报告或分享投递实现。关键旧版为 `02f43bc`（同类逻辑也见 `80cec8d`、`158819d`），文件路径是迁移前的 `modules/qq_tasks/core.py`：

- 第 56–59 行把 `watch_ads`、`share_song`、`share_medal`、`page_browsed`、`calendar_reminder` 列入自动类型。`listen_song` 不在其中；第 518 行附近还明确将完整听歌列作需要真实行为的未实现任务。
- 第 287 行的 `report_task` 只调用 `music.medalHall.MedalTaskSrv/CgiReportCondition`，参数为当前任务的 `TaskType`、`MedalID`、`ExtInfoStr`；没有真实广告回调、分享动作或听歌记录。
- 第 549–557 行对上述报告类型直接调用 `report_task`，拒绝后等待 2.5 秒再报一次，随后仅按请求返回码记录失败。这个旧重试行为不应恢复。
- 旧版并非直接把 `code=0` 记作完成：第 558–560 行确实重新读取 `client.task_list(medal_id)`；`_task_done` 在第 470–473 行依据服务器 `Status=2` 或 `AchievedTimes>=TotalTimes` 判定，最终 `auto=max(0, done-before)`。但该值是整个勋章的完成数量差，不按本次实际动作逐项归因，不能据此证明分享或广告当时具体完成了什么。

因此，历史代码证明这些项目曾被列为自动并尝试条件上报，不证明项目曾接通过完整听歌、实际分享或 SDK 凭证链。可复用的是现有 HTTP RPC 传输与服务端任务回读，不能把旧条件上报分支恢复成真实动作适配。当前官方听歌/分享证据及剩余前提见 `http_listening_ads_notes.md` 第 3、5、7、10 节；本次历史复核没有发送统计完成、分享成功、条件上报或其他账号写请求。

