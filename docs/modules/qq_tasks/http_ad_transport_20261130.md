# QQ 音乐广告传输与完成凭证复核（2026-11-30）

研究日期：2026-11-30，Asia/Shanghai。承接 [广告入口与 SDK 研究](http_ad_followup.md) 和 [音乐推 HTTP 对照](http_ad_mpproxy_followup.md)。本轮只读取官方公共脚本、官方帮助文章和当前已选勋章的只读业务状态；没有桌面、浏览器 UI 或模拟器操作，没有广告请求、曝光、播放/关闭事件、任务条件上报、参与、抽奖或领奖写入。

## 结论与实际进展

同日后续已改从官方 Android 21.0.0.8 安装包追踪原生实现，详见 [原生广告链增量记录](http_ad_native_20261130.md)。MAD 分支的加载和奖励回调均读取广告对象中的 verify_str，不能再先验认定完成时必有另一种 token 签发；奖励触发另有播放器进度门槛，请求构造另有 JNI CID 依赖。下文保留当时的公共 H5/HTTP 研究范围和结果；广告到账仍未验证成功。

**广告完成尚未验证成功。** 本轮补齐积分中心两套原生广告实现、“好礼 N 选 1”的既有领取资格、盲盒查询服务模块，以及优量汇 JS/API 能力和 Media API 管理接口的边界。没有找到能为当前 QQ 音乐奖励任务取得真实广告完成凭证、再由服务器进度确认到账的完整纯 HTTP 链。没有把广告加入自动执行白名单。

当前保存登录有效；一次错误服务模块的查询被通用错误处理显示为“Cookie 已失效”，按官方模块修正后读取成功。它不构成要求重新登录的证据。平台公开列有 JS/API 激励广告能力，也不能因此推断已找到 QQ 音乐用户侧的可用协议。

## 1. 当前任务与领取资格：只读结果

范围仍为已选封茗囧菌勋章 974436；不扩展其他艺人，不消耗此前已取得的游戏或抽卡奖励。当前任务列表共 35 项、完成 9 项。下表均为服务器读取值，五项任务的 Status 和 NeedReportCondition 均为 0。

| TaskType | 页面标题 | 当前次数 |
| --- | --- | --- |
| watch_ads_new | 看视频得大额乐迷值✨ | 0/1 |
| watch_ads | 看视频得乐迷值✨ | 0/8 |
| watch_ads_spbox_singer | 福利任务得乐迷值 | 0/8 |
| watch_ads_blind_box_singer | 看视频，开乐迷值盲盒 | 0/1 |
| mp_reward_light | 看视频助力TA推广歌曲(独唱) | 0/2 |

NeedReportCondition=0 不等于目标页面无需广告证明；具体目标页仍有各自的 SDK 完成与报告流程，见既有广告研究。

新增和补核的只读结果：

| 模块 / 方法 | 官方参数形状 | 已确认结果 |
| --- | --- | --- |
| music.medalHall.MedalTaskSrv / GetLadderTaskInfo | MedalID、From=3、GroupKeyType=0、GroupKey=入口实际歌手 | code=0、Ret=0，初始化可读；没有据此推断广告已完成 |
| music.medalLotteryMachine.MedalLotteryMachineSrv / GetBlindBoxLotteryInfo | MedalID | code=0；HasDrawedToday=false；BlindBoxTicket.Cnt=0 |
| music.medalHall.MedalExtraTaskSrv / GetWatchAdPickOneModule | MedalID、QryRemain=false | code=0；Status=1；IsShow=true；主任务 AchievedTimes=0、TotalTimes=4、Status=0；Rewards 共 6 种 |
| music.medalHall.MedalTaskSrv / GetTaskInfo | From=7、GroupKeyType=1、GroupKey=当前勋章 | code=0；npickone_task_extra_watch_ad；GotTimes=0、AchievedTimes=0、TotalTimes=1、Status=0、NeedReportCondition=0 |

“好礼 N 选 1”模块的 Status 枚举为 1 未完成、2 待领取、3 已领取；不要将它与内层 WatchAdTask.Status 混用。六种 Rewards 是可选配置，不是六份待领取奖励。当前主任务 0/4、额外广告 0/1，未发现可直接领取的资格。盲盒票数为 0，也没有申请订单或抽奖。

