# 金币玩法四入口 HTTP 资格复核

研究日期：2026-11-29，Asia/Shanghai。范围为金币玩法楼层中的免费领礼物、免费领数专、天天抽奖和听歌挑战赛。先以不带认证的 HTTPS 请求获取正式页面及脚本，再按主流程授权使用现有 QQ 音乐登录态，只读查询天天抽奖、其连续奖励、礼物和数专进度。没有浏览器、桌面控制、本机 QQ API、应用桥执行、广告、任务报告、签到、抽奖、兑换、领奖、付款或金币消费。

公开文件只缓存 HTML 和 JS。完整账号响应、Cookie、UIN、账号证明、认证 URL 及账号专属标识只在内存中使用，不保存或输出。下文活动常量均来自不带认证的正式脚本；没有猜测活动、任务或商品 ID。

## 当前结论

本轮没有发现可新增执行的零广告、零付款、零现有金币消费的免费候选。天天抽奖可用次数为 0，连续抽奖奖励七阶段均未达成；数专活动的可兑换资源为 0，13 件商品的真实兑换门槛均大于 0；礼物读取返回业务内错误，不能把空任务解释为完成。听歌挑战赛的普通报名按钮明确消耗 100 金币，因此不报名。

| 入口 | 当前结果 | 免费候选判断 |
| --- | --- | --- |
| 免费领礼物 | 正式默认读取外层 code=0，但 data.retCode=100002，任务为空 | 未确认资格；不能视为成功或待领取 |
| 免费领数专 | code=0、retCode=0；广告主任务 0/8，兑换资源 0 | 无当前可兑换候选 |
| 天天抽奖 | code=0；lotteryRemain=0；连续奖励七阶段均 State=0 | 无可抽取余次或已达成未领取项 |
| 听歌挑战赛 | 普通报名标注消耗 100 金币；匿名两个 getter 均 code=1000 | 报名不属于本轮免费范围；没有实号报名或播放 |

## 生产入口与公开来源

主流程以 `GetFloors` 当前 `release=1`、`withDuiba=true`、`kk=Zt0DV0` 返回的楼层 JSON 核对过：礼物生产入口没有任何查询参数；数专只有公开 `ADTAG=LJJGW`，均没有 `pageid`。因此下节使用源码的默认配置，属于真实入口的正常调用，并非猜活动 ID。

    https://i2.y.qq.com/n3/coin_center/pages/client_v1/ad_gift.html
    https://i2.y.qq.com/n3/coin_center/pages/client_v1/ad_gift_cycle.html?ADTAG=LJJGW
    https://i2.y.qq.com/n3/client/pages/coin_lottery/index.html
    https://y.qq.com/m/client/listening_challenge_v2/index.html

本轮四个无查询参数的公开 HTML 均返回 HTTP 200。数专 HTML 首次检查使用无 ADTAG 的同一路径；该参数不覆盖初始化读取的 pageid。页面引用的正式业务脚本如下，大小为下载字节数：

| 活动 | 脚本与大小 | SHA256 |
| --- | --- | --- |
| 礼物 | `ad_gift.9a94df649f9e69da8bd1.bundle.js`，615048 | `e067d57860e7b52a91c91f1c130a9227cff32416add86465d02e4eb2969671d7` |
| 数专 | `ad_gift_cycle.7ca46667890f2b155a1e.bundle.js`，929616 | `5c76a1b7c6e7766e7af2684960f8427de901dc73bd6b5ece26cb85e35d04374f` |
| 天天抽奖 | `index.262d4369691e106244cf.bundle.js`，544201 | `8f8d133b0494547627c0ce6cf30b763c0d245b8d54fb49ccacb781592cf5aa4c` |
| 听歌挑战赛 | `index.e559ecf43.js`，167632 | `e75513c1b50b20737982bd0a4a35657474a94b7890d90651b5d9c868ddb8ef54` |

脚本地址：

    https://y.qq.com/n3/coin_center/pages/client_v1/ad_gift.9a94df649f9e69da8bd1.bundle.js?max_age=6048000
    https://y.qq.com/n3/coin_center/pages/client_v1/ad_gift_cycle.7ca46667890f2b155a1e.bundle.js?max_age=6048000
    https://y.qq.com/n3/client/pages/coin_lottery/index.262d4369691e106244cf.bundle.js?max_age=6048000
    https://y.qq.com/m/client/listening_challenge_v2/index.e559ecf43.js?max_age=604800

公开缓存目录为临时目录下 `qq_coin_activities_public_20261129`，含 manifest、四个 HTML 和四个 JS。后文源码位置均为解码后近似字符偏移。

## 免费领礼物：默认配置及错误层级

礼物页入口取 `getPageData`，约字符 375400 的初始化优先取 query.pageid，否则用导出常量 `1rRnCP`。准确 getter：

```javascript
// music.activeCenter.MultiAdsActiveSvr
GetMultiAdsTaskModuleList({ configID: "1rRnCP" })
```

正式 caller 的 comm 从 Cookie 取 ct、cv，缺省分别 23、0；mesh_devops 默认 DevopsBase。实号先用现有 MusicClient，再补齐这几个正式 comm 字段校准；两次均为外层 code=0、内层 retCode=100002，任务列表为空、adWatchTimes=0，没有可验证的领奖资格。没有将其归类为 Cookie 失效，也没有继续扫描其他 configID。

