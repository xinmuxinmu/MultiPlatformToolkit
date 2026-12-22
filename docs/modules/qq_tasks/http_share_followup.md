# QQ 音乐分享任务 HTTP 后续核查

研究日期：2026-11-29。只读取官方静态源码与账号任务元数据；没有浏览器、桌面控制、本机 QQ 接口、实际消息发送、公开发布、条件上报或伪造分享回调。只写入本研究文档。

## 结论与已纠正的范围

当前分享仍未接通可验证完成的纯 HTTP 动作。已找到明确的 HTTP 链接准备接口，以及官方支持的无收件人目标 `copy` / `qmcode`；因此「所有分享都必须发给别人」并不准确。但生成短链、生成海报、配置分享元数据均不是已证明可计入的分享动作，不能代替实际目标成功回调。

本次特别核对了真正的歌手勋章入口。保存登录态调用 `GetUserAllMedalByModuleID` 后，所选勋章的 `DisplayList.Scheme` 指向 `star_detail.html`。先前从 `detail.html` 通用任务管理器得出的 `NeedReportCondition=0` 不会上报规则，**不能套用于歌手分享任务**。

`star_detail` 在歌曲分享/勋章分享的真实成功回调中，按按钮是否可用决定调用 `CgiReportCondition`，不检查 `NeedReportCondition`。这并不允许跳过真实分享直接上报；只是精确定位了当前缺失的前置动作。

## 本次官方资源

- 账号实际入口的公共路径：`https://i2.y.qq.com/n3/medal_collection/pages/medal_collection_v3/star_detail.html`。未记录带账号标识的完整 Scheme。
- 当前生产包：`https://y.qq.com/n3/medal_collection/pages/medal_collection_v3/star_detail.723eafafb400ec2d225d.bundle.js?max_age=6048000`。
  - 只读 HTTP 取得 1,110,263 字符；SHA256：`0e98d05e6c1115616328a8e27b69ae941031052dd6dada9998c295bc4d5655ec`。
- 页面实际加载的 SDK：`https://y.qq.com/lib/commercial/h5/music-react-2.3.0.min.js?max_age=604800&app=qqmusic&v=20241114`。
  - 只读 HTTP 取得 176,857 字符；SHA256：`b095e9961c2b621052f0631076e21940514be03157137d215de41bce21e68fa0`。
- 对照旧的 `detail.667105db514726392256.bundle.js` 与 collection index，只用于辨别入口/版本差异，不以它们覆盖歌手页逻辑。

以下偏移按 Python 解码后的字符串索引定位，资源升级后应重新核对，不适合作为运行时固定切片。

## 当前账号的分享任务元数据

只读 `music.medalHall.MedalTaskSrv/GetTaskList` 观测：

| 类型 | 标题 | 当前进度 | NeedReportCondition | ExtInfoStr 结构 |
| --- | --- | --- | --- | --- |
| `share_song` | 分享歌曲 | `0/3`，未完成 | `0` | 空 JSON 对象 |
| `share_medal` | 分享乐迷勋章 | `0/3`，未完成 | `0` | 空 JSON 对象 |

两者均未提供可直接访问的任务 `BtnJumpURL`；没有从任务数据取得分享票据、目标、HTTP 发帖地址或可回读的 share record id。任务凭据、Cookie、账号 UIN、加密账号标识和完整响应均未进入本记录。

## 歌手页的实际动作链

### 歌曲分享

生产包偏移约 `574358` 的 `shareSongTask`：

1. 使用歌手真实歌曲列表，随机选一首。
2. 经客户端播放入口选中该歌曲，随后调用 `other/callShareSong`。
3. 仅分享返回的 `code` 为零时调用上层成功回调。

偏移约 `1084161` 的歌手页 handler 在该成功回调内：

- 显示「分享成功！乐迷值将于24小时内到账！」。
- 调用 `go.current(TaskID)` 更新界面。
- `Ta(task)` 判定按钮可用后调用 `Oa(share_song, MedalID)`。

### 勋章分享