盲盒资格查询最初误用了 MedalTaskSrv；正确服务是 MedalLotteryMachineSrv。纠正后同一保存会话成功，另一次 GetDailySignInTask 也返回 code=0、HasSignIn=1。本轮没有修改全局认证错误映射，不能把未知服务或请求错误统一解释为 Cookie 失效，也不能为绕开错误而放宽认证检查。

本记录仅保留任务枚举、非账号勋章编号和脱敏状态；不保留 Cookie、账号、真实歌手上下文参数、完整认证地址、完整响应或广告凭证。

## 2. 积分中心：HTTP 发奖接口的上游仍是宿主广告

当前 points_center 主包存在多套宿主适配，不能仅以 UniSDK 一个名字概括：

- 新 hook 约字符 265902 使用 reqRewardAd；约 268000 的回调处理真实完成事件 5 和关闭事件 3，广告状态及 token 来自 SDK 返回。该 hook 的兼容分支还会使用 loadRewardAD 等宿主方法，没有发现 HTTP 广告后备。
- 旧 RewardAdHandler._show 约 281000 调用 client.open("ui", "showRewardAD")；不在 QQ 音乐宿主时返回 code=-2，没有改用网页 HTTP 激励播放。
- “观看视频得抽奖次数”约 957552 先等待 showAD 成功，再调用 AutoAward。AutoAward 的 HTTP 包装存在，不代表其广告前置条件已完成，不能单独调用来试领。

公共 music-react 依赖也未提供另一套激励广告传输。上述位置只用于定位本次固定版本，不是可固定切片调用的运行时 API。

## 3. 好礼 N 选 1：下载选项没有消除凭证要求

歌手生产包约 603332 是 GetWatchAdPickOneModule 包装，约 999820 为真实消费者，读取参数含 QryRemain=false；额外任务读取使用 From=7、GroupKeyType=1。本轮只执行这些读取。

约 439000–442000 的任务组件提供奖励视频与下载/活跃分支：

- 奖励视频继续调用 reqRewardAd、showRewardAd，依赖真实 SDK 完成/关闭事件及其 token。
- 下载分支从 loadAd 返回的广告对象取得 base.verify_str，再结合 getApkInfo 和 IMAGE_AD_JUMP_EVENT 检查安装/打开状态；失败会退回奖励视频。选项存在不等于可以仅访问页面完成。
- 主报告约 1004051、额外广告报告约 1001025 均明确拒绝缺失 token，随后才可能进入 CgiReportCondition。没有以空值、其他广告位 token、随机值或已有请求 token 探测报告接口。

因此只读资格模块已接通，但没有发现“选六种奖励之一即可领”或“加载广告即完成”的免费入口。

## 4. 小游戏共用 SDK：预加载、完成与领取通知是不同动作

对已缓存的官方 Gift SDK 作补核：默认 Web 广告对象约 545110–545841 的 loadImageAd、loadVideoAd 等调用会抛出“未实现”；QQ 特定适配才覆盖这些方法。

约 583600 的 loadVideoAd 走 reqRewardAd，可能返回 duration/ecpm 等广告信息；它是预加载结果。约 584600 的 showVideoAd 走 showRewardAd，并等待真实事件 5、事件 3 及 token。约 593086 的 videoAdRewardReceiveReport 又调用 receiveReward bridge，未形成新的 HTTP 凭证兑换。rewardPass 只是既有值的透传，没有作为可构造的完成证明使用。

没有执行这些 SDK、注入宿主桥、调用本机 QQ 接口或生成事件。SDK 文件版本与哈希见音乐推记录第 4 节。

## 5. 官方 JS/API 能力与 Media API 管理面必须分开

本轮匿名读取优量汇当前公开帮助 JSON。官方文章 10890《不同接入方式场景下支持的营销样式》明确把 SDK/JS/API/RTB 列为激励营销接入方式，并列有激励视频、激励浏览。因此不能声称“平台不存在 JS/API 激励广告”。

但本轮找到的另一组 Media API 文档属于开发者管理面：

