# QQ 音乐广告加载单次实测（2026-11-30）

实测时间：2026-11-30 12:12:41–12:12:42，Asia/Shanghai。承接[官方 Android 广告链静态追踪](http_ad_native_20261130.md)。本次实际发送了 1 次匿名广告加载 POST，没有重试。

**结果：HTTP 200，返回 JSON，但广告位列表为空，广告数量为 0，没有取得已知模型路径下的 verify_str。广告任务仍未打通，未确认任何新增奖励。**

## 请求及依据

- 静态默认地址：https://tmead.y.qq.com/maproxy/getAd 。运行时 DomainConfig 可以覆盖默认配置；本次只检验该默认地址。
- 方法：POST；Content-Type：application/json; charset=utf-8。
- User-Agent：MultiPlatformToolkit/anonymous-ad-load-diagnostic。
- 请求体：

    {"msg_ad_req_info":{"ad_channel_id":30215701}}

**后续更正：本次把页面 posId 30215701 直接试填为 ad_channel_id，这个映射错误。** 官方 APK 内置策略将该 posId 映射到启用的 MAD placementId 302157；位置配置的 channelId 同为 302157。上面的请求体和下面的实际结果保留为首次尝试的历史，不作为正确广告位的加载验证。已按默认映射完成[更正后的第二次实测](http_ad_position_mapping_20261130.md)。

公开 H5 的 star.js 字符偏移 57419 定义 WATCH_ADS_NEW_AD_ID 的 Android 页面广告位为 30215701，约 1067694 的调用把它作为 posId 传入 reqRewardAd。classes9 k/i.b #58623 PC854–863 读取的却是配置中的 getPlacementId，并转 Long；PC1072 传给 MADAdReqInfo 第一构造参数；classes.dex #48653 PC29–30 写 adChannelId，其 Gson 字段名为 ad_channel_id；ReqBody 对应外层为 msg_ad_req_info。这条链不能证明页面 posId 与 placementId 相等。

默认域名来自 classes23 y1/c.a #38274 PC54；路径和协议来自 classes9 f1/b.a #54869 PC55/64/153/175。classes9 k/i.a #58622 PC216/218/3487/3713 确认 JSON 分支用 POST，PC3702/3704/3706 确认 Content-Type。默认 URL builder 没有额外拼接 appid/query。ReqBody 经 MADUtilsKt.toJsonStr #48834 和 r0/m.a #60595 直接 Gson.toJson，无额外包装。

这是**缺少真实终端上下文的匿名诊断**，不是完整 SDK 请求。没有发送 Cookie、Authorization、账号信息、设备标识或 CID；没有把省略字段视为官方支持的可选字段，没有用伪造值补齐。该请求不验证用户已保存的登录状态。

## 实际返回

| 项目 | 结果 |
| --- | --- |
| 网络请求调用次数 | 1 |
| HTTP 状态 | 200 |
| 响应媒体类型 | application/json |
| 响应字节数 | 426，未截断 |
| JSON 顶层对象 | 是 |
| rpt_msg_pos_ad_info | 存在，空数组 |
| 广告位数 / 广告数 | 0 / 0 |
| 已知模型路径下 verify_str | 未发现 |
| ret / msg 字段 | 均存在；没有保留可解释的业务状态值 |
| 非空字符串 msg | 未发现 |
| 重定向 / 重试 | 均未执行 |
| 曝光、播放完成、奖励报告、领奖 | 均为 0 次 |

固定状态投影仅接受整型数值，本次未提取到符合条件的业务状态；没有将其他返回类型强制转为成功码。原始响应已丢弃，未落盘；没有为补取字段再次请求。

HTTP 200 只说明本次请求得到服务器响应。空列表不足以判断是上下文不足、参数不适用、广告库存、当前配置或其他原因；也不能据此认定 CID 是服务端强制要求、Cookie 失效或平台不存在其他合法接入方式。

## 执行与留存

请求使用独立 Python 标准库 HTTPS 客户端，没有加载账号客户端，没有改动 web_rpc 的只读 allowlist。20 秒时限、64 KiB 响应上限；不跟随跳转，不自动重试，不访问素材跟踪链接。独占创建的 attempt marker 阻止脚本再次发送请求。

仅保存[脱敏结果 JSON](http_ad_load_attempt_20261130.json)，内容为公开请求字段、时间、HTTP 状态、计数及固定字段存在性，没有保存原始响应、账号凭证或广告凭证值。临时执行脚本位于 C:/Users/xinmu/AppData/Local/Temp/qq_ad_native_static_20261130/anonymous_ad_load_once.py。

本次未修改应用源码或自动能力标记，也没有运行或声称运行应用测试套件。已读回脱敏结果并核对请求次数、空广告列表和零奖励操作；新增报告与结果互相核对。

静态证据位于上述临时目录的 request_contract_fields.json、contract_builder_trace.json、contract_ctors_trace.json、contract_tojson_trace.json、contract_gson_trace.json、contract_submit_trace.json、attempt_domain_selector.json、attempt_load_builder_strings.json、attempt_load_request_headers.json、attempt_load_status_model.json。它们提供请求依据，不能代替本次实测，也不能证明真实广告观看或奖励完成。
