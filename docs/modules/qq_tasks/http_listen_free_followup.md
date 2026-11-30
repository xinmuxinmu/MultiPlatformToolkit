# 听歌未计入的只读 HTTP 后续核对

日期：2026-11-29，Asia/Shanghai。对象是当前歌手乐迷勋章的 `listen_song`（完整收听歌曲，0/6），不是歌词卡池另一个数值类型 3 的“收听10分钟”任务。本轮只读已有登录态的任务与歌曲元数据、检查 Cookie 字段是否存在，并读取官方公开 JavaScript。没有获取或重放音频，没有调用播放统计、SDK 遥测、任务报告、奖励领取、浏览器、桌面、本机 QQ API 或应用桥；没有更换客户端、设备或来源字段。账号原文、Cookie 值、任务凭证、媒体鉴权地址均未输出或保存。

## 结论

目前仍不能将此前 110 秒实验未计入归因于一个已证实的协议字段错误。已通过本轮只读数据排除“歌曲不在官方任务歌单”“目标歌手不匹配”“遗漏任务 From=1”“未关注歌手”及“现有网页登录 GUID 缺失”等具体猜测。当前正式前端没有公布该任务的最短秒数，也未提供独立的服务器播放位置/听歌流水读取接口。

证据缺口仍是：现行网页 `cgi_music_webreport.fcg` 的一条成功传输，是否以及如何成为乐迷勋章 `listen_song` 的有效完整收听。此前实验已经证明媒体处理及统计传输，尚未证明这层服务器归因；不能以新的来源、客户端或设备参数猜测替代它。

## 本轮只读结果

沿项目已有 `MusicClient._medal_call` 请求，未改变登录态或请求公共参数：

| 检查 | 读到的事实 | 能排除或保留的结论 |
| --- | --- | --- |
| `MedalTaskSrv.GetTaskList` | `From=1`；34 项任务；`listen_song` 的 `GotTimes=0`、`AchievedTimes=0`、`TotalTimes=6`、`Status=0`、`NeedReportCondition=0` | 仍未观察到延迟入账；项目读取来源与正式页面一致 |
| 任务所属 Detail | `Followed=1` | 不是正式页面“请先关注歌手”的前置门槛未满足 |
| 任务配置 | `Ext={}`；`RuleInfo.IsShow=false`，其 Text/Scheme 为空；无公开秒数或指定歌曲清单 | 不能编造“至少120秒”或其他时长阈值来解释109秒歌曲 |
| 任务按钮 | 原 `BtnJumpURL` 与 `BtnInfo.JumpURL` 均解码为同一目标歌手的 `personalProfile`、`tabId=song` | 未发现按钮指向另一首特定歌曲；未执行原生跳转 |
| 正式歌曲列表 | `UnifiedHomepageSrv.GetSongList` 返回20首；实验曲目 ID `214065601`《谁》仍在列表，`interval=109`、`type=0`、`pay.pay_play=0`，唯一歌手与目标相同 | 目标列表、免费资格和歌手身份均有独立只读证据；这仍不等于任务记账 |
| 现有 Cookie 形状 | `pgv_pvid` 存在，且符合数字字符串约束 | 本轮没有证据支持“缺少 GUID 导致未计入”；未输出或生成其值 |

`Desc` 只展示乐迷值倍率提示，不包含收听秒数规则。歌词卡池任务中的“10分钟”不应套用到勋章0/6的整曲任务上，二者使用不同服务和计数单位。

## 正式 star_detail 的调用条件

已核对当前公开缓存的字节哈希，未将旧 `detail` 或旧公共 bundle 当作当前歌手页：

    https://y.qq.com/n3/medal_collection/pages/medal_collection_v3/star_detail.723eafafb400ec2d225d.bundle.js
    bytes: 1120921
    SHA256: 0e98d05e6c1115616328a8e27b69ae941031052dd6dada9998c295bc4d5655ec

以下为 UTF-8 解码后的近似字符偏移：

