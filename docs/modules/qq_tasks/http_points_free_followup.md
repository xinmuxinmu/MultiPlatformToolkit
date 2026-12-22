# 积分中心免费任务与待领取奖励：HTTP 只读复核

研究日期：2026-11-29（Asia/Shanghai）。范围为 QQ 音乐积分中心生产页面、现有登录态的只读 HTTP 任务盘点，以及领奖前置条件。没有操作浏览器、QQ 音乐客户端或本机应用接口，没有重新登录。

## 本轮结论

现有 Cookie 可直接读取积分中心，相关 RPC 外层 `code=0`、业务层 `retCode/RetCode=0`。本轮没有出现需要重新登录的证据。

当前账号的积分中心返回 6 个楼层，其中 3 个任务模块属于活动 `Z1NRf2o`。楼层配置和独立 `GetTaskModules` 读回一致：共 70 项任务，全部为 `State=1`、`Progress=0`，**没有 `State=2` 的已完成待领取奖励**。其中 62 项为视频广告任务，8 项为听歌任务。这个结果只适用于本次积分中心盘点，不能替代乐迷勋章任务页的完成数或乐迷值核验。

`TaskScopeManageSvr.AutoAward` 是页面“观看视频得抽奖次数”的广告发奖链路，官方代码只在广告播放回调成功后调用它。本轮没有证据表明它能通用补做其他免费任务，也没有调用它试探服务器。

## 公开生产资源与可重复定位

已通过不带账号认证的普通 HTTP GET 独立核对生产脚本，状态 200：

```text
https://y.qq.com/n3/client/pages/points_center/index.ba5f670626dedb993e2e.bundle.js?max_age=604800
bytes: 1064817
SHA256: 6cd00cc1e57d63612f5451ab82b2d3853b34eed9edd09543e0655042aa426862
```

脚本的 webpack public path 为 `//y.qq.com/n3/client/pages/points_center/`。研究只捕获 webpack 模块表并查看模块函数源码，没有执行网页入口、广告模块或客户端桥接。可定位的模块：

| 模块 | 与本研究有关的内容 |
| --- | --- |
| 4、6 | 公开活动常量、任务类型和任务状态枚举 |
| 15 | 页面楼层查询、积分余额查询封装 |
| 17 | `ActTaskNewSvr` 任务查询、领奖与行为上报封装 |
| 19 | 激励广告 handler，`showAD` 调用实际广告展示接口 |
| 24 | `transitionTaskStatus`，按服务端任务状态选择行为上报或领奖 |
| 27 | `GetTaskModules` 查询与操作后重新查询 |
| 179、191 | 金币余额查询封装及其刷新 hook，仅分析源码 |
| 209 | `AutoAward`、`ActGetTaskList` 和抽奖相关封装 |
| 258 | `GetTaskInfos` 查询与操作后重新查询 |
| 329 | 页面调用方、听歌阶段领奖、广告成功后的 `AutoAward` |

## 只读 HTTP 请求

复用项目现有 `MusicClient._medal_call`，通过 QQ 音乐 `musicu.fcg` 发送 RPC。HTTP POST 在这里是传输形式；本轮只允许以下已由生产源码确认的查询方法。认证值不写入本文。

### 楼层与任务发现：已实测

```json
{
  "module": "music.activeCenter.ActiveCenterZoneSvr",
  "method": "GetFloors",
  "param": {"release": 1, "withDuiba": false}
}
```

源码还会在页面有 `pageKey` 时传 `kk`；普通生产页面没有该值时省略它。不能猜测 `ActID`、任务模块或任务编号：应解析响应 `Floors[].ItemList[].ResourceConf` JSON，读取其中的 `ActID`、`ActTaskModule.ID`、`ActTask.ID`。本轮配置只发现任务模块，没有独立 `ActTask` 配置。

响应需同时通过 RPC 状态、业务 `RetCode` 和结构检查。`UsrInfo` 是账号资料，不能整包记录；本文没有输出它。

### 任务模块独立读回：已实测

```json
{
  "module": "music.activeCenter.ActTaskNewSvr",
  "method": "GetTaskModules",
  "param": {
    "actID": "Z1NRf2o",
    "taskModuleIDs": ["23HlpG", "2uqbp1", "Z2bm09B"]
  }
}
```

这些 ID 均取自本次楼层配置，不能当作永久常量。成功结构为 `data.retCode=0`、`data.taskModules[moduleID]`。生产页面封装设置 `comm.mesh_devops=DevopsBase`；本轮复用项目原有 comm 也成功读回。

