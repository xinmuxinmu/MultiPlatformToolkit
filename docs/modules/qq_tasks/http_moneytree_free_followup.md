# QQ 音乐摇钱树：免费 HTTP 入口核对与签到验证

## 2026-12-22：支持金币奖励并以金蛋 Status.coinCnt 独立核验

周二普通签到预览为 `rewardId=2488` × 100（`rewardCnt=100`），官方 Config 中 `2488` 的礼物为 `giftId=PR-Cloud-20251105-75633524878`、`giftName=金币`、`giftPlatType=128`、`giftNum=1`（即 1×100=100 金币）。现仅在水滴（`giftId=800` 且名称缺失/水滴）或金币（`PR-Cloud-*` + 名称金币 + `giftPlatType=128`）全部礼物一致时放行，混合或字段不符继续在写入前返回 `unsupported_reward`。金币余额独立回读金蛋只读接口 `Status {st:0}` 的 `coinCnt`（不要求金蛋处于未开局状态）。

实号执行一次 `CheckIn`：响应 `rewardList` 与预览一致；独立回读 `waitState 1→2`、周二 `checkInState 0→1`；`coinCnt 0→100` 精确增加 100。结果为 `claimed/changed=True/verified=True`，未重复提交。

## 2026-12-03：已接入主任务和调度

moneytree_enable 新增为独立设置项，默认开启，可在 QQ 音乐设置中关闭。每日「执行任务」和定时任务共用同一执行器；登录 Cookie 只在进程内用于摇钱树独立会话。只有配置可读、当天状态满足普通免广告签到资格、预览奖励映射确认全部为水滴或金币时才会提交。写后须同时核对官方响应、同日签到状态和对应余额（水滴资产或金蛋金币计数）精确增量；未知结果保留待核对并停止，不重试。此动作独立于勋章任务，不增加勋章完成数。应用界面显示最近执行状态。

本次改动只完成生产分发接线和离线验证，没有重新执行真实账号签到。先前的 100 水滴实测证据仍见下文 2026-11-30 记录。

## 2026-11-30 更新：配置修复、100 水滴到账

旧适配器把 template/theme 的初始配置版本写成数字 0，并解析 .v。官方 app.930e71a6.js 的 getConfigTemplateVersion()（字符偏移 69076）、getConfigThemeVersion()（69410）在无缓存时返回空字符串，读取成功响应的 .version；setConfigCookie()（79634）和 loginConfig()（805521 附近）使用相同 getter。此前五版本全 0 的请求不符合正式前端，以下 2026-11-29 的 HTTP500 是旧参数下的历史记录。

现已修正为前三项数字0、v_template/v_theme为空字符串，Config 正文与签名头一致；前三节读取 .v，后两节读取字符串 .version。版本全部验证后再更新缓存。纠正后的单次只读 Config 已正常返回五节配置及36项奖励。

真实配置中旧预览2713同时含水滴与非水滴礼物，混合奖励守卫仍阻止它。今天服务器周一的实际奖励为2489×100，配置全部为giftId800×1，waitState1、Assets水滴0。按现有 helper 单次普通签到后，响应rewardList一致；独立读取周一checkInState0→1、waitState1→2、Assets水滴0→100，结果为 claimed/changedTrue/verifiedTrue。没有继续广告、小时奖励、浇水或摇树。

独立入口 perform_free_sign_in 现先只读一次正确 Config，再调用 claim_free_sign_in；配置异常直接停止。claim helper 本身仍要求已确认奖励配置，不会猜测单位。未知、混合、广告、过期状态、写后不确定和不重试守卫保持。此入口尚未加入主任务分发。

新增配置类型、字符串版本回传、错误请求预阻断、畸形版本不部分污染缓存及入口成功/配置失败共6项离线回归，当前本模块27项测试全部通过。完整实号结果见 [本轮记录](http_free_verified_20261130.md)。以下章节保留初期研究历史，类型与入口行为以本节及当前代码为准。

## 初期只读研究

