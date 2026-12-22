# 免费游戏外层任务归因补核

日期：2026-11-29，Asia/Shanghai。只读核对项目代码、官方公开脚本与现有登录态下的 HTTP 读取接口；没有开局、心跳、落子、结算、条件报告、广告操作或领奖请求，没有调用浏览器、桌面、QQ 本机 API。未输出 Cookie、UIN、订单或认证地址。

## 结论

本轮没有找到可以证实的免费游戏业务上下文遗漏。当前合成、盖楼使用的 ObjectID、盖楼 Source、平台 appId 及开局/结算请求体均与实际入口和固定版本官方脚本一致。不能为使外层任务增加而把 ObjectID 改成所选勋章编号，也没有依据增加源码未使用的 MedalID、TaskID 或 Source 参数。

此前真实合成结算奖励 10、外层任务仍为 0/1 的记录见 `http_protocol_notes.md`；本轮没有重放该局。只读回查时合成免费体力为 0/1，盖楼剩余免费次数为 0。因此此次研究没有可用免费次数来继续验证新的游戏写入。公开客户端不包含服务器如何把游戏奖励映射到勋章任务的实现，当前证据不能确定外层未增加的原因。

## 实际 GetTaskList 与首页读取

实际所选勋章记录为 `974436`。以下只列真实任务入口中的公共业务参数，不保存完整跳转地址：

| 项目 | 合成勋章 | 盖楼挑战 |
| --- | --- | --- |
| TaskType | mini_game_singer | mini_game |
| 公共路径 | /tmegames/qm_merge_arena/index.html | /tmegames/web_pages/qm_tonglou/index.html |
| 游戏对象参数 | id=974419 | singerId=974419 |
| 来源参数 | 未提供 source 或 adtag | source=medal，type=xzgl |
| 其余实际查询参数 | _hidehd=2，_miniplayer=1 | _button=1，_hidehd=1，_miniplayer=1 |
| NeedReportCondition | 0 | 0 |
| AchievedTimes / TotalTimes / Status | 0 / 1 / 0 | 0 / 1 / 0 |
| ExtInfoStr 解析结果 | 空对象 | 空对象 |
| Ext 字典 | 空 | 空 |
| 只读 GetStartPage 当前免费量 | CurrentStamina=0，MaxStamina=1 | LeftPlayTimes=0 |

`ExtInfoStr` 实际是长度为 2 的字符串 `"{}"`，不是空字符串；其 JSON 内容为空对象，未携带另一个归因参数或任务凭据。前文记录中“为空”应理解为语义空对象。翻卡任务的 ExtInfoStr 是另一种结构，不能套用于合成或盖楼。

### 两种编号不能直接互换

只读核对提供了直接映射证据：勋章列表中的 `MedalID=974436`，名称为“封茗囧菌”；`build_tower.BuildTowerApi/GetStartPage` 使用真实入口 `ObjectID=974419` 时，返回 ShowList 中该对象名称同样为“封茗囧菌”。

因此目前可确认：同一歌手在勋章记录和游戏入口中出现不同数字标识。游戏入口的 `974419` 没有因与所选 MedalID 不相等而被证明错误；当前代码从入口取值的行为有源码及实际返回支持。将其替换为 `974436` 会改变官方入口指定的对象，本轮没有这样请求。

## 固定官方资源

本轮通过公开 HTTP 重新读取以下资源。偏移均为 UTF-8 解码后的近似字符位置：

| 官方资源 | 字节数 | SHA256 |
| --- | ---: | --- |
| `https://y.qq.com/n3/medal_collection/pages/medal_collection_v3/star_detail.723eafafb400ec2d225d.bundle.js?max_age=6048000` | 1120921 | `0e98d05e6c1115616328a8e27b69ae941031052dd6dada9998c295bc4d5655ec` |
| `https://game.y.qq.com/tmegames/qm_merge_arena/assets/main/index.10ae9.js` | 289815 | `ad47ea45dd25723f6d35c91617d95cf2a4a10d79b806847e145a494bda1443d3` |
| `https://game.y.qq.com/tmegames/web_pages/qm_tonglou/js/index.web.103411.e1917548.js` | 538010 | `7bf4231fc9ffd2c1ff3e3bb2afa60d02330994dabd1d6ef27cd2d7f731b15310` |

## 歌手页是否另加业务参数

