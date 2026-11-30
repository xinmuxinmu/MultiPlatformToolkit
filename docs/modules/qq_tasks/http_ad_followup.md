# QQ 音乐广告纯 HTTP 跟进研究

研究日期：2026-11-29，Asia/Shanghai。读取官方公开 HTML、JavaScript、帮助中心文章，并在真实盲盒入口补核中通过现有 HTTP client 只读 `GetTaskList`、`GetLadderTaskInfo`；账号标识、Cookie、任务完整跳转地址、凭证和完整账号响应均未输出或保存到本记录。没有浏览器、桌面操作、本机 QQ API、账号写入或广告生命周期写入。没有请求广告素材、曝光、播放统计、点击、奖励领取或勋章条件上报，也没有生成设备证明或完成 Token。

## 结论

本次沿优量汇官方 H5 广告网络适配及真正的歌手勋章生产入口继续研究，找到了公开 HTTP 广告请求与视频统计实现，但没有找到能为当前常规激励广告任务签发真实完成凭证的纯 HTTP 奖励链。不能据此将这些任务标记为自动可执行。

当前 `watch_ads_blind_box_singer` 与常规激励广告使用不同入口：歌手页先跳转真实 `BtnJumpURL`，随后仅在 `NeedReportCondition` 为真时报告页面任务，不传广告 Token。已沿真实目标 `medal_blind_box` 独立核查：初始化/阶梯进度可以 HTTP 读取，但真实广告来源仍为 UniSDK bridge；奖励视频与图文广告采用不同 Token 来源和完成门槛。因此不能把它一概解释为歌手页 `COMPLETE_WATCH`，也不能从进入页面或读到阶梯推断视频奖励已完成。

关键区别是：H5 广告 SDK 包含普通网页广告传输，不代表其中的激励视频也使用该传输；广告平台的服务端验证则是平台向媒体服务器发送验证回调，不是终端用户可直接领取奖励的接口。

## 1. 当前歌手生产页与对照页

先前重新 HTTP 读取的通用 `detail.html` 仍引用 `h5unisdk-1.4.js` 与 `detail.667105db514726392256.bundle.js`，但它不能覆盖歌手页任务逻辑。另一路对真实 `DisplayList.Scheme` 的核查已确认当前账号歌手入口是 `star_detail.html`，见 `http_share_followup.md`。本节最初仅读公共生产包；随后为定位盲盒目标增加下述只读任务元数据核查。

本次直接 HTTP GET `https://i2.y.qq.com/n3/medal_collection/pages/medal_collection_v3/star_detail.html` 及 `y.qq.com` 同路径公共页，两者均引用同一 `h5unisdk-1.4.js` 和 `star_detail.723eafafb400ec2d225d.bundle.js`。生产包为 1,120,921 原始字节、1,110,263 个 UTF-8 解码字符，SHA256 为 `0e98d05e6c1115616328a8e27b69ae941031052dd6dada9998c295bc4d5655ec`。以下偏移均为此版本的 Python 字符索引，不是运行时固定切片。

新拉取的独立 UniSDK 与此前缓存的归一化文本相同，原始字节哈希差异来自换行表示，不能当作协议更新。独立 SDK 及生产包内的同类适配中，`reqRewardAd`、`showRewardAd` 仍通过 `this.send(...) → bridge.callHandler(...)`；初始化从 `window.UniSDKJSB` 获取 bridge，没有奖励完成 Token 的 HTTP 获取或生成分支。包内适配偏移约 `129259`、`140222–142200`、`156855` 可核对这条链。`needCallbackAdInfo` 只控制是否把宿主返回的广告信息传给上层，未引出网络后备实现。

### 常规激励任务

生产包枚举将 `WATCH_AD`、`WATCH_ADS_NEW`、`WATCH_ADS_SPBOX` 分别映射为 `watch_ads`、`watch_ads_new`、`watch_ads_spbox_singer`。三者在约 `1084096–1084170` 均进入歌手页 `fi(task)`，不是只使用通用任务类中的旧 handler。