核对日期：2026-11-29。仅读取官方公共 HTML/JS/SDK；账户状态核对结果另列于末尾。未操作浏览器、本机 QQ 音乐或原生接口。

## 固定官方来源

- 入口：`https://game.y.qq.com/tmegames/moneytree_qm/index.html`，HTTP 200，14803 字符，SHA-256 `a43c948595bddedf47abad07903a38766b7b5075357990c254c4a097852631e1`。
- 主脚本：`https://game.y.qq.com/tmegames/moneytree_qm/js/app.930e71a6.js`，HTTP 200，1046102 字符，SHA-256 `107ce5fea0ca73495339b2caea1523eead66ce3980dcd24134cc5793785d7ff2`。
- 官方 SDK：`https://game.y.qq.com/tmegames/common/tmegame-ext-money-qm-v7.0.30-1fb8c1b5-release.js`，HTTP 200，419859 字符，SHA-256 `9ce9a5f934c4eb860bb0edca64a52db783f7c0562c1beed53e39be1019db50ac`。
- 这是 Vue/PIXI 应用，不是农场的 Cocos 包；配置由 `game_tree.Api/Config` 返回，前端本地缓存不是公共静态 Cnf。未调用调试/GM 接口。

## appId、会话与签名差异

- QQ 音乐摇钱树 appId 为 **30000037**；农场 appId **30000048** 的会话和签名不能直接复用。
- 官方生产 API 基址为 `https://apigame.y.qq.com/`，默认包/服务为 `game_tree.Api`。
- 官方 SDK 通过 `POST /minigame/open/v1/quickSession`，正文 `{"appid":"30000037","platid":4}`，从现有网站 Cookie 获得该 appId 自己的会话。凭证只留内存，不写文件或输出。
- 官方 `Cp` 签名与现有农场 `_signature` 的基本规范一致：POST、Accept、Content-Type、JSON 正文、排序的小写 `x-gopen-*` 头（排除 sign）、URL path+query，使用换行拼接；Base64 解码真实 session_key 后计算 HMAC-SHA256。
- 摇钱树额外设置 `x-gopen-game-opt-ver`，内容为紧凑 JSON：`v_base/v_gift/v_tree/v_template/v_theme`。该头属于 `x-gopen-*`，必须计入签名。初次无缓存时五个版本都是 0，不能拿农场版本替代。
- 官方把方法传入的 `null` 正文转换为 `{}` 再签名和发送；状态方法表里的 null 表示客户端调用参数，不代表线上发送 JSON null。
- SDK `requestWithSign` 会给原始响应再包一层 `{code:0,data:<原始响应>}`；直接 HTTP 读取应解析服务器原始对象，不能误多取一层 data。
- 不照搬 SDK 的自动重登录/重试逻辑；一次请求不确定或失败就停止对应动作。不得伪造广告 token、设备证明、完成记录或绕过验证。

## 已由源码确认的只读接口

全部为 POST，路径前缀 `/game_tree.Api/`。下列方法没有领取、浇水、摇动或消费动作：

| 方法 | 官方调用正文 | 用途 |
| --- | --- | --- |
| `StateDetail` | `{"logic_version":2}` | 服务器时间、树、每日阶段、储水池与资格状态 |
| `Assets` | null → `{}` | `assets[].assetId/assetNum`；QQ 音乐水滴 ID 为 800 |
| `CheckInDetail` | null → `{}` | 新签到的 `waitState/lockExpireTime/optHour/checkInList` |
| `SignInState` | `{}` | 旧签到 `signInS[]`，应先判断当前采用哪套签到 |
| `Config` | `{"v_base":0,"v_gift":0,"v_tree":0,"v_template":0,"v_theme":0}` | 首次无缓存配置；后续使用自己已有的真实版本 |
| `InviteStatus` | `{}` | 已有真实邀请的 `riskState/invitedJoinCnt/inviteGets` |

不要把 `UserInfo` 当成绝对无副作用的资格查询：它可以携带邀请归因参数，且可能初始化游戏账户。本次账户探测不调用它。