### 单任务读回：仅源码确认，未调用

```json
{
  "module": "music.activeCenter.ActTaskNewSvr",
  "method": "GetTaskInfos",
  "param": {"actID": "来自当前配置", "taskIDs": ["来自当前配置"]}
}
```

生产模块 258 使用 `comm.mesh_devops=DevopsBase`，成功结构为 `data.retCode=0` 和 `data.taskInfos`。它和模块查询适合在后续已有合法任务操作后重新读状态。

### 广告抽奖次数查询：已实测

```json
{
  "module": "music.actTaskSvr.ActTaskSvr",
  "method": "ActGetTaskList",
  "param": {"actID": "1yD38H"}
}
```

本轮 `code=0`、`retCode=0`，返回 1 项：

| 字段 | 安全摘要 |
| --- | --- |
| `tid` | `Z5uAwa` |
| `tTitle` | 观看视频得抽奖次数 |
| `tType` / `tStatus` | 1 / 1 |
| `tProgress` / `tFinishTarget` | 0 / 1 |
| `tMaxCompelteTimes` / `tCompleteCount` | 5 / 0 |

注意字段确实拼作 `tMaxCompelteTimes`。页面模块 329 用第一项的 `tMaxCompelteTimes - tCompleteCount` 算剩余可看广告次数，所以这里的 5 表示尚可完成的广告次数，不是 5 次已完成待领奖。这个旧服务的 `tStatus` 也不能直接套用下文 `ActTaskNewSvr.State` 枚举。

## 当前账号安全盘点

以下来自 `GetFloors`，并由独立 `GetTaskModules` 确认；没有上报任何完成行为。

| 模块 ID | 名称 / ShowStyle | 任务数 | 类型 | 状态与进度 |
| --- | --- | ---: | --- | --- |
| `23HlpG` | 看视频领金币 / `video` | 60 | 全部 `Type=1003` | 全部 `State=1`、`Progress=0` |
| `2uqbp1` | 惊喜任务 / `surprise` | 1 | `Type=1003` | `State=1`、`Progress=0` |
| `Z2bm09B` | 听歌得金币 / `listen` | 9 | 8 项 `Type=1`，1 项 `Type=1003` | 全部 `State=1`、`Progress=0` |
| 合计 |  | 70 | 62 项广告、8 项听歌 | 待领取 `State=2` 为 0 |

视频 60 档的 `TargetNum` 为 1 至 60；奖品 `Value` 分布为 300×2、100×18、999×4、200×36。惊喜广告本次配置的奖品值为 0，不能把动态广告奖励推断成固定收益。听歌模块末尾还有一项“听歌领金币-视频广告”，不能把整个模块都归为普通听歌。

听歌 8 档均为 `Type=1`，当前状态和进度均为 1 / 0：

| ID | 名称 | TargetNum（秒） | PrizeList.Value |
| --- | --- | ---: | ---: |
| `1t6aYH` | 30秒 | 30 | 20 |
| `26ngPf` | 3分钟 | 180 | 20 |
| `Z2jelcp` | 5分钟 | 300 | 20 |
| `Z1iAs1A` | 10分钟 | 600 | 30 |
| `Z1cATE5` | 15分钟 | 900 | 30 |
| `2mDE7e` | 20分钟 | 1200 | 30 |
| `BM3WX` | 25分钟 | 1500 | 30 |
| `16T7PC` | 30分钟 | 1800 | 100 |

页面显示的奖品单位是金币；不要把这些 `Value` 与积分余额、乐迷值或游戏内余额混加。当前读数没有听歌进度，不能通过单次“领取”请求证明真实听歌已经完成。

模块 329 的听歌调用方按服务端 `Progress` 与目标秒数判断是否出现“领取金币”。最后一档还会先执行 `showAwardAD()`，只在广告成功回调后继续任务操作。本轮没有执行该回调，也没有找到可替代它的完整纯 HTTP 广告完成协议。仅看任务 `Type=1` 不足以推断每一档都没有广告前置条件。

## `AwardTaskPrize` 的真实前置条件

模块 6 和模块 24 共同给出的 `ActTaskNewSvr` 状态语义：

| State | 枚举 | 页面行为 |
| ---: | --- | --- |
| 0 | LOCKED | 未解锁 |
| 1 | DOING | 去完成；走行为上报分支 |
| 2 | DONE | 立即领取；走领奖分支 |
| 3 | GOT | 已领取 / 明日再来 |