- 10834《接入指引》的范围包含媒体管理、广告位管理及报表；需申请授权与密钥，联调后另申请正式环境密钥。
- 10838《通用模块》规定 Media API 通过 Header token 做权限控制，开发者身份和平台密钥参与其授权；QQ 音乐用户 Cookie 不能替代此授权。本轮没有调用鉴权接口，也没有使用文档中的测试账号或密钥。
- 10840《广告位模块》的 placement/add 要求 member_id、app_id、ad_pull_mode 等开发者配置；H5 媒体激励需运营开通白名单。custom_reward_content 的 JS/SDK 激励场景也注明白名单。
- 该管理文档中的 need_server_verify 明确仅适用于 SDK 激励场景；transfer_url 是媒体的服务端验证回调配置，不是 QQ 音乐用户的领凭证接口。

上述授权要求只适用于相应管理 API，不能扩大解释为全部广告运行时 API 都采用同一种鉴权。管理面可创建广告位、平台存在 JS/API 激励能力、平台可向媒体回调验证，均没有单独给出当前 QQ 音乐任务所需的完成 token 签发链。

## 6. 纠正音乐推的旧摘要

README 先前只概括了用户历史查询返回 200003，遗漏了已经完成的控制对照。既有记录第 6 节已确认：

1. urllib 的 data=b"" 自动附带表单 Content-Type 时，外层 ret_code=200003。
2. 保持同一会话和其余请求头，仅按官方 XHR 改为 data=None、method="POST"，不设 Content-Type，外层与内层 ret_code 均为 0，has_free_light_record=true。
3. 源码确认的推荐歌曲、活动、单曲用户 getter 也读取成功；仍没有广告、参与或领奖写入。

该对照支持请求构造差异的解释，不能给 200003 定义通用语义，也不能解释为重新登录后恢复。它证明现有 HTTP 会话能读取音乐推广业务状态，不能证明当日可领奖、广告已完成或任务已到账。本轮只纠正摘要，没有重放上述请求。

## 7. 来源完整性与后续推进门槛

下列公共文件在本轮重新 GET 后，与 2026-11-29 版本相同；不重复把相同桥接代码当作新协议。哈希按原始响应字节计算。

| 文件 | 字节数 | SHA256 |
| --- | ---: | --- |
| points_center/index.ba5f670626dedb993e2e.bundle.js | 1064817 | 6cd00cc1e57d63612f5451ab82b2d3853b34eed9edd09543e0655042aa426862 |
| lyrics_card_blind_box/index.04bdae6df.js | 171298 | 2f36bda2d6753393f987b4d0bc506bfae09fbbfbf7220d723024c4ffc03a22e3 |
| star_detail.723eafafb400ec2d225d.bundle.js | 1120921 | 0e98d05e6c1115616328a8e27b69ae941031052dd6dada9998c295bc4d5655ec |
| h5unisdk-1.4.js | 29440 | 7a9a22f58657de12a0620be0a1a23fbe0366938dcc5bcf901c27244488efa6dd |

官方帮助原文入口均为 https://ylh.qq.com/helpcenter/post/get?post_id= 后接文章编号。以下缓存已独立读回校验，不将原文中的公开测试凭据复制进仓库。

| 文章编号与标题 | 原始字节数 | SHA256 |
| --- | ---: | --- |
| 10834 接入指引 | 4088 | c8a5d666e009c23ff41b9181a207cd3fae8ac6ce02f10587351e720510917d7c |
| 10838 通用模块 | 5956 | 7d12f48c307cfbeb20189d04f79870b6c3f177a1a0c302e5582e8c697fe3b42f |
| 10840 广告位模块 | 38132 | e1d62171a376614e437244ec0df6644daa3430f9c56ffa0d60e14dd0763cd6b9 |
| 10890 不同接入方式场景下支持的营销样式 | 13580 | f6368b855f4b4a3174d0b45fcb66d1b2f322e6cfffac9f58ab773f3de0169690 |

继续推进所缺的是当前 QQ 音乐广告位适用的合法终端传输：建立真实广告会话、真实消费及必要校验、签发与任务绑定的完成凭证，并在单次业务提交后用独立服务器状态确认到账。已找到下游报告和领取地址，不能代替缺失的上游证据。

本轮没有修改执行源码，没有新跑源代码单测；既有免费任务实测和测试结果仍以其原记录为准。本轮验证范围为公共源码、只读服务器状态及文档读回，不声称新增广告完成数或奖励。

## 8. 同日继续研究：竞价、快应用与另一套广告任务元数据

