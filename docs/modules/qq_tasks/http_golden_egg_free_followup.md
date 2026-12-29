# QQ 音乐金蛋：首日普通签到 HTTP 核对

本文保留 2026-11-29 的只读核对与当时实现。2026-12-29 已修正共享金币类型识别、配置默认编号和原始签到响应解析，实测普通签到一次并独立确认金币 400 → 428，随后接入全部免费模式。最新范围及尚未实号验证的分支见[金蛋签到更新](http_golden_egg_signin_20261229.md)。下文的未写入、未接入及首日限制均指 11 月记录。

核对日期：2026-11-29，时区 Asia/Shanghai。全程使用公共源码和 HTTP；没有操作浏览器、电脑界面、本机 QQ 音乐或原生接口。没有提交任何实号 `SignIn`，没有开局、砸蛋、消耗免费游玩次数、广告、支付或兑换。本轮 helper 未接入生产任务分发。

## 固定来源与独立游戏会话

- 官方入口：`https://game.y.qq.com/tmegames/goldeggs_qm/index.html`。
- 当前公开主脚本：`https://game.y.qq.com/tmegames/goldeggs_qm/js/app.612228f7.js`，392502 字节，SHA-256 `7f6aeaeddeba3e7899bd1e4c200a89839d3e53c9a41b684a99e8507572aaa848`。
- QQ 音乐金蛋 appId 为 **30000038**；不能复用农场的 appId、会话或 Referer。
- 独立会话：`POST https://apigame.y.qq.com/minigame/open/v1/quickSession`，正文 `{"appid":"30000038","platid":4}`。复用已有网站登录态，返回的凭证只留在本次进程内存，不保存或输出。
- 固定 Origin 为 `https://game.y.qq.com`，固定 Referer 为上述金蛋入口；认证请求禁止重定向，不自动重新登录或重放请求。无需用户重复登录。
- 签名为 SDK 的真实会话 HMAC-SHA256：POST、Accept、Content-Type、紧凑 JSON 正文、排序的小写 `x-gopen-*` 认证头（排除 sign）、实际 path+query，以换行连接后签名。

## HTTP 原始结构与 SDK 包装必须分开

公共前端的 `reqGamePost` / `tmeAsyncRequestWithSign` 在 JavaScript 层返回 `{code:0,data:<原始对象>}`。实际直接 HTTP 的 `SignInInfo`、`Status`、`Cfg` 均返回顶层业务字段，不能再强行取一层 `data`。

本次真实 `SignInInfo` 顶层字段为 `signCnt/adMulti/signIns/lastTime/ts`，没有 `code/data` 包装。读到 `data=None` 不能据此认定登录失效或让用户重新登录。HTTP 错误和业务 `code/error_code/errCode` 仍需单独处理，错误原文不进入日志。

已核实的相关请求：

| 方法 | 固定正文 | 原始 HTTP 业务结构 |
| --- | --- | --- |
| `/game_zjd.Api/SignInInfo` | `{}` | 顶层 `signCnt/lastTime/ts/signIns` |
| `/game_zjd.Api/Status` | `{"st":0}` | 顶层 `coinCnt/dayFreePlayCnt/status` 等 |
| `/game_zjd.Api/Cfg` | `{"verReward":0,"ver":0,"verSkin":0}` | 顶层 `ctg/gmVersion/skinVersion/gm` |
| `/game_zjd.Api/SignIn` | 普通分支见下文 | 前端预期原始奖励数组；实号未调用 |

`Cfg` 的三个 0 来自官方无本地缓存分支，而非枚举猜测参数。`Status {st:0}` 是实际前端调用，也已经只读成功。

前端还定义了 `reqBalance()` 包装，但当前主脚本中没有找到调用点；探测 `/game_zjd.Api/Balance {}` 得到 **HTTP 501**。定位后停止该方向，helper 不允许该接口，不自动重试，不以变更服务、参数或写接口代替查询。独立余额证据采用实际调用链的 `Status.coinCnt`。

## 普通签到协议与 UTC 日桶

官方普通奖励按钮只检查当前可签到天数，随后调用 `signIn(1)`；它不依赖广告成功凭证。面板预加载广告是 UI 副作用，不能把它当作普通奖励的前置条件，也不应因此伪造广告证明。加倍按钮使用另一分支 `signIn(2, ad)`，本 helper 不支持。

普通请求格式：

```json
{"type":1,"rewards":"2429,28","ad":null}
```