- `fi`（约 `1067270`）按真实任务、勋章及歌手上下文选择广告位，并通过 `extParam.channel_type` 传上下文；随后调用 `TMEunisdk.reqRewardAd(...) → showRewardAd(...)`。这些参数是关联信息，不是可替代真实完成回调的凭证。
- `COMPLETE_WATCH=5`。歌手页约 `1081592` 监听完成事件后，按当前广告类型选择对应任务，再以 `Ta(task)` 的按钮/状态判断调用 `Oa(TaskType, MedalID, "", event.token || "")`。
- `Oa`（约 `1040526`）构造 `CgiReportCondition` 参数；Token 为真值时才加入 `Token` 字段。旧的常规广告前端允许空串穿过回调，故不能夸大为每个分支都在客户端强制非空，但实际调用位置仍在真实奖励完成事件内。没有看到仅请求广告或只等待一段时间就进入该事件的 HTTP 分支。
- 这些常规广告回调**不检查 `NeedReportCondition`**；不能沿用旧 `detail.html` 的通用规则推断是否上报。`go.current` 同时做本地乐观进度更新，不能当作服务器到账结果。
- 新的 `watch_ad_pick_one_reward`、`npickone_task_extra_watch_ad` 分支（约 `1001090`、`1004086`）还会对缺失 Token 明确失败；本次没有以空值探测其发奖接口。

本次没有发现常规激励任务真实 `COMPLETE_WATCH` Token 的公开 HTTP 来源，不推断 QQ 内部不存在其他广告服务。

### 视频盲盒跳转任务的不同路径

`watch_ads_blind_box_singer` 的歌手页 handler（约 `1087116`）先读取 `TaskType`、`TaskID`、`BtnJumpURL`、`ExtInfoStr` 和 `NeedReportCondition`；存在真实跳转地址时，调用 `jumpUrlWithParams(BtnJumpURL, {serachid: ...})`，保留等待页面返回的任务引用。仅当 `NeedReportCondition` 为真且 `Ta(task)` 可用时，紧接着调用 `Oa(TaskType, MedalID, ExtInfoStr)`，没有传 Token，也未等待本页广告完成事件。

这证明它的页面入口/条件报告与前三种常规广告不同，并不证明跳转目标中的观看、抽盒或奖励已经发生。随后已从实际任务元数据定位并研究下述目标，没有发送条件报告，不以旧 `detail.html` 回调、猜测地址或通用广告统计替代。

### 真实盲盒页与可执行的只读 HTTP 初始化

从当前已选勋章的 `GetTaskList` 仅读元数据，实际任务 `watch_ads_blind_box_singer` 为 `NeedReportCondition=0`、`Status=0`、`GotTimes=0`、`TotalTimes=1`。其真实 `BtnJumpURL` 公共路径为：

```text
https://y.qq.com/m/client/medal_blind_box/index.html
```

地址只带 `medal_id`、`singer_id` 两个上下文参数；参数值未输出，未保存完整账号链接。去掉参数后单独无 Cookie GET 公共页面及它实际引用的 `index.7aee761d1.js?max_age=604800`，没有执行 JavaScript。HTML 返回 4,865 字节，生产包 269,154 原始字节、265,869 个 UTF-8 解码字符；哈希见来源表。

包内初始化 `Q`（约 `243508`）并行读取阶梯和实验配置：

```text
music.medalHall.MedalTaskSrv / GetLadderTaskInfo
param: {MedalID:<真实勋章>, From:3, GroupKeyType:0, GroupKey:<真实歌手>}

tme_di.abtest.MusicABTest / get_strategy
param: {businessId:10, channelId:146, uin:<当前账号>,
        v_module:["QQmedalAppDirectCache", "MedalBlindBoxVideoNumber"]}
```

这两项都是标准 `uajaxAsync` / `musicu.fcg` 封装，不需要先打开客户端。实验配置只决定缓存和视频/图文顺序，不是广告完成票据。本轮只实际调用前一项 `GetLadderTaskInfo`；返回外层 `code=0`、内部 `Ret=0`，有 4 阶梯，条件均为 `watch_ads_blind_box_singer` 且各 `0/1`；最后一阶梯包含 `download_first_on_tab` 扩展键。未输出其他账号字段。

另外，源码还提供 `GetTaskInfo(From:6, GroupKeyType:0, GroupKey:<歌手>)` 读取附加任务，以及 `GetBlindBoxLotteryInfo` / `GetBlindBoxLotteryRecord` 读取资格/记录；本轮未调用这些接口。`GenerateBillNo`、`DrawBlindBoxLottery` 属于后续领抽奖流程，不是初始化或广告凭证来源，本轮没有调用。