- 约1028300：页面批量读取歌曲与任务。歌曲参数为 `SingerMid`、`TabID=song_sing`、`Order=1`、`PageSize=20`；任务参数为 `From=1`、`MedalID`。`songlistRet.List` 直接写入 `zn.current`。没有额外请求给“下一首任务歌曲”或为歌曲建立任务会话。
- 约1028328：另一个 `From=LadderTaskFromFansTaskCompleted(1)` 属于 `GetLadderTaskInfo`；其 `GroupKeyType=TaskGroupKeyMedalID(1)`、`GroupKey` 和 `MedalID` 都绑定勋章。这是阶梯奖励读取来源，不能搬到媒体统计 `Ffromtag1`。
- 约1097300：任务点击先检查歌手关注状态；当前已满足。之后优先调用 `Ri[TaskType]`，只有没有处理器的任务才走 `BtnJumpURL` 通用入口。
- 约1083998：`LISTEN_SONG` 处理器仅传 `songList=zn.current`，完成回调为空。它不调用 `Ta(task)` 或 `Oa(...)` 条件报告。
- 约574971：听歌控制器先打开歌手歌曲页，500毫秒后把整份列表的实际 songid 交给播放列表。该调用没有显式传入勋章ID、任务ID、source、fromtag或听歌完成凭证。这只说明网页传参；不能推断客户端内部的播放归因实现。
- 约1078870：任务/阶梯刷新仍以 `From=1` 回读 `GetTaskList`。未发现一个从服务器取得当前歌曲播放秒数的专用分支。

该 bundle 约605505 虽然定义了 `GetTaskInfo`，但本页实际调用约1000411 处为 `From=7`、`GroupKeyType=1`、`GroupKey`，用于额外广告赠礼/惊喜任务。没有观察到它用于 `listen_song`，因此本轮没有猜造听歌版参数去调用它。`GetFanValueRecord` 也仅能由名称和定义确认是乐迷值记录，未定位到听歌逐秒状态读取的正式参数，未试探。

## 网页播放器与历史/进度接口检查

从正式 `/n/ryqq_v2/profile` 实际脚本和 runtime chunk map 读取当前公开资源：

| 资源 | 字节数 | SHA256 |
| --- | ---: | --- |
| `profile.chunk.c9eb1f221de59f8c5fa7.js` | 65840 | `6e3fe143472aba899b8afd722e8c0ece0fbba959b93f3b7d0235e409dcfac260` |
| `common.chunk.52cd4bbc34345f6dc1fe.js` | 492285 | `c8567d470f377258a637298b226bb2846d0fe29a6bc922017ed781aecb09e8f1` |
| `Page.chunk.8ffcfbf366f7ae2750e2.js` | 22930 | `f97ccc1c627dbd057b69ef2a520590d6a98fe34e1c716b43e8f885a072a10965` |
| `player.chunk.5f77f581e6c2238815ce.js` | 83975 | `6c56e95f0bea303f3c6244bcf5c324d760e4c875d70fab26e989bc7b28ecbb58` |

资源的正式公共基路径均为 `https://y.qq.com/ryqq/js/`。当前 profile 展示收藏/歌单等，没有找到服务器听歌历史或播放位置查询。common 中的 history 命中属于搜索历史、MV榜单等；不能因方法或变量含 history 就当作播放流水。`music.musichallSong.PlayLyricInfo / GetPlayLyricInfo` 的调用处理 lyric/trans，是歌词读取，不返回本次播放消费秒数。上述结论仅覆盖本次检查的正式资源，不代表所有官方产品都没有此类内部接口。

player 的 `currentTime` 仍来自实际 HTMLAudio/QMA 后端的本地 `timeupdate` 事件，再由网页传入统计序列化器，没有服务器 GET 进度函数。序列化器约36311读取现有 `pgv_pvid`，缺失时才生成并写入 Cookie；约36798固定 `Fversion=1`。这些已与现有实验模块核对，没有发现可证实的新字段修正。

约36900还存在独立 `webcomm`、`cmd=25` 的播放器诊断路径，其调用点是 playCount、downloadError、playError、firstCache/secondCache，带 playSessionId/媒体URL等诊断信息，并非已发现的整曲信用查询或确认。它不是安全的补报方法；本轮没有发送，也不建议用自定义处理器冒充官方后端事件。

## 最小可验证下一步

当前可安全继续的检查仍是独立、只读的 `GetTaskList {From:1,MedalID}`：内部按同一任务标识比较 `GotTimes`、`AchievedTimes`、`TotalTimes` 与 `Status`，只输出脱敏计数，用来判断此前单次统计是否最终延迟入账。若仍为0/6，结果仍是未验证信用，不重放同曲、不重发统计、不试换身份或来源。

本轮没有找到能证明完整听歌已被服务器接收、但尚未结算勋章的专用只读接口，因此没有证据充分的第二次播放实验方案。下一项研究应以新的正式接口或明确规则证据为起点，而不是扩大报告次数。所有实现文件保持不变。