## 新签到：最明确的无广告免费分支

- `base.checkIn.checkInDate` 是新签到启用日期，缺省为 `20260101`；QQ 音乐且服务器当前时间超过该日期才采用新签到，不能仅看本地日期强行切换。
- `waitState`：0=未知/异常；1=首次普通；2=首次广告；3=小时普通；4=小时广告；5=锁定。
- 当前端读到 **1 或 3** 时，直接调用 `CheckIn`，正文 `{weekDay:<服务器当天周几>,type:1,ad:null}`，无需广告播放。服务器周几按中国时区由服务器 `t` 计算，周一为 1、周日为 7。
- type：1=普通、2=加倍、3=关闭、10=补签。这里只认可 type1 的正常分支；2/4 状态不允许冒充 1/3，补签和广告加倍均排除。
- 成功后应再读 `CheckInDetail` 和 `Assets` 独立确认；提交未知不得重放。不能把广告预加载失败或前端提示当作免费签到资格。
- 本研究不调用 `CheckIn`，也不把待领取资格写成已完成。

## 储水池：只领取已经成熟的现有积累

- 当前新池资格来自 `StateDetail.play.waterPool`：`state/currentNum/expireTimeAdd/expireTimeGet`。
- 前端仅在 state=3 且 currentNum>0 的可领取阶段进入免费请求；应同时确保服务器当前时间在真实领取有效期内。state1 为空池、state2 未到领取阶段；不得调整时间或造数量。
- 已证明的请求为 `WaterPoolGet {getType:1,logicVersion:2}`；不需要广告、Ticket 或付费字段。成功原始响应可含 `waterCnt`，再用 `StateDetail`、`Assets` 验证状态和余额。
- 旧池分支为 `getType:0`，需真实旧状态和 `day.waterPool.lastState/lastNum`；不得因新状态缺失就误判为旧池。
- 蓄水来自浇水积累，领取本身免费并不代表现在应消耗水滴去制造资格。本次不执行浇水、领取或补资源。

## 已达标阶段与真实邀请奖励

- 阶段资格：当前配置 `base.stages[]` 中存在 `stageId > StateDetail.day.stage.stageId` 且 `waterCnt <= StateDetail.day.stage.waterCnt`。这些字段只用于确认已达标的未领取阶段，不能通过追加浇水凑数。
- 已证明领取协议：`StageGet {}`（官方调用 null，线上归一化为空对象）；响应包含 `stage` 与 `getStageIds[]`。当天重置、已领取和过期必须区分。
- 邀请资格：读取 `InviteStatus {}` 和配置 `base.invites.inviteRewards[]`；`riskState` 不能为 2/3，真实 `invitedJoinCnt >= 配置dayCnt` 且 >0，`inviteGets[dayCnt]` 未领取。
- 对应 `InviteAward {invitedJoinCnt:<真实已达标配置dayCnt>}`；不得伪造邀请、调用 InviteShare 冒充真实分享，或发送他人身份参数。
- `Shake` 消耗已存摇晃次数且奖励可能走广告分支，不纳入本次严格免费候选；WateringSelf、WateringOther、ThemeExchange、广告领奖、购买均不调用。

## 关键源码定位（主脚本 0-based 字符偏移）

- QM appId 30000037：31102；默认请求封装：315600；协议包/服务：318300。
- 配置版本头：79634；SDK 请求适配器：97024；配置加载：805521。
- 状态/资产/签到只读与请求封装：425443–431598。
- 阶段判断：480700；阶段领取：431043。
- 新签到枚举与免广告调用：680100–685100。
- 服务端状态映射：475644；储水池领取资格与参数：777200–778900。
- 真实邀请已达标领奖门槛：614400–615600。
- SDK HMAC `Cp`：266281；SDK quickSession：288054；SDK 原始响应封装：290700。

## 本次账户只读核对

首轮仅建立该 appId 独立内存 quickSession，并读取 `StateDetail`、`CheckInDetail`、`Assets` 各一次，全部成功，无重试：