`State=1` 时调用的是 `TaskActDataReport`，参数包括小写 `taskID`、`actData`、`actDataExt`。这是任务行为写入，不是查询，也不是已有奖励的单纯补领。本轮没有调用。

`State=2` 时调用的领奖参数形状为：

```json
{
  "module": "music.activeCenter.ActTaskNewSvr",
  "method": "AwardTaskPrize",
  "param": {
    "actID": "当前活动 ID",
    "TaskID": "当前服务端任务 ID",
    "fromID": "当前来源"
  }
}
```

领奖的 `TaskID` 首字母大写，不能沿用上报分支的小写写法。该请求仍然是账号写操作；本文只记录生产协议，没有实测领奖。`retCode=109999` 会进入验证流程，不能把它当作成功或无条件重试。响应还可能返回 `adTaskList`，不能因此递归完成附加广告。

模块 27 / 258 在任务操作后会重新调用查询接口。后续如实现“仅补领已完成免费奖励”，至少应在操作前由服务器确认 `State=2`，操作后独立读到该任务 `State=3`；业务成功码和 `awardValue` 不能单独充当到账证明。`State=1`、未知类型、验证要求或不清楚的前置条件应保持未完成，不能改本地状态后领奖。

生产页面还存在一个按 `AwardTime + TargetNum - Ext.NowTime` 倒计时的定时任务调用方，它会在客户端构造 `State=DONE` 后调用通用领奖函数。这是特定任务的 UI 逻辑，不是可以对任何任务覆盖服务端状态的依据。本轮没有发现这种独立任务配置，也没有调用对应领奖。

余额核验需要分币种：模块 15 的 `music.activeCenter.ScoreProxySvr.QureyScoreCgi` 返回 `totalScore`；金币模块 179 / 191 使用 `music.adsEarning.PointWithdrawSvr.QueryWithdrawTierInfo` 读取 `pointBalance`。以上均只分析源码，未调用这些余额接口，也未执行提现、兑换或任何金融绑定。`GetFloors.UsrInfo.TotalScore` 是积分头部信息，不能替代金币到账核验。

## 为什么不能把 `AutoAward` 当作通用免费任务接口

模块 209 的公开封装参数为：

```json
{
  "module": "music.activeCenter.TaskScopeManageSvr",
  "method": "AutoAward",
  "param": {
    "ActID": "1yD38H",
    "ReqID": "",
    "ReqTime": 0,
    "ActTypes": [{"TaskID": "Z5uAwa", "ActParam": "1"}]
  }
}
```

该封装设置 `comm.mesh_devops=DevopsNewActCenter`。模块 329 将模块 209 引入为 `Me`，`Me.b()` 的调用顺序是：

1. 调用当前激励广告 handler 的 `showAD()`。
2. 只有广告结果 `code==0` 才调用 `AutoAward`。
3. 只有 RPC `code==0` 且 `data.RetCode==0` 才刷新任务次数和抽奖状态。

模块 19 的 `showAD()` 最终通过 QQ 音乐客户端桥接展示激励广告，成功后才返回成功结果。这里只把它作为公开协议前置条件的证据，没有执行任何本机接口。

`AutoAward` 参数里没有显式广告 token，**不代表后端不校验广告 SDK 已产生的服务端记录**。目前确认的是前端调用条件和只读次数，不是后端完整验证条件。本轮没有真实广告成功凭证，没有调用 `AutoAward`、没有抽奖，也没有伪造 SDK 回调或上报。

## 后续实现边界

当前可落实的是：发现真实任务配置 → 只读状态盘点 → 将 `State=2` 的合法免费奖励单独列为补领候选 → 操作后做任务状态与同币种余额核验。本次候选数为 0，因此没有新增账号写操作。

普通听歌的纯 HTTP 真实计时与凭证链路、广告 SDK 的合法 HTTP 完成协议仍未闭环。页面公开的写接口名称和简单参数本身不能证明这些行为已经完成。付费、购买、兑换、提现、金融绑定继续排除。

本轮账号请求只使用 `GetFloors`、`GetTaskModules`、`ActGetTaskList`。没有调用 `AutoAward`、`AwardTaskPrize`、`TaskActDataReport`、`TaskFinish`、`DoSleep`、`DoShare`，没有执行任务完成、分享、领取、兑换或交易写入。没有重新运行当天额度已用完的翻卡游戏。