偏移约 `1066162` 的 `si()` 用真实勋章、等级与账号加密标识组装 `star_detail.html` 分享链接，用真实展示字段准备 `medal_star_v3` 海报数据。账号专属链接未输出或保存到本记录。

偏移约 `575958–576556` 的 `shareMedal` / `shareMedalTask` 先生成海报，再进入 `showShareImg`。后者先请求短链，随后调用 `other/callShareWeb`：

- 有海报时使用 `target=qmcard`，要求真实结果中 `data.musiccard.target` 存在。
- 无海报时使用普通链接参数，要求真实结果中 `data.target` 存在。
- 设有一次性回调保护，短链或海报完成不会自行触发分享成功回调。

偏移约 `1066812` 的歌手页 handler 在这个成功回调内，才提示成功、更新界面，并按按钮状态调用 `Oa(share_medal, MedalID)`。

### 上报与服务器验证边界

`Ta`（约 `1040222`）依据 `Status`、`BtnState` 与已完成按钮状态判断可用性，不读取 `NeedReportCondition`。`Oa`（约 `1040526`）调用 `music.medalHall.MedalTaskSrv/CgiReportCondition`，构造任务类型、勋章编号及扩展字段；仅传入了广告 Token 时才附带 Token。上述两个分享调用均未传 Token、目标、短链 ID 或分享记录 ID。

这说明当前前端分享路径用真实分享成功回调作为动作门槛；并不能由「请求没有 Token」推出可以省略动作。当前未发现独立的服务器分享凭证读取/创建接口可取代该回调，未发任何条件上报。

`go.current`（约 `1056375`）只是前端乐观更新：本地 `GotTimes+1`、可能标成完成、增加本地展示奖励并安排后续刷新。它不是任务服务器的回读；甚至与 `Oa` 的成功返回没有同步等待关系。因此界面立即加一、提示成功或 SDK 返回成功均不足以证明最终到账，仍须独立 `GetTaskList` 核对。

## 可复用的 HTTP 准备动作

### 长链转短链

生产包偏移约 `86636` 与 `225214`：

```text
module: music.shortUrl.sUrl
method: LongToShort
param: {longUrl:<实际分享长链>, token:<官方公开固定字面值>, expire:2592000}
result: data.shortUrl
```

这是已有通用 `musicu.fcg` HTTP 封装可复用的链接准备接口。官方源码中的 `token` 是公开固定字面值，不是本次账号取得的分享成功票据。该方法没有勋章任务类型或成功目标参数，调用后官方代码还会继续等待实际分享。

本轮仅核对源码，未发 `LongToShort` 创建请求；创建映射也不能作为奖励完成测试。若以后要增加「生成分享链接」功能，应明确返回“已准备链接”，不可返回“分享任务完成”。

### 分享海报

`getShareImg` 请求 `generateImage`，包含真实模板、展示数据、图像尺寸与 base64 结果需求。包内也存在 `POST https://i2.y.qq.com/snap_share/image` 的服务器图像生成辅助路径。这些调用用于准备海报；成功后仍进入 `callShareWeb`，没有直接发任务完成报告。

本轮没有生成账号海报或公开上传账号资料。不能将「海报已生成/二维码已生成」解释为真实分享。

## 不发给他人的官方目标与限制

页面实际 SDK 的 `On(event,result)` 在分享统计映射中支持：

| 真实成功结果目标 | 统计目标编号 | 含义/边界 |
| --- | --- | --- |
| `weixin` / `qq` / `qmim` | `1` / `3` / `6` | 外部/站内收件人目标，必须先选择实际目标；本轮不发送 |
| `timeline` / `qzone` / `sina` | `2` / `4` / `5` | 社交发布目标，本轮不发布 |
| `copy` | `7` | 官方识别“复制链接”结果，无需收件人 |
| `qmcode` | `8` | 官方识别的音乐码类目标，无需收件人；此枚举不证明其具体奖励资格 |