本节为上一轮记录后的增量研究。没有重放旧账号读取或广告交易；仅新增一次由官方消费者确认的 GetAdTask 任务元数据读取。其他新增内容来自公开文档与本地公共源码缓存，没有账号或广告写入。

### 8.1 独立广告任务查询已读通，但当前项尚未解锁

积分中心包约字符 251340 的页面签到查询，另调用：

- module：music.activeCenter.TaskSecondPageSvr
- method：GetAdTask
- param：scenesID=2（数值）
- comm.mesh_devops：DevopsBase

本次复用保存会话，只提交一次该只读查询，无重试。RPC code=0，data 为对象，vtask 为长度 1 的列表；仅保留脱敏数值 Ttype=172、Tstatus=0、TaskRuleValue=1。没有输出任务 ID、标题、按钮链接、账号或完整响应。响应中未发现 retCode/RetCode/ret_code 字段，不添加缺省业务成功码。

同包约 327200 的通用任务按钮消费者将 Tstatus=0 显示为“未解锁”，2 才是“待领取”。这次返回不是既有待领奖励，也不证明满足广告观看条件；Ttype=172 的具体完成动作尚无已确认专属消费者，不能凭类型数字推导执行方法。没有为解锁而签到、提交条件或试领。

另两条容易被名字误导的线索只做静态检查，没有请求：

- GetAdIDs（约 245847）所得 AdsOfKey 在约 969896 的消费者只选取 IOSAdID/AndroidAdID 广告位配置，没有取得广告会话或完成凭证的步骤。
- ClickAdCheck（约 330635）出现在真实 showAD / 图文广告点击流程中；约 857000–861350 的弹层先展示/点击广告，随后才报告任务。带 Check 的方法名不能证明无副作用或适合只读探测，本轮未调用。

### 8.2 S2S 的 HTTP 竞价链没有替代 SDK 展示和完成链

新增官方文章 10898《服务端实时竞价（S2S）》确有 OpenRTB HTTP 协议，但它的前置、产物和后续用途均明确：

- data.content 约字符 938 的 STEP1 要求流量方 App 先通过 SDK 取得 buyerId 和 SDKInfo；约 5457/5663 的 buyer_id/sdk_info 字段也说明 SDK 来源。
- 约 1064 的 STEP3 返回竞价信息和供 SDK 渲染广告的 token；约 1153 的 STEP5 再把该值交给 SDK 展示广告。
- 第 2.3 节约 10152 仍是“调用腾讯营销联盟SDK展示广告接口”。6552《接入方式》和 10897《客户端实时竞价（C2S）》同样明确 SDK 接入背景。

这里的竞价/渲染 token 不是文档所称的观看完成凭证，文档没有给出它与 QQ 音乐 COMPLETE_WATCH token 的绑定或互换关系。不能把竞价成功、可渲染或广告回包当作任务完成。本轮没有请求竞价、广告素材、SDKInfo 或曝光，也没有获取或构造 buyerId。

### 8.3 快应用的 JS 激励 API 依赖快应用引擎

新增官方文章 10503《激励广告》约 482/1410 确有 createRewardVideoAd 和 onReward；但配套 10501《配置及初始化说明》约 119 讨论不同厂商的快应用引擎，约 654/896 明确 system.device、system.webview 等权限。它是快应用 SDK 场景，不能因为 API 使用 JavaScript 就解释为普通网页或 Python HTTP 协议。

本轮没有运行 Demo、安装快应用或执行 SDK。这五篇文档均未提供 QQ 音乐、COMPLETE_WATCH、verify_str 或 CgiReportCondition 的关联说明；此结论只针对已读文档，不推断平台没有其他运行时协议。

### 8.4 没有把解析函数、上报响应当作只读凭证兑换

在已有 Gift SDK 中补核了四个名称容易误判的分支：

| 名称与本次字符定位 | 实际行为 | 不能推导的能力 |
| --- | --- | --- |
| getPosIdFromAdToken helper 约 579816 | 仅对既有字符串 split 取广告位，异常返回空串 | 不是验签、有效期或任务完成校验 |
| replay.getRewardParams 属性访问约 592717 | 逗号表达式只读成员，没有调用 | 没有发现 HTTP 凭证兑换实现 |
| downloadAdRewardReceiveReport 约 592779 | reportAd(action=reward_receive, isDownloadTask=1, need_request_res=1) | 要求响应不等于只读；仍是奖励接收上报，未调用 |
| videoAdRewardReceiveReport 约 593086 | invoke(receiveReward, {posId, rewardSourceID}) | 没有把 token 交给 HTTP 接口兑换；仍走宿主通知 |