`rewards` 应由服务端当天预览的每组 `rewardId,num` 顺序拼接，不能硬编码奖励数量。上面仅是本次首日预览对应的协议示例，**未提交**。

官方资格判断为：`signCnt < 7`，且 `lastTime` 与当前服务端 `ts` 不在同一日时，当前天数为 `signCnt+1`。其 `isSameDay` 实现使用 `Math.floor(timestamp / 86400)`；这实际上是 **UTC 日桶**，不是北京时间自然日。实现必须与该来源保持一致，同时校验服务端时间新鲜且未跨日。

本次 helper 只支持 `signCnt=0/lastTime=0` 的首日普通签到；后续天数返回不支持，不循环领取七天。当前 UTC 日已经签到时只读返回已签。

## 本次真实只读结果

以下只保留安全数值和公开奖励编号，没有保存完整认证响应：

- `SignInInfo.ts = 1795944382`，即 **2026-11-29 17:26:22 +08:00**。
- `signCnt=0`，`lastTime="0"`；首日普通签到尚未领取。
- 首日预览为 **rewardId 2429 × 28**；其余日预览数量依次为 28、38、58、68、78、88，但未纳入自动执行。
- `Status {st:0}` 读到 **coinCnt="0"、dayFreePlayCnt=1、status=0、abDisplay=2**；仍未开局，免费次数未消耗。
- `Cfg` 成功返回 `gm["2429"]`，其中 **giftPlatType="128"、giftNum="1"**。

HTTP 200 仅证明请求得到了有效响应。以上状态查询成功不等于已经签到，首日预览 28 也不等于有 28 金币到账。

## 奖励类型冲突：当前必须在写入前停止

当前公开主脚本的 QQ 音乐金币类型定义是 `Coin_Qm=[2429,2446,2447,2448]`。`getCoinByRewardId(rewardId,num)` 读取 `Cfg.gm[rewardId]`，对其 **giftPlatType** 调用 `isCoin`，只有类型命中时才以 `giftNum × num` 增加前端 `Status.coinCnt`。

本次实际配置的 `giftPlatType=128` 不在该类型表内。不能因为预览 `rewardId=2429` 正好也出现在类型表，就把 rewardId 替换成 giftPlatType；两者是不同字段。源码的 `setGiftData` 直接保存 `gm`，其间没有发现把 128 转为 2429 的转换。

因此目前尚不能证明这份奖励应如何对应独立余额。helper 返回：

```json
{"state":"unsupported","changed":false,"verified":false,"rewards":[],"reason":"reward_config_unverified"}
```

这保留真实未领取资格，不调用 `SignIn`。不能仅凭普通按钮免费或 HTTP 成功就放宽未知奖励类型。

## 独立实现、核验条件与离线测试

- 新模块：`src/modules/qq_tasks/golden_egg.py`，提供 `GoldenEggHTTP`、`perform_free_sign_in(client)`、`claim_free_sign_in(http, clock=time.time)`。未修改农场传输，也未接入生产任务分发。
- 固定 appId、官方域名和金蛋 Referer；只允许上述已核实的四类方法和准确参数。排除 Balance、注册、开局、FreePlay、广告、砸蛋、游戏领奖、支付和兑换方法。
- 奖励配置全部属于已核实金币类型时，才可进入首日普通签到候选。当前真实 type128 不满足，写入前返回不支持。
- 提交最多一次；同一 HTTP 实例拒绝第二次提交。外层如果未来接入，还需持久保存 `unconfirmed` 状态，阻止跨会话重放。
- 认定成功必须同时满足：响应奖励数组与真实预览相符；独立 `SignInInfo` 的次数从 0 到 1、`lastTime` 更新且仍为同一 UTC 日；独立 `Status.coinCnt` 精确增加配置数量；`dayFreePlayCnt=1/status=0` 保持不变。
- 写响应异常、内容不符、未到账或回读失败，均返回 `changed=True/verified=False/unconfirmed`。即使第一项回读失败，也继续尝试第二项只读核验；从不重新提交。
- **34 项离线 unittest 全部通过**。覆盖固定会话、Referer、签名、路径和参数白名单、UTC 边界、过期状态、首日限制、奖励单位换算、真实 type128 阻断、两项独立回读、未知写结果、无重试以及错误脱敏。
- 成功分支使用明确标记的合成金币配置测试，不代表实号 type128 已验证。实号 `SignIn` 请求数仍为 **0**。

验证命令：`.venv/Scripts/python.exe -X utf8 -m unittest discover -s tests -p test_qq_golden_egg.py -v`。