`copy` / `qmcode` 的存在，只证明官方分享桥可能返回这些目标。当前 SDK 仍通过 `callShareWeb` 获取结果；没有发现针对它们的纯 HTTP 创建成功记录接口。也没有找到这些目标对当前两项歌手任务是否全部计入的服务端文档。不能手工构造 `{code:0,data:{target:copy}}` 或发一条统计请求来冒充实际动作。

SDK 的 `On` 将事件发送到 `stat6.y.qq.com/pc/fcgi-bin/fcg_val_report.fcg`，`data_type=291`；这是分享统计。页面的 `share_origin_id`、`share_session_id`、`reportShare` 也是分析埋点，不是奖励票据。未发送虚假埋点。

SDK 对普通浏览环境没有 HTTP 分享降级实现：在 QQ 音乐中调用音乐分享桥，在手机 QQ/微信/空间中调用各自 JSBridge；其他浏览环境只是提示前往手机 QQ。现代微信的 `updateAppMessageShareData` / `updateTimelineShareData` 配置成功回调为空，不代表已分享。

## 下一步可验证条件

要在纯 HTTP 限制下继续接通奖励，需要发现并核对一个**真实分享动作接口**（例如官方支持的无收件人链接保存动作或真实分享记录），同时有可独立读取的记录/任务进度；随后才能按歌手页的实际条件报告并回读。当前只完成了链接准备接口和成功门槛的定位，没有这一前置动作证据。

若改走消息/动态分享，必须先确定收件人或发布位置，执行后会产生真实对外内容，不能根据“恢复自动任务”自动选择联系人或公开发布。当前无收件人目标虽然存在，也不能通过伪造回调替代纯 HTTP 动作。

## 附：小游戏与种花的歌手页返回逻辑

为排查“游戏内已真实取得奖励，但勋章外层尚未增加”的情形，额外只读核对了同一生产包。没有游玩、消耗次数、种花或调用任何完成报告。以下只描述外层源码，不推测游戏内部计分规则。

- 约 `1098474` 的任务按钮分派先查 `Ri[TaskType]`；没有专用处理器且存在 `BtnJumpURL` 时才执行 `Wa(task)`。完整 `Ri` 表没有种花专用处理器。`mini_game`、`mini_game_singer`、`MINI_GAME`、`qm_merge_arena`、`qm_tonglou`、`plantgrow` 字面均未出现在该包中，因此这些没有专用处理器的外部游戏任务走这个通用跳转分支。
- `Wa`（约 `1054412`）打开真实跳转地址，记录当前任务类型和任务编号。仅 `NeedReportCondition` 为真时，才执行 `Ta(task) && Oa(TaskType, MedalID, ExtInfoStr)`，随后本地更新；值为零时没有这次报告。这里与前述分享专用处理器不同，不能互相套用规则。
- `Lr`（约 `1017831`）是返回页面后的刷新白名单，其中包含 `FARM_GAME_PLANT_FAN_FLOWER`，不含前述小游戏类型。收到真实 `visibilityChangeV2` 返回可见事件后，延迟一秒调用 `Oi(TaskType, TaskID)`（约 `1078634`）。
- `Oi` 先检查白名单，再调用 `u.v`。后者（导出约 `211891`、实现约 `222600–223500`）批量请求 `music.medalHall.MedalTaskSrv/GetTaskList` 与 `GetLadderTaskInfo`，分别读取任务列表和阶梯信息；请求服务定义约 `225444`、`118152`。它没有调用 `CgiReportCondition`。
- `Oi` 用回读的任务替换本地对应项和今日乐迷值；若任务已不在回读列表中，还会在本地把原任务标成完成并显示原奖励文案。这个分支仍不是额外发奖或独立条件报告，判断最终到账应看服务器返回的进度和值。

在此次固定版本的歌手外层，未发现小游戏真实操作后、或种花返回后，另一个绕过 `NeedReportCondition` 的无条件 `Oa/CgiReportCondition`。种花存在独立返回处理，但它是服务器回读。仅凭游戏内奖励而外层为零，不能据此补发一次条件报告，也不能在当前证据下断言具体游戏关联参数或异步入账时机。