### 后续免费资格只读核对（2026-11-29）

继续从同一固定版本公共包追到实际调用点：`Tt`（约 `245456`）使用 `GetBlindBoxLotteryInfo({MedalID})`，以 `HasDrawedToday` 和 `BlindBoxTicket.Cnt` 判断当天已抽、可抽或仍需完成阶梯；`xt`（约 `223457`）读取记录时传 `{MedalID, PageSize:30}`。`PlayID` 只是上下文，非零抽奖资格，未输出其值。本次只调用资格读取，不读取含兑换码的中奖记录。

现有登录态两次独立只读 RPC 均返回 `code=0`：

- `GetBlindBoxLotteryInfo`：`HasDrawedToday=false`、`BlindBoxTicket.Cnt=0`，没有可用盲盒票。没有申请订单或抽奖。
- `GetTaskInfo({From:6, GroupKeyType:0, GroupKey:<当前歌手>})`：实际附加项为 `blind_task_extra_watch_ad`，标题“勋章盲盒-惊喜奖励”，`GotTimes=0`、`TotalTimes=1`、`Status=0`、`NeedReportCondition=0`。它不是遗漏的普通免费浏览奖励；公开代码进入真实 SDK 下载/活跃任务或广告路径。没有报告条件或改变任务进度。

因此盲盒未发现现成免费领取资格；本段只是补齐先前未调用的只读资格核验，不代表又完成了广告或新增奖励。

### 盲盒页的凭证来源与完成报告

该目标页并非只有一种广告，不能只搜索 `COMPLETE_WATCH` 字面值：本包没有该名字，而是直接比较事件数字。

| 分支 | 真实来源及前置门槛 | 后续条件报告 |
| --- | --- | --- |
| 奖励视频 | `mo`（约 `163000`）调用 `reqRewardAd`，记录 SDK 返回的 token；`showAwardAD`（约 `165300`）监听 event `5` 标记完成，等 event `3` 关闭时返回完成状态与该关闭事件 token。未达到完成事件时返回失败。 | `ye`（约 `203500`）仅在返回 `code=0` 时，将 `result.token` 交给阶梯报告；报告成功后才调用宿主 `receiveReward`。 |
| 图文/浏览广告 | `pn` 的 `loadAd` / `loadCacheAd`（约 `94074–100300`）从真实 SDK 返回 `adInfo.base.verify_str` 取 token。实际打开通过 `doClick`；新版本监听 `TMEAdJumpAction` 的真实回调，按返回 duration 与配置观看时长判断，默认 15 秒。旧版本的前端有宽松回调分支，但仍先依赖真实 SDK 广告加载/打开；不能用它生成凭证或跳过真实动作。 | `Ee`（约 `205100`）使用该广告 token 报告当前阶梯，同时调用 SDK 的 `reportAd(action=reward/reward_receive)`。 |
| 下载/活跃任务 | SDK 下载状态、真实跳转回调或奖励视频后备分支；token 来自实际广告/任务返回。 | 同一阶梯报告，下载分支额外附 `CustomExt.blind_box_ad_type=download`。本轮未操作下载、拉活或后备视频。 |

公共的 `fe`（约 `202000`）从当前服务器阶梯 `Conditions[0].Type` 取 `TaskType`，向 `CgiReportCondition` 提交 `{TaskType, Token, MedalID, GroupKeyType:0, GroupKey, CustomExt}`。这与歌手页只负责跳转的 handler 不同，也说明 `NeedReportCondition=0` 不代表目标页不报告。

这里的 `loadAd`、`loadCacheAd`、`reqRewardAd`、`showRewardAd`、`doClick`、`reportAd`、`receiveReward` 均继续进入本包 UniSDK 的 `send → window.UniSDKJSB.callHandler`（约 `73750–75100`），没有找到相同动作的公开 HTTP 后备传输。已核对的初始化协议只承载任务阶梯及实验配置，未显示上述真实广告 Token 的签发或交换路径；本轮没有请求广告以验证或创建任何广告交易，也没有用空 Token 探测条件报告。结论是：真实页面和只读初始化已接通，当前仍缺可独立执行的纯 HTTP 广告/凭证链，任务进度未因本次研究增加。