实际 star_detail 包约 1098474 的按钮分派在没有任务专用处理器时调用 `Wa(task)`。约 1054412 的 Wa 从任务取 TaskType、TaskID、BtnJumpURL、ExtInfoStr 和 NeedReportCondition：网页入口直接交给 openUrl，应用入口交给 scheme 分支。这里没有给小游戏入口追加 MedalID、TaskID、source、adtag、searchid 或嵌套 param。随后仅在 NeedReportCondition 为真时才执行 `Ta(task) && Oa(TaskType, MedalID, ExtInfoStr)`。

本轮两项 NeedReportCondition 均为 0，因此官方通用处理器也没有这次额外条件报告。盲盒、分享、交易等其他专用处理器有不同的跳转拼参或回调逻辑，不能推广到这两个游戏。此次实际入口的 query 与两个 parser 识别出的目标均为 `974419`；没有发现被 parser 丢弃的已提供业务参数。

## 免费游戏请求体逐项对照

| 环节 | 固定版本官方行为 | 当前项目行为 |
| --- | --- | --- |
| 合成 appId | mergeArenaTmeConfig appId=30000060，约 173859 | MergeHTTP 的 x-gopen-app-id=30000060 |
| 合成对象来源 | pageParam 按 id/ObjectID 等名称取值，约 183802；实际入口提供 id | parse_merge_target 返回实际 id |
| 合成首页 | GetStartPage {ObjectID}，约 177809 | 相同 |
| 合成订单 | GenerateOrderID {}，约 178489 后 | 相同；本轮未调用 |
| 合成开局 | StartGame {OrderID, ObjectID}，约 178974 | 相同；没有额外 Source；本轮未调用 |
| 合成结算 | SettleGame {OrderID, LevelResults}，约 179970 | 相同字段；本轮未调用 |
| 盖楼 appId | d1=30000061，约 413527 | TowerHTTP 的 x-gopen-app-id=30000061 |
| 盖楼对象/来源 | fe 取 singerId/singerid，ft 取 source/Source 并 trim，约 417504 | parser 限定 singerId、source=medal，与此次入口相符 |
| 盖楼首页 | GetStartPage {ObjectID}，约 418369 | 相同 |
| 盖楼开局 | GenerateOrderID {} 后 StartGame {OrderID, ObjectID}，来源非空才加 Source，约 419792–420254 | 发送 Source=medal，与实际入口一致；本轮未调用 |
| 盖楼结算 | SettleGame {OrderID, SettleInfo:{Score:String, Floor:String, TowerStatus}}，约 421663 | 相同字段；本轮未调用 |

合成脚本中的 source/adtag 读取位于广告收入归因及盲盒跳转构建分支；免费 GetStartPage、StartGame、SettleGame 请求体没有使用它们，实际任务也未提供它们。盖楼的 source 则确实传入 StartGame；本项目在已限定 source=medal 的入口下保留该值。两者不能混为同一协议。

两种游戏的官方请求封装均把业务 data 交给平台 requestWithPlatform，再附各自 x-gopen-app-id；未发现封装层把所选外层 MedalID 或 TaskID 合入免费业务请求体的代码。在已核对的游戏调用链中，没有找到结算后另一个 CgiReportCondition/GameTaskReport。此结论限于已核对的固定版本，不声称穷尽服务器内部任务系统。

## 已确认的页面行为差异及其边界

合成网页另有统计行为，当前数值游戏适配器没有模拟网页曝光：约 90000–93000 的 MergeArenaH5Reporter 向 QmfeUnityReport 的 reportEleExposure 发送 create_entry、create_home、create_time，公共 ext 中含 singerid、页面分类和真实页面停留时间。约 183000 的 host.track 进入 SDK reportCommon，结算事件为 merge_arena_game-settle。这些调用与返回 Award 的 SettleGame 分离，源码未在这里返回可用于勋章条件报告的完成凭据。

这是可证实的执行路径差异，但不是它们控制外层奖励的证据；不能为了试探归因而伪造网页曝光或页面停留。免费游戏业务返回奖励与外层勋章进度未增加应继续分别记录，不能把统计发送当成任务完成。

后续若有新的真实免费次数，可在主流程中保留开局前后独立游戏状态与外层 GetTaskList 的安全摘要；现阶段没有证据支持修改业务参数或补发条件报告。本轮没有为猜测归因而额外消耗次数。
