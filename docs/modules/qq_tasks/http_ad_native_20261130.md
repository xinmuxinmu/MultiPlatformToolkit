# QQ 音乐官方 Android 广告链静态追踪（2026-11-30）

研究日期：2026-11-30，Asia/Shanghai。承接 [广告传输复核](http_ad_transport_20261130.md)。本轮从官网公开分发的 Android 安装包追踪原生默认方法体，没有安装、执行或注入 APK，没有操作桌面、浏览器 UI、模拟器或本机 QQ 音乐数据，也没有广告、账号或任务写入。

**广告自动执行仍未验证到账，本轮新增广告奖励为 0。** 新进展是闭合了 H5 广告桥、广告响应解析、MAD 适配器的 verify_str 来源和播放器进度奖励门槛；请求构造另定位到 JNI createCid。此前“还缺另一种播放完成后签发的 token”的笼统解释需要修正，不能再用它概括当前缺口。

后续已完成[单次匿名广告加载实测](http_ad_load_attempt_20261130.md)：HTTP 200，JSON 返回空广告位列表，未取得广告或已知模型路径下的 verify_str。该实测未完成广告任务；以下内容保留为此前的静态证据。

随后发现首次试填混淆了页面 posId 与配置 placementId，已按 APK 内置默认 MAD 映射修正为 ad_channel_id=302157 并完成[第二次加载实测](http_ad_position_mapping_20261130.md)。本次 ret 与 msg 均为 null、广告列表为空，仍未完成任务。

同日 14:20:48 又在核实 UTF-8 直接传输后，补入公共 appid、channel_version 和真实毫秒 time，完成[第三次加载实测](http_ad_protocol_fields_20261130.md)。结果仍为 HTTP 200、ret:null、空广告列表，没有完成凭证或新增奖励。

同日 14:42:36 已[读通一次匿名远程广告位配置](http_ad_remote_config_20261130.md)：retCode=0，368 项中目标 pid 唯一对应 channelId=302157，与内置映射一致。本次没有重复广告加载，广告任务仍未验证到账。

## 1. 工件来源和验证范围

匿名读取 QQ 音乐官网 m/download/index.html，再读取该页引用的 download/download.js?max_age=600。JSONP 仅用 JSONDecoder 解析，没有执行脚本；选择 Android Phone 的 ID=4、Ftype=4 项，经其 Flink1 官方 HTTPS 跳转下载，最终域为 dldir.y.qq.com。

| 项目 | 已读回结果 |
| --- | --- |
| APK 字节数 | 214572260 |
| APK SHA256 | b7df7cfc07ee874b1568e32d65bdefeb972d86bb9fa418bfd475ac5cb01a2ba4 |
| 二进制 Manifest package | com.tencent.qqmusic |
| Manifest versionName / versionCode | 21.0.0.8 / 7708 |
| DEX 数量 | 27 |
| ZIP 成员数 | 21717 |

版本来自二进制 AndroidManifest.xml，不按下载文件名推断。SHA256 用于本轮工件复核，不等同于 APK 签名认证或证明用户已安装此版本。

本轮工具读取 DEX 的声明表、class_data、code_item 和字段注解。指令按格式宽度顺序解码，显式跨过 packed-switch、sparse-switch、fill-array-data 的 payload；invoke 引用来自真实指令边界，不把原始字节或字符串出现当作调用。临时解码器的 5 项宽度/边界自检通过，目标方法结果均可 JSON 读回；未运行应用测试，因为没有修改执行源码。

以下方法编号均为各 DEX 局部 method_idx；PC 为方法体中的 16 位 code-unit 偏移，不是源码行号。所有结论限定为该安装包默认方法体。多处 SwordProxy 会在 isSupported 时提前返回；静态检查未确定现场是否启用替换分支。

## 2. H5 到原生广告桥已经闭合

缓存 unisdk.js 字符 3561 的 getAdInfo(t) 实际调用 send("reqAd", t)，因此原生处理器名称是 reqAd。字符 8350 起等待 window.UniSDKJSB，随后用 unisdkscheme://__BRIDGE_LOADED__ 握手。

| 原生位置 | 已核实行为 |
| --- | --- |
| classes9 p3/h 构造 60192，PC46/48 | 以 UniSDKJSBInterface 为名向 IWebViewBridgeProxy.addJavascriptInterface 注册对象 |
| classes9 p3/h.shouldOverrideUrlLoading 60199，PC53/62/83 | 检查握手 scheme 和消息，注入创建 window.UniSDKJSB 的脚本 |
| classes9 p3/b.a 60175，PC94/98/108 | 按消息 handlerName 取已注册处理器并调用 |
| classes9 TMEWebAD.initWebBridge 58099，PC67/69 | 把 reqAd 注册到 j0；经 58226 → 58170 → 58100，后者 PC82 调 j3/b.a 58435 |
| classes9 TMEWebAD.rewardAdBridge 58135 | 分别注册 reqRewardAd、showRewardAd、rewardEventCallBack、receiveReward 等处理器 |