## 2. 优量汇 H5 SDK 的新增核对

优量汇官方文档确实公开 H5 SDK：

```text
https://qzs.gdtimg.com/union/res/union_sdk/page/h5_sdk/i.js
```

本次返回 1,314,089 字节。它同时包含不同年代、不同广告形态的实现，不能仅搜索到网络地址就判定奖励链已接通。

- 公开网络代码可见 `mi.gdt.qq.com/gdt_mview.fcg`、`server_bidding2` 以及 `v.gdt.qq.com` / `vr.gdt.qq.com/gdt_stats.fcg`。本次仅静态阅读这些字符串，没有调用这些端点。
- 当前导出的激励构造方法是 `TencentGDT.NATIVE.rewardVideoAd`。其注册、加载和展示仍调用 `window.unjs.project.rewardVideo` 下的 `registerRewardVideoAD`、`loadRewardVideoAD`、`showRewardVideoAD`。
- 随后读取它实际引用的 `unjs/un.js`，上述三项继续委托 `g.initMessage(...)`；Android 路由名为 `h5RewardVideo`，iOS 为 `rewardVideo`。这是宿主消息路径，没有发现同名 HTTP 后备分支。
- 新代码中 `REWARDED` 只有两处枚举定义；`event_onReward` 出现在通用渲染事件定义/路由中。这些符号本身没有提供对外可调用的奖励生命周期或 QQ 完成 Token。
- 部分网页请求分支仍向宿主发送 `getadtoken` 消息。其他分支含通用风控代码；未尝试生成、替换或绕过其设备凭证，也未把此类请求 token 当作观看完成证明。

因此，这份文件能帮助区分普通网页广告、模板视频统计与宿主激励广告，但没有提供 `reqRewardAd → 实际 HTTP 播放 → QQ 完成凭证` 的可执行链。

## 3. 交叉核对现行帮助入口与旧文档

旧官方 `/doc/web/rewarded` 页面标注 2019-04-01，描述 H5 激励必须在接入 Native SDK 的 WebView 中运行。旧站总指引又明确提示停止维护并跳往 `ylh.qq.com`，所以不能只凭旧页面给全部 H5 广告下结论。

沿实际帮助页的 `resource/js/help.js` 找到公开文章读取 API：

```text
GET https://ylh.qq.com/helpcenter/post/get?post_id=10801
GET https://ylh.qq.com/helpcenter/post/get?post_id=10800
GET https://ylh.qq.com/helpcenter/post/get?post_id=10251
GET https://ylh.qq.com/helpcenter/catalog/helper
```

本次文章 10801《H5 SDK接入指引》列出 banner、插屏、模板广告，以及媒体/域名审核前提，没有列出激励完成凭证或 HTTP 领奖 API。文章 10800 的最后一条可见版本记录为 2022-08-04，提到浏览器支持扩大；这不是 QQ 音乐激励任务已支持普通 HTTP 客户端的证据。公开目录中 H5 的“激励广告”分类没有返回可读文章条目。文章 10251 的 `gdt_mview.fcg` 说明针对网页广告返回及域名校验，没有描述奖励交易签发。

## 4. 服务端激励验证不是用户端领奖接口

另读取官方 Android/iOS 激励说明文章 10054、10149。两篇都将播放完成、激励有效回调与可选的服务端验证分开描述。服务端验证流程是：广告达到奖励条件后，广告平台向媒体方在开发者平台登记的回调 URL 发 GET，携带广告位、应用、完成交易、用户透传值及平台签名；媒体服务器核对后决定发奖。

该能力需要媒体方配置及真实广告交易，不能由 QQ 音乐终端 Cookie 直接替代。本次未获得 QQ 的媒体端验证配置，也没有证据表明优量汇交易 ID 可直接用作 QQ `COMPLETE_WATCH` 的 `Token`。没有调用文档中的示例回调 URL，没有构造或计算验证签名。

## 5. 后续可执行工作的准确前提

本轮又独立核对了 `mp_reward_light` 实际跳转的“音乐推免费点亮”，不再将它直接归入歌手页常规激励分支。它有独立的 mpproxy HTTP 业务接口，但参与请求仍使用真实 SDK 广告完成/关闭事件的 token 作为 `verify_str`；没有发现 HTTP 凭证签发后备，也没有发送账户参与、领奖或广告交易。详见 [音乐推广告链后续记录](http_ad_mpproxy_followup.md)。