歌手包中 receiveReward 的四处业务消费者也位于成功完成/报告之后。现有消费者未显示可由终端调用的只读凭证校验或兑换入口，不能因此猜测 URL 探测。

请求阶段 token、base.verify_str、完成/关闭事件 token、rewardPass 和事后奖励通知处于不同阶段；源码没有证明它们真实值必然不同，也没有证明它们可以互换。本轮没有尝试复用或交换任何值。

### 8.5 图文缓存、宿主门槛与实际动态依赖已补核

盲盒包约 77800–79400 的单一 SDK 实例在构造时固定创建 jsbridge。loadAd(cacheCompare) 查询 hybridCacheEnable 后，只选择 cachePreload、loadCacheAd 或 loadAdInternal；广告对象来自 getAdInfo 或 cacheGet，没有换成另一套普通网页网络适配。约 94000 的业务 hook 明确要求 browser.music 及最低宿主版本，不满足即 code=-1；其后取得 base.verify_str 的各处均是 SDK 返回字段透传。

另查歌手包的 Hel/UMD 动态加载器：createSdkLoader 的实际消费者只有约 632474 的 qmfe-lib-pay-ark-musicvip、约 638691 的 tme-pay-qqmusic/TMEPayQmSdk，均为支付模块；两处 webpack n.e(0) 约 87251、88178 均调用 generateImage 生成海报。盲盒包只有 chunk loader 定义，没有调用；全局 TMEunisdk 空对象占位也未加载网页激励实现。这些实际依赖没有引出新的广告 SDK 地址，不需要运行支付模块或海报代码来验证。

额外查看 2026-11-29 缓存的两份金币广告页面：ad_gift.js（615048 字节，SHA256 e067d57860e7b52a91c91f1c130a9227cff32416add86465d02e4eb2969671d7）、ad_gift_cycle.js（929616 字节，SHA256 5c76a1b7c6e7766e7af2684960f8427de901dc73bd6b5ece26cb85e35d04374f）。它们同样检查宿主和版本；实际动态 chunk 用于 PAG 动画性能上报，qmfe-sdk-cgi 入口等待 reportCgi，没有看到广告对象适配器。本轮仅分析旧缓存，不声称今天重新确认这两页的线上版本。

因此，本次已覆盖所查任务页面的图文加载、缓存选择、宿主门槛、全局对象占位和实际动态依赖，仍未找到普通网页 HTTP 的完成凭证链；不能把尚未加载的任意 chunk 想象为可用后备实现。

### 8.6 新增公开文档的读取完整性

入口仍为优量汇官方 helpcenter/post/get?post_id= 对应编号。只读取下列 5 篇新文章；原始缓存均已独立读回核对，未把测试凭据复制到仓库。

| 编号 / 主题 | 原始字节数 | SHA256 |
| --- | ---: | --- |
| 10898 / S2S 竞价 | 18980 | ef35ddea46eb7f1824d5ed7f83613f9e312b093acb4904d1c7896e45de0e78f8 |
| 10503 / 快应用激励广告 | 5359 | 718e72eba88369712747a970218b90bc5b29969c1d02b8dd5aaf1b461fef922e |
| 10501 / 快应用配置及初始化 | 2832 | dc2443b443fed51a032ccf279b6ecafd7c004684ef7431ae26dcdcab693b97f8 |
| 6552 / 竞价接入方式 | 1307 | d3e711b0108a9b38b5cfc976dbe3fd3e036032aebdaa462fe2e2cb185ecf6dc1 |
| 10897 / C2S 竞价 | 7303 | cf1525bb21afa8bff1c955629387e2a4d2d969c79dc3c13c863cab3a167ea314 |

本轮增量没有新增广告完成数、广告奖励或执行器。进一步缩小了三个误区：广告任务配置不是广告会话、竞价渲染 token 不是已证实的 QQ 任务完成凭证、快应用 JS 不是普通网页传输。当前仍缺适用于 QQ 音乐所选任务的真实完成凭证 HTTP 签发链。
