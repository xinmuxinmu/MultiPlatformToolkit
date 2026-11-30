# 歌词卡盲盒免费资格 HTTP 复核

研究日期：2026-11-29，Asia/Shanghai。对象为当前所选普通歌词卡池的 Type7「看视频，开歌词卡盲盒」，与乐迷勋章的 `medal_blind_box` 分开核对。本轮只通过 HTTPS 读取正式公开页面、脚本及当前账号已有登录态下的任务和资格；没有使用浏览器、桌面控制、本机 QQ API、应用桥或广告 SDK。

没有请求广告、曝光、点击、观看统计、任务报告、订单、抽奖或领奖接口，也没有消费现有 276 次普通抽卡机会。Cookie、UIN、TaskID、UniqueID、ExtInfoStr、LotteryID、广告 token、完整账号响应及认证请求 URL 均未保存或输出。下文参数中的标识符均为字段形状或内存变量名，不是账号真实值。

## 当前结论

本轮未找到已完成未领取的免费奖励或可直接领取的歌词卡盲盒。外层任务为 0/1；按该任务真实标识读取初始化后，内部广告子进度为 0/4；资格查询返回 `LeftTicketNum=0`、`HasDrawedToday=false`。普通卡池余额仍为 `RemainDraws=276`。三个读取接口均为业务 code=0，只表示读取成功，不表示任务完成。

正式页面要求每天完成四段、每段至少 15 秒的广告流程。当前公开源码中的广告凭证来自实际广告 SDK 回传，没有在本轮检查的页面中发现可独立替代它的已验证纯 HTTP 凭证来源。因此不把“打开页面”“初始化成功”“最大可得 10 次”或空任务报告解释成免费完成条件。

## 正式页面与来源

当前 `GetTaskList` 中唯一的数值 `TaskType=7` 标题为「看视频，开歌词卡盲盒」，`AchievedTimes=0`、`TotalTimes=1`。其 `Btn.Scheme` 为无查询参数的公开地址：

    https://y.qq.com/m/client/lyrics_card_blind_box/index.html

普通抽卡正式前端打开此入口时，会另行附上实际 `pool_id`、该任务的 `task_id` 和 `adtag`。不能因为服务端 Scheme 本身没有这些参数，就臆造任务标识或把它判为无效入口。

本轮取得的公开页面及其正式脚本：

| 来源 | 大小 | SHA256 |
| --- | --- | --- |
| `lyrics_card_blind_box/index.html` | 4327 bytes，HTTP 200 | `7eff0d567880039d21528aa9326c9f43b624a457bbc7ea21212ded0c0c118024` |
| `lyrics_card_blind_box/index.04bdae6df.js` | 171298 bytes | `2f36bda2d6753393f987b4d0bc506bfae09fbbfbf7220d723024c4ffc03a22e3` |

脚本的完整公开地址：

    https://y.qq.com/m/client/lyrics_card_blind_box/index.04bdae6df.js

公开缓存位于临时目录 `qq_card_box_public_20261129`，仅含公开页面和脚本。后文位置为该脚本解码后的近似字符偏移，不是行号。

## 源码确认的读取顺序

页面约字符 161339、161371 分别读取 URL 的 `task_id`、`pool_id`；约 162000 的初始化函数调用下列方法：

```javascript
// music.medalCard.MedalCardTaskSrv
GetTaskInfoBatch({
    TaskIDs: [Number(actualTaskId)],
    From: 1,
    GroupKeyType: 1,
    GroupKey: actualPoolId
})
```

它读取首个真实任务的 `AchievedTimes`、`TotalTimes`、`ExtInfoStr`、`Lottery.LotteryID`、`Lottery.MaxDrawNum`、`Lottery.LotteryAwardList` 及 `Desc`。本轮使用外层 Type7 返回的真实 TaskID，仅在内存中完成这次初始化，没有扫描或猜测其他任务。

约字符 163700 的资格读取使用初始化实际返回的 LotteryID：

```javascript
// music.medalCard.MedalCardTaskSrv
GetLotteryInfo({
    PoolID: actualPoolId,
    LotteryID: actualServerLotteryId
})
```

前端把 `HasDrawedToday=true` 显示为今日已领取；否则只有 `LeftTicketNum>0` 才显示可抽取状态。页面通常在广告子任务完成后刷新这个状态；本轮直接执行同一个只读 getter，是为了排除历史遗留的可用盲盒券，没有请求抽奖。