要接入纯 HTTP，仍需找到 QQ 当前任务广告位实际采用的、允许终端使用的 HTTP 激励协议，同时明确：真实广告会话如何建立、实际素材与必要挑战如何获得、哪些事件可由真实消费测量、以及服务端如何签发与本任务绑定的完成凭证。该凭证还必须能经服务端任务回读证明到账。

现有普通 H5 广告拉取/视频统计地址不满足这些前提。下载广告文件、仅等待、发送模板视频统计、替换为其他媒体广告位，均不能补齐实际激励完成证据。当前没有可交给主流程直接执行的 HTTP 奖励请求链；保留未知状态，比重复尝试已确认只有宿主桥的入口更准确。

## 来源与读取完整性

以下均为本次无账号凭据 HTTP GET 的官方公共来源，哈希为本次原始响应体 SHA256。帮助中心 JSON 响应含公开文章元数据，后续可能变化。

| 来源 | SHA256 |
| --- | --- |
| `https://y.qq.com/n3/medal_collection/pages/medal_collection_v3/detail.html` | `6abfe57f8d544096bc13c7a232c658d8cc8352cf30e8237062edf973c8528f70` |
| `https://i2.y.qq.com/n3/medal_collection/pages/medal_collection_v3/star_detail.html` | `75f7dd92a58a65a14f890d9f52924e62e0650d4e5f18936e67b7eed5fff02e5f` |
| `https://y.qq.com/n3/medal_collection/pages/medal_collection_v3/star_detail.html` | `42421133e64182ad380c1655176ec0c2199abe9e4ad5b7246ed0644ef309f037` |
| `https://y.qq.com/n3/medal_collection/pages/medal_collection_v3/star_detail.723eafafb400ec2d225d.bundle.js?max_age=6048000` | `0e98d05e6c1115616328a8e27b69ae941031052dd6dada9998c295bc4d5655ec` |
| `https://y.qq.com/m/client/medal_blind_box/index.html` | `671fcbd58d905ad9ab30456e9cda4eb4318bdf8702ba19ed61b8cab9c44328a4` |
| `https://y.qq.com/m/client/medal_blind_box/index.7aee761d1.js?max_age=604800` | `7d0c19bc1ba421faca2640d5f86aa9e20510314a3e383ba926ff152488f9d55a` |
| `https://y.qq.com/tmead/h5/unisdk/h5unisdk-1.4.js` | `7a9a22f58657de12a0620be0a1a23fbe0366938dcc5bcf901c27244488efa6dd` |
| `https://qzs.gdtimg.com/union/res/union_sdk/page/h5_sdk/i.js` | `ec09e25184cbfd503d989c9b0c5a9522f8429a3ee7d9cf0bd1e3338058eba6b4` |
| `https://qzs.gdtimg.com/union/res/union_sdk/page/unjs/un.js` | `579ae3078bc7f59d729bbb3488fa28d080954992347223615105c171d44411e0` |
| `https://developers.adnet.qq.com/doc/web/rewarded`（旧文档） | `48f32d7d3e87261999142142cff25854975cbcb5ac68947fbbeb9cb1ccd852ea` |
| `https://ylh.qq.com/helpcenter/post/get?post_id=10801` | `97be84afd02f1c4e2eae57b5ee3b8d8f7306beace99c1f34ef4da2290f114c12` |
| `https://ylh.qq.com/helpcenter/post/get?post_id=10800` | `83e701575a470f770e8e20252b49cf8fb7ea55058cb0735d8a9f227d8878734d` |
| `https://ylh.qq.com/helpcenter/post/get?post_id=10251` | `3c076afb3cac87988b5bf0fbdbd4392125ea09a7cbd1e58ad05929a03c16e669` |
| `https://ylh.qq.com/helpcenter/post/get?post_id=10054` | `ad4302250f65af8118147860afb535ef128c3d66faa26082ac2e96f844a35718` |
| `https://ylh.qq.com/helpcenter/post/get?post_id=10149` | `8e81218ad043eac53e914fe06733726c6c4f6af0b6c371b618d288efe18acc4a` |