同一个不带认证的公开 HTML 含 SSR 配置，模块标题是观看四个广告送礼物，任务为看广告得免费听歌时长，`TargetNum=8`、`Progress=0`，另有 `adWatchTimes=4`。该公共 SSR 说明入口的广告性质，不能当作当前账号进度，也不能因任务名称里有“免费”就认定无需广告。TaskMaxTimes 和广告观看次数使用不同口径。

## 免费领数专：活动积分与兑换门槛

数专页面用 `getPageDataCycle`，约字符 477500 的函数优先取 query.pageid，否则按正式默认值读取：

```javascript
// music.activeCenter.MultiAdsExchangeSvr
GetMultiAdsExchangeActInfo({ actID: "14w3m0", pageID: "activePage" })
```

comm 同礼物默认规则。匿名读取 code=1000；已有登录态读取 code=0、retCode=0。只输出安全摘要：

- `state=1`，`taskInfo.adWatchTimes=4`。
- 广告主任务 Type=8003、TargetNum=8、Progress=0、TaskFinishTime=0、TaskMaxTimes=1、State=1。
- 下载加速任务 Type=8003、TargetNum=1、Progress=0、TaskFinishTime=0、TaskMaxTimes=1、State=1。
- `accExchResQty=0`，一个商品组共 13 件商品。
- `baseInfo.integral` 的兑换门槛为：6 件各 5000、5 件各 10000、1 件 1000、1 件 1；均大于当前资源 0。

约字符 878200 的正式前端在商品 status 为未兑换/已兑换的可继续状态时，还必须检查 `accExchResQty >= baseInfo.integral` 才显示待领取。本轮据此筛选可兑换候选为 0。`baseInfo.value` 是商品奖励数值，不能替代 integral 成本；remainNum、userRemainNum、库存为非零或 -1，也不能表示用户已拥有免费兑换资格。

`accExchResQty` 是该活动用于兑换的累计资源。本轮没有把它与普通金币余额混为一谈，没有报告广告/下载任务，也没有调用 `ActiveCenterExchangeSvr.ExchangeGift`。

## 天天抽奖：剩余次数与连续抽奖奖励

约字符 379200 的正式页初始化使用以下精确大小写和固定参数：

```javascript
// music.actCenter.CoinLotterySvr
GetCoinUserInfo({ Param: 1, Playid: "PR-Lottery-20240408-33489273491" })
GetCoinPrizeList({ Param: 1, Playid: "PR-Lottery-20240408-33489273491" })
GetUserShowData({ Param: 1, Playid: "PR-Lottery-20240408-33489273491" })

// music.actCenter.ActCenterSignNewSvr
GetSignInTaskList({ ActID: "Z156KEu" })
GetSignInSummary({ ActID: "Z156KEu" })

// music.activeCenter.ActTaskNewSvr；广告任务读取
GetTaskInfos({ ActID: "1DNTy6", TaskIDs: ["Z7zTYm"] })
```

本轮实号只读前三类中的 GetCoinUserInfo 及两个 Sign getter，未读取中奖者或历史展示资料。结果：可用 `lotteryRemain=0`；连续任务七个阶段全部 `State=0`、`ActDataProgress=0`；摘要 `LastSignInDay=0`、`MaxSignContinueDays=0`。相应接口均外层 code=0，两个 Sign getter 内层 retCode=0。

约字符 64000 的连续奖励枚举是 DOING=0、GOT=1、GET=2。约字符 484500 的连续奖励组件仅允许 GET=2 且有实际 PlayID 的阶段领取；当前没有这种候选。这里不能套用其他活动中 State=1 为进行中的枚举。

约字符 472400 的抽奖组件以 `lotteryRemain > 0` 区分直接抽取和看广告获取机会。后者剩余广告数来自 TaskMaxTimes - TaskFinishTime，不能冒充免费抽奖次数。广告完成后才用真实 token 向 TaskActDataReport 报告。

真正抽取调用 `UserCoinLottery`；只有它成功后，页面才自动调用本活动 `SignIn`，推进的是连续抽奖奖励。不能把函数名 SignIn 解释成独立的每日免费领券。以上写接口，以及 `AwardPrize`，本轮均未调用。

## 听歌挑战赛：只读状态与付费报名分开

约字符 98200 的两个正式默认参数，以及约 105900 的初始化：

```javascript
// music.activeCenter.ListenSongChallengeSvr
GetContinueChallenge({ actID: "ZS90bs", modID: "Z4j1tv" })
GetTopicChallenge({ actID: "ZS90bs", modID: "1YNCNp" })
```

本轮仅匿名读取，均返回 code=1000；未用实号报名、听歌、报告或领取。约字符 160100 的普通开始挑战按钮明确标注消耗 100 金币，随后调用 `SignUp`，所以不将普通报名列为免费候选。

GetTopicChallenge 返回的 TaskList 用于页面下方更多主题挑战卡片，约字符 65900 的点击逻辑只打开各自真实 TaskButtonLink；没有在此处直接发放免费奖励。不能拿 modID 猜测其中活动的报名或领奖协议。现有挑战的任务可能有 DONE=2 状态，但本轮没有读取到已完成资格，也没有调用 AwardTaskPrize。

## 本轮完成范围

本轮仅新增此研究记录，没有修改自动任务白名单或活动实现。已确认的 getter 可用于后续准确状态检查；错误响应、零余额、配置奖励值和广告剩余次数都不能作为直接执行领奖/抽奖的依据。