classes3 的 business/ad/common/b0.addJavascriptInterface 7747 PC48 和 classes7 的 fragment/webview/callbacks/h$b 20953 PC45，最终均调用 com.tencent.smtt.sdk.WebView.addJavascriptInterface。这个桥不是另一个已发现的网页 HTTP 适配器。

## 3. verify_str 的网络响应来源已经闭合

classes9 q/a.a 60232 PC220 创建 k/i，PC237 调请求构造 58622。后者经 f1/b.a 54869 选择配置中的普通 JSON、PB 或压缩 PB 广告路径，再交 k/g.a 58609；其 PC316/326 进入 base/net 原生网络层。

JSON 响应的具体证据：

1. classes9 k/g$a.a 58601，code_off=6065948，PC430 取得响应体对象，PC435/438 取得响应字符串并保留在 v11。
2. PC449 加载 RspBody.class，PC451 调 r0/m.a(v11, class)。PC442 的 concat 仅用于日志，没有替换解析输入。
3. r0/m.a 60593 PC51 → 60590 PC55 → Gson.fromJson(String, Class)，响应回调 PC455 转为 RspBody，PC1312 调 onLoadSuccess。
4. 回调经预加载适配进入 classes23 MADRewardVideoAdAdapter.onPreloadSuccess 33456 PC75 → preHandleAd 33461。
5. preHandleAd PC57/112 取得位置列表和广告列表，PC536 调 handleSingleAdResult 33435；后者 PC52/86 调 BaseAdAdapter.setAdInfo。
6. classes23 MADRewardVideoAdAdapter.getVerifyContent 33431 PC86/92/98，经 getAdInfo → getBase → getVerifyStr 读取已有字段。另一 wrapper 分支也读取 AdInfo.base.getVerifyStr。

字段注解已直接读取：RspBody.rptMsgPosAdInfo 对应 rpt_msg_pos_ad_info，PosAdInfo.rptMsgAdInfo 对应 rpt_msg_ad_info，AdInfo.base 对应 base，BaseAdInfo.verifyStr 对应 verify_str。两层列表均有真实泛型注解。另有 PB 响应经 MADUtilsKt.convertToRspBody 构造相同模型的路径，没有强行命名尚未归因的混淆字段。

针对 verifyStr 的全部 27 DEX 目标字段/setter 引用扫描，在含相关引用的 DEX 检查 41557 个方法记录，指令解码零错误；只发现模型全参构造和 setter 的直接字段写入，没有找到静态 invoke setVerifyStr。这不覆盖 Gson 反射、JNI 或动态补丁，也不能证明字段不会随广告对象或时间变化。

## 4. 加载 token 和奖励事件的关系：修正旧假设

classes23 k3/a.onADLoad 36436 PC82 调 TMERewardVideoAD.getVerifyContent，随后经 l3/b 的 normal callback 返回 token；该 builder 的 classes9 方法 59073 PC164/167 写入 token 键和值。

同一原生 Web 回调类还存在：

| 方法 | 发送事件 | 取 token 的调用 |
| --- | ---: | --- |
| onVideoComplete，36448 | 2 | PC37 调 asset.getVerifyContent |
| onADClose，36434 | 3 | PC37 调 asset.getVerifyContent |
| onReward，36442 | 5 | PC76 调 asset.getVerifyContent |

三者最终调用 k3/a.a 36432；其输入 token 保留到 PC274/276 的 JSON token 字段，再经 PC308 的 rewardEventCallBack 发给 H5。缓存 star.js 字符 57728 的 COMPLETE_WATCH=5、CLOSE_WATCH=3；约 1081592 的真实消费者只在事件 5 路径将事件 token 送入对应勋章任务动作。

因此，已追到的 MAD 分支支持“这些 token 通过同一 getter 家族读取广告对象”，而不支持“必有另一个播放结束时才签发的 token”的先验判断。它也不证明不同时间返回值恒等、所有广告适配器都相同，或允许拿加载响应直接报告任务完成。request CID、rewardPass、其他梯度奖励 token 仍须按各自代码来源区分。

## 5. 奖励触发另受播放器进度和配置门槛约束

已核实一条真实播放器数据来源：classes10 z5/d.S 12980 PC26 调 z5/o.s 13296，后者 PC60/74 调 VideoView.getCurrentPosition；S 的 PC30 写当前位置字段 p，PC44 调 z5/o.A 13216；A 的 PC57 调奖励判断入口 13244，并在 PC162 分发 onProgressUpdate。