- 服务器时间：**2026-11-29 17:13:11 +08:00**，周日=7。
- 树等级 1，treeState 0，levelWater 0，upgradeWaterSum 20；logicVersion 0。
- 每日阶段 stageId 0、waterCnt 0，现有摇晃次数 0。
- 新储水池 state 1、currentNum 0，没有已成熟可领水滴。旧池字段缺失，不能降级猜测旧池资格。
- Assets 仅列出水滴 assetId **800**，assetNum **0**。
- 新签到 waitState **1**、lockExpireTime 未锁定；周日 checkInState **0**，预览 rewardId **2713 × 1**，doublingCount 2。小时预览 rewardId 2489 × 50。

第二轮为了核实公开奖励单位，经授权重新建立内存会话，仅请求一次准确的 `Config`（五版本 0，并把该版本头纳入签名）；它返回 **HTTP 500**。没有重试，也没有以其他包、参数或写接口替代查询。

当前仍未确认 2713 的礼物单位。主脚本不包含字面值 2713，`getRewardsById` 在 73487 从 `Config.reward.rewardMap[rewardId]` 取 `rewards[]`；每份实际数量由 `giftNum × rewardCnt` 得出。签到成功提示只在 `checkInSuccessTips`（687000 附近）按配置展开 `rewardList` 并调用 `refreshWater`；后者（542284）仅为已配置水滴修改前端内存，不是独立到账证明。

主脚本未发现 `Inventory/Backpack/getBalance/balance/warehouse` 读取接口，已列出的 `game_tree` 请求也没有通用背包 getter。不能把 Assets 只有 800 当作 2713 必定是水滴或已到账，更不能猜外部金币、券或礼物余额接口。

因此本轮保留签到资格，**未调用 CheckIn 或任何游戏写接口**；未知奖励在写入前停止。账户凭证只存在于各次请求进程内存，未写入文件或输出。

## 独立 helper 与离线验证

- 新模块：`src/modules/qq_tasks/moneytree_actions.py`；新测试：`tests/test_qq_moneytree_actions.py`。后续已将普通免费签到接入 QQ 任务执行器、网页/桌面设置与每日调度；不修改 FarmClient。
- 暴露 `perform_free_sign_in(client)`、`claim_free_sign_in(http, clock=time.time)`，结果统一带 `state/changed/verified/rewards/readback`。
- 固定 appId、域名、服务、五版本头，禁止重定向；无自动重登录和重试。低层 CheckIn 也只允许 type1/adnull、真实服务器当天 weekday、waitState1/3、30 秒内状态快照；同实例提交过即禁止第二次提交。跨午夜不能继续使用旧 weekday。
- 任务每轮仅请求一次官方 Config；请求失败立即停止，不重试。配置缺少对应 `reward.rewardMap` 时返回 `unsupported_reward`、changed=False，不触发签到。报告中的 2713 属于该次配置映射无法确认的历史快照，不代表后续每次任务的结果。
- 离线仅支持配置明确全部为 giftId800 水滴或全部为 PR-Cloud-* 金币（名称金币、giftPlatType 128）的普通奖励：数量按配置 giftNum 乘当前预览 rewardCnt；写后必须同时满足响应 rewardList 一致、独立 CheckInDetail 状态推进、同一服务器日期、对应独立余额（Assets 水滴或金蛋 Status.coinCnt）精确增加。仅响应成功或前端状态变化都不够。
- 写请求发生异常、响应丢失、状态不符、余额不符或回读失败，统一 changed=True/verified=False/unconfirmed；保留诊断但不重放。
- 普通首次与小时分支、广告/补签/未知奖励拦截、协议头、HMAC、HTTP500不重试、跨午夜与独立到账验证共 **21 项离线 unittest 全部通过**。没有发出实号 CheckIn。

验证命令：`.venv/Scripts/python.exe -B -X utf8 -m unittest discover -s tests -p test_qq_moneytree_actions.py -v`。