## 账号只读结果与计数口径

| 读取 | 结果 | 解释 |
| --- | --- | --- |
| `GetTaskList` 外层 Type7 | 0/1 | 普通抽卡页面的一项盲盒总任务 |
| `GetTaskInfoBatch` | `TaskList` 长度 1，与外层相同 TaskID；内部 `TaskType=0`；0/4 | 同一任务在盲盒页面的广告子进度，不是新发现的免费 Type0 任务 |
| `GetLotteryInfo` | `LeftTicketNum=0` | 当前没有可用盲盒券 |
| `GetLotteryInfo` | `HasDrawedToday=false` | 今日未抽取；与零券合并判断，不能单独当作可领奖 |
| `GetCardHomepage` | `RemainDraws=276` | 普通卡池现有抽卡余额；本轮未消费 |

初始化响应存在 LotteryID，`Lottery.MaxDrawNum=10`，奖励配置为 10、9、8、7、6、5、4 次，对应概率分别为 0.01、0.02、0.03、0.04、0.10、0.20、0.60；0 次配置概率为 0。这里的 10 是奖励数量上限，不是发放了 10 张免费券，也不是当前可抽取次数。资格必须以 `LeftTicketNum` 和实际任务进度判断。

没有调用 `GetBlindBoxLotteryRecord`。它属于历史记录读取，而当前进度和券数已足以排除本次已完成未领取候选，继续读取账号历史没有必要。

## 广告条件及凭证链

约字符 164800 的正式规则说明：每天需在歌词卡盲盒页面完成四段广告，每段达到 15 秒；随后盲盒可能发放所属卡池的抽卡机会，按自然日重置。外层 0/1 与内层 0/4 因此不能混成同一种次数。

约字符 129000–132000 的组件计算剩余广告数为 `max(totalCount - finishCount, 0)`，配置 `adTime=15`。实际广告结果中的 `base.verify_str` 被作为凭证，正常广告完成回调后才进入下列报告形状：

```javascript
// music.medalCard.MedalCardTaskSrv；写操作，本轮未调用
CgiTaskReport({
    GroupKeyType: 1,
    GroupKey: actualPoolId,
    ExtInfoStr: originalTaskProof,
    CustomExt: { ADToken: actualAdToken }
})
```

另有额外广告奖励分支，但同样使用实际广告 token，不能把其不同的 ExtInfoStr 形式解释为无广告的报告入口。本轮没有执行任何报告。

约字符 104500–109200 的 `loadTMEADS` 流程通过 `loadAd` 获取广告 SDK 结果，打开及报告分别经过 `doClick`、`reportAd`。约字符 86800–88400 的 SDK 协议依赖 `window.UniSDKJSB`，否则以 `unisdkscheme://__BRIDGE_LOADED__` 引导桥并调用 `bridge.callHandler`。这说明该版本公开页面的凭证来源仍依赖实际客户端广告流程；仅靠页面源码中的方法名，不能推导出一个可用的纯 HTTP 广告 token 接口。

较新分支还订阅 `IMAGE_AD_JUMP_EVENT`，校验相同广告位、完成状态与至少 15 秒的观看时长。源码中的兼容分支也不能作为实际观看已经发生的证据；本轮没有伪造版本、事件、时长或凭证。

## 领取路径及后续边界

约字符 80900–82650 的盲盒头部会在资格不足时提示先完成广告观看任务。真正抽取奖励先调用 `GenerateBillNo({PoolID})`，再调用 `DrawLottery({LotteryID, PoolID, BillNo})`，并读取奖励结果。这两个方法分别涉及创建订单号和抽奖/领奖，不是初始化或状态 getter，本轮均未调用。

当前没有可并入免费任务自动完成白名单的新候选。后续只有在 HTTP 研究确认真实广告流程的合法凭证及服务端计入规则后，才能评估该广告任务的自动执行；不能根据今日未抽取或最大可得 10 次直接发起订单和抽奖。若之后只读状态真实出现 `LeftTicketNum>0`，也应先区分已有盲盒券与普通卡池的 276 次抽卡余额，再决定对应奖励操作。

本轮只新增本研究记录，没有修改任务实现、自动任务白名单或现有登录态。