13244 PC55 所调的 b6/b.a 实现在 classes3 method 62791，code_off=6910564、301 code units。静态日志直接标注 currentPosition、switchReduceTime、hasCallOnReward、wallPaperEnable、levelRewardDuration、levelRewardTime、isExit：

- PC128–134 要求 hasCallOnReward 等于 Boolean.FALSE。
- PC136–171 检查模式、状态和两份非空且等长的配置列表。
- PC183–232 将传入当前位置与配置奖励时间比较，计算达到的等级。
- PC258–300 仅在达到最大等级，或退出分支允许且等级为正时，返回正等级；其余返回 0。

classes10 13244 PC59 只有在返回值大于 0 时才在 PC61 进入 z5/o.a(I) 13239。该判断链没有读取或生成 verify_str；13239 后续才进入 TMERewardEventListener.onReward$default。另有试玩、浏览及多广告模式，未将它们的条件合并成统一的“等待若干秒”。本轮没有闭合 S() 的调度来源，未将其称为已证明的计时器。

拿到加载 token 并不表示默认 SDK 方法体已经通过奖励门槛；视频播完的事件 2 也不能直接当作勋章使用的事件 5。没有构造当前位置、跳过门槛、调用回调或提交曝光/奖励报告来制造完成状态。

## 6. 请求构造中的 JNI CID 依赖

classes9 k/i.a 58622 PC3003 及 k/i.b 58623 PC1390 调 r0/i.a 60483；60483 PC82 进入 EncryptManager.a。classes23 的该方法 33758 在 PC147 调库加载器、PC217 调 native createCid 33765。createCid 有 ACC_NATIVE 标记且 code_off=0；库加载器 33762 PC34/36 通过 System.loadLibrary 加载公共库名 TMEMars，APK 内也有 lib/armeabi-v7a/libTMEMars.so。JSON 请求分支在 58623 PC1394 调 ReqBody.setCid；PB 分支在 58622 PC3026 把同一 helper 的返回字符串写入混淆请求字段 r1/q0.q。

这里只确认了正常请求构造中的原生 CID 生成依赖，没有分析 SO 算法，也没有据此宣称 CID 是硬件证明、服务器强制验签或观看完成凭证。同类中其他 native 方法不能仅凭存在就算进这条请求链。

## 7. 当前执行缺口与实际结果

本轮从“未知桥后实现”推进到广告响应模型和播放器奖励判断。剩余执行缺口是：在当前仅 HTTP、无需操控终端的范围内，建立合法广告请求上下文，真实履行广告会话的展示/消费和奖励条件，取得与该会话匹配的真实回调，再单次提交业务动作并独立确认任务进度。静态方法体不能代替这一步验证，也不证明平台不存在其他合法接入方式。

仓库当前 core.py 的广告任务仍为 manual；report_task 只实现浏览条件，没有原生广告桥或 token 生命周期模型。没有添加占位广告执行器、空 token 或自动能力标记，没有重跑旧账号动作，也没有新增广告完成数或奖励。本轮应用源码和配置均未修改。

## 8. 本地复核产物

临时目录：C:/Users/xinmu/AppData/Local/Temp/qq_ad_native_static_20261130。没有把 APK、账号数据或凭证值加入仓库。

| 证据文件 | SHA256 |
| --- | --- |
| ad_model_field_annotations.json | 0b67704df17955cef18660089dfae6c67f35feecc830c4de4248299beeccd721 |
| ad_model_response_callback_refs_no_literals.json | 89212f48a2fcbf79cdefe6a66f133f279bdf586ed484d7ca059865c843cf77a1 |
| adinfo_adapter_flow_no_literals.json | d868eaafa0353ab69221dea16db5dc86e2e8644ae68f986dcc31a56e712de4c1 |
| verify_getter_refs_no_literals.json | 75441a70791ef63b4a002efe7679e02d7dcb32caefe5a034828f2ab31d83a252 |
| verify_str_write_xrefs_no_literals.json | c8dcd4d318e5041b2d5fc1731411669ab7ca86879e927efdc051904c8eb7dc19 |
| native_bridge_p3_trace.json | f2a7539e59ccfc1ad3ad17a8bb63517061a20f24a2bff312c5c47fdb6c5b93e1 |
| web_reward_callbacks.json | d209c814890b215143bb0c3d6487ccb3812656e2384f7413cf28d9009d8cf887 |
| web_reply_builder.json | fd2c166f90d083526fbadf6bae5bb9d7c305147f91f302f83296863e748a2138 |
| request_cid_jni_chain_no_literals.json | 9e9ff44de03ec29d02bcd175ff349f23ed236dad0ac64715423d0b77a3142e1a |

奖励门槛另见 reward_gate_function_trace.json、reward_gate_argument_sources.json、reward_progress_sources.json、reward_gate_trigger_sources.json；指令工具为 dex_decl_index.py 和 dex_trace.py。上述报告是静态证据，不是广告执行或到账测试。
