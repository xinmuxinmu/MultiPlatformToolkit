# QQ 音乐广告位映射修正与第二次加载实测

日期：2026-11-30，Asia/Shanghai。更正实测时间为 13:48:32。本轮从公开 APK 的内置默认配置发现首次请求的 ID 映射错误，修正后实际发送 1 次匿名加载请求，没有重试。

**本轮修正了参数映射，但没有取得广告或完成广告任务。第二次返回 HTTP 200、ret:null、msg:null、空广告列表，无 verify_str。**

## 1. 首次请求的错误与真实默认映射

[首次实测](http_ad_load_attempt_20261130.md) 将页面广告位 30215701 直接写入底层 msg_ad_req_info.ad_channel_id。这一步错误：前端 posId 与底层 placementId 是独立字段，不能因都是广告 ID 就直接等同。

公开 H5 的 star.js 约字符 1067694 把页面 ID 放进 reqRewardAd 的 posId。底层 JSON builder 的 classes9 k/i.b #58623 PC854–863 读取的却是 AdNetworkEntry.getPlacementId，转 Long 后传入 MADAdReqInfo；对应序列化字段为 ad_channel_id。

本轮直接读取同一官方 APK 的两个公开资源：

| 内置资源位置 | 已核对配置 |
| --- | --- |
| assets/tme_ad_strategy_default.json → flowStrategies[30215701] | posId=30215701，isValid=true |
| 上述配置的 MAD 项 | enable=true，placementId=302157，priority=50 |
| 上述配置的 AMS 项 | enable=false；未使用此广告网络的 placementId |
| assets/tme_ad_pos_config_default.json → config[276] | id=30215701，pid=30215701，channelId=302157，requestAd=true，requestAdByPb=0 |

因此，本次依据**内置默认配置**使用 ad_channel_id=302157。该配置来自 APK，不代表已经读取或确认当前账号、设备或运行时远程策略。没有将首次错误 ID 的空结果描述为正确广告位加载失败。

资源哈希：

- tme_ad_strategy_default.json：a50cd9a9a1a1c405d67e7d928faf833841ff6d1410ddcd6531329ecb9e6d4dfb。
- tme_ad_pos_config_default.json：d3126d6d602e431d190a0de1771c230ff3d5ae8dc9d585e987f5ae0d3dafe645。

公开字段提取与原资源哈希保存在[默认映射证据](http_ad_default_mapping_20261130.json)。APK 本体及版本核对见[原生静态追踪](http_ad_native_20261130.md)。

## 2. 更正后的真实请求与结果

请求仍发往静态默认 HTTPS 主机 tmead.y.qq.com，路径 /maproxy/getAd；POST，Content-Type 为 application/json; charset=utf-8，诚实标识为 MultiPlatformToolkit/anonymous-ad-load-diagnostic。

    {"msg_ad_req_info":{"ad_channel_id":302157}}

与首次相比，请求体只改正频道 ID。仍省略没有真实来源的设备信息、账号信息及 CID；没有把省略字段视为官方支持的可选字段。这仍是缺少真实终端上下文的匿名诊断，不是完整 SDK 请求，也没有用它检验已保存 Cookie 是否有效。

| 项目 | 实际结果 |
| --- | --- |
| 本轮加载请求次数 | 1，无重试 |
| HTTP 状态 / 媒体类型 | 200 / application/json |
| 响应长度 | 426 字节，未截断 |
| ret | null；未转换成 0 或成功 |
| msg | null |
| rpt_msg_pos_ad_info | 空数组 |
| 广告位数 / 广告数 | 0 / 0 |
| 已知广告模型中的 verify_str | 未发现 |
| 曝光、观看完成、奖励报告、领奖 | 全部 0 次 |

[本次脱敏结果](http_ad_corrected_load_20261130.json) 已读回。首次和本次响应长度均为 426 字节，不能仅凭长度断定正文完全相同。两次都返回空广告列表；首次未保留 ret 的具体类型，不追认其业务状态。

空结果没有给出可解释的业务错误码，不能把原因确定为 CID、设备、账户、库存或某个其他字段，也不能据此宣布当前任务已经支持纯 HTTP。已修正参数错误，但真实广告会话、有效观看完成及服务端任务进度仍未打通。

## 3. 响应诊断代码及验证

新增 src/modules/qq_tasks/ad_diagnostics.py，本次更正请求已实际调用其 project_ad_load_response。模块只在离线处理最多 64 KiB 的响应，保留固定字段类型、受限数值状态及计数；msg 不保留原文，verify_str 只返回是否存在非空字符串。缺失、null、错误类型和真正空列表分别记录。HTTP 200、ret=0 或 token 存在均不被解释为任务完成，reward_verified 固定为 false。

新增 tests/test_qq_ad_diagnostics.py 的 8 项离线测试全部通过，覆盖凭证与账号不泄漏、状态类型、异常结构、空列表、无效及超限 JSON、重复键、非标准数值、HTTP 错误和加载不等于奖励。另用模拟 HTTP 客户端验证了临时探测器只发 1 次请求、marker 阻止重复调用、不携带认证头及不输出合成凭证；模拟检查没有访问网络。

本轮没有修改 core.py 的任务自动能力、认证设置或 web_rpc 的 allowlist，没有运行 APK、JNI、桌面、浏览器界面或模拟器，没有访问本机 QQ 音乐私有数据。原始响应与凭证值未落盘。临时探测脚本与 marker 位于 C:/Users/xinmu/AppData/Local/Temp/qq_ad_native_static_20261130/anonymous_mad_mapping_load_once.*。
