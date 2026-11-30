# QQ 音乐广告传输核对与第三次加载实测

日期：2026-11-30，Asia/Shanghai。本次加载实测时间为 14:20:48。承接[广告位映射修正](http_ad_position_mapping_20261130.md)；本轮新增一次匿名加载请求，没有重试。

**补入源码已确认的公共媒体标识、频道版本和真实时间戳后，仍返回 HTTP 200、ret:null、空广告列表；没有取得广告或完成任务。** 这不是完整 SDK 会话，也没有据此判断保存登录是否有效。

## 1. 本轮闭合的发送链

同一官方 APK 的 JSON 分支将 Gson 字符串直接转换为 UTF-8 字节，不存在本轮所查发送链中的额外 JSON 封套、加密或默认请求 gzip：

| 位置 | 已核实行为 |
| --- | --- |
| classes9 k/i.a #58622 PC3661、3696 | toJsonStr 后交给 h$a.a(String, d.e) |
| classes3 h$a.a #62891 PC228、264、267 | String.getBytes(Charset)，创建字节 body 并保存原字节 |
| classes3 g.writeTo #62889 PC5–11 | 以原 byte[]、offset、length 调 OutputStream.write |
| classes3 b.b #62847 PC171–189 | 取得输出流；只有显式 Content-Encoding=gzip 才包装 GZIPOutputStream |

d.e 为 application/json; charset=utf-8。JSON 请求构造没有加入 Content-Encoding。直接 HTTP 发送器 #62845 的 Accept-Encoding:gzip 是响应压缩协商，不能当成请求 gzip；本次诊断继续要求 identity 响应。

SDK 的默认 User-Agent 表明其运行环境；诊断没有复制这个身份，仍使用 MultiPlatformToolkit/anonymous-ad-load-diagnostic。WNS 分支 #62836 组装供客户端代理使用的 HTTP/1.1 头和 body，也没有发现可替代正常 SDK 上下文的新业务封套。以上是所查默认方法体，不能覆盖运行时配置和动态补丁。

## 2. 新增字段的确切路径与来源

| JSON 路径 | 本次填写 | 证据 |
| --- | --- | --- |
| msg_ad_req_info.channel_version | 数字 1 | #58623 PC856–875：placementId 能转为 Long 时得到 1；已确认的 302157 满足该条件。MADAdReqInfo 字段类型 int，注解 channel_version。 |
| msg_phone_info.appid | 字符串 1511779011913623029 | 策略 mediumId → AdNetworkEntry.appId → PhoneInfo.appid；不是根级 app_id/media_id，也不是登录应用标识。 |
| time | 数字 1796019648074 | 本次发送前读取真实 Unix 毫秒；ReqBody.time 为 Long。#58623 PC1159–1167 使用 AdTimeUtils.getCurrentTime，其直接系统时间分支与校时分支均为毫秒。 |

媒体标识链另经构造器和注解交叉核对：

- classes3 AdNetworkEntryTypeAdapter.read #62953 PC392、444–447、777：读取 mediumId 字符串，交给 AdNetworkEntry 第二参数。
- classes.dex AdNetworkEntry.<init> #47059 PC17：第二参数写入 appId。
- classes9 k/i.b #58623 PC230–233、580：getAppId 进入 PhoneInfo 第八参数。
- classes.dex PhoneInfo.<init> #48867 PC25–26：该参数写入 appid，JSON 注解同为 appid。
- classes12 business/ad/common/s.w #57868 PC94–96：公开媒体标识也实际传入 TMEAds.init(Context,String,InitParams)，没有只凭资源同名推断。

没有填入含义尚不充分的 deep_link_version、support_material_stitch、page_interactive、is_ams_sdk_playable 等能力或环境字段，也没有将缺省分支的 req_type、content_type 等直接当作真实激励场景值。没有伪造设备、账号、CID 或观看数据。

## 3. 第三次真实请求与结果

静态默认主机 tmead.y.qq.com，POST /maproxy/getAd，Content-Type 为 application/json; charset=utf-8；不携带 Cookie 或 Authorization，不跟随重定向、不重试，响应上限 64 KiB。

```json
{
  "msg_ad_req_info": {"ad_channel_id": 302157, "channel_version": 1},
  "msg_phone_info": {"appid": "1511779011913623029"},
  "time": 1796019648074
}
```

| 项目 | 实际返回或执行次数 |
| --- | --- |
| 本轮加载请求 | 1 次，未重试 |
| HTTP / 响应类型 | 200 / application/json |
| 响应长度 | 426 字节，未截断 |
| ret / msg | 均为 null，未转换为成功 |
| rpt_msg_pos_ad_info | 空数组 |
| 广告位数 / 广告数 | 0 / 0 |
| 已知模型中的非空 verify_str | 未发现 |
| 曝光、观看完成、奖励报告、领奖 | 各 0 次 |

[脱敏实测结果](http_ad_protocol_load_20261130.json)已独立读回，与临时结果结构一致。原始响应、凭证和账号值未落盘。与上次同为 426 字节不证明正文完全相同；空结果也没有证明某个缺失字段必需、Cookie 失效或广告库存不足。

## 4. 离线检查与保留边界

发送前对临时探测器使用模拟 HTTP 连接，确认请求路径及字段、真实毫秒时间、诚实 UA、无认证头；第二次调用被 marker 阻止。合成响应中放入的测试凭证和消息未出现在输出或结果文件中，reward_verified 仍为 false。该检查只有一次模拟请求，真实网络请求为零；随后才进行上节一次真实请求。

本轮没有更改 ad_diagnostics.py 或其既有 8 项单测，未将旧测试结果冒充为新增回归。本轮未修改 core.py、自动任务能力或 web_rpc allowlist。没有运行 APK、SDK、SO/JNI、模拟器或桌面/浏览器界面，没有读取已安装客户端私有数据。

临时脚本 anonymous_protocol_fields_load_once.py 及其 started/result marker 位于 C:/Users/xinmu/AppData/Local/Temp/qq_ad_native_static_20261130/，不得删除 marker 后重放。

## 5. 远程配置入口的核对范围

另外核实了公开配置路径 config/uni 的 mid、userId、userIdType、memberLevel、uuid 参数来源。uuid 实际取 InitParams.openUdid，不是可以随意生成的随机请求号。InitParams.Builder 的 userId/openUdid 默认为空串，sourceType/memberLevel 默认为 0；core 初始化会分别复制到请求所用字段。这些默认值不等于 QQ 音乐当前已初始化的真实终端上下文。

#53552 存在带 reqType=1 与省略该参数两条分支，取决于 v18 布尔参数；本轮未确认正常调用方传入值。因此没有发起远程配置请求，也没有把 APK 内置映射升级为已确认的当前远程策略。

同日后续已闭合空缓存刷新路径的 false 实参，并于 14:42:36 完成[一次匿名远程配置读取](http_ad_remote_config_20261130.md)：retCode=0，目标 pid 唯一对应 channelId=302157。此处保留为此前尚未发出配置请求时的边界记录；新回包仍不代表当前账号或设备策略。

## 6. 本轮静态证据

证据位于上述临时目录，均为公共 APK 的静态提取，不是运行时证明。

| 文件 | SHA256 |
| --- | --- |
| attempt_wire_body_factory.json | 7ed2ef2c70316bf14e53e7f4f76fdccc38fb4002f93011f003a476c148b8f396 |
| attempt_wire_transport.json | bfe2aa5f96c2958f1721fcd6732a89116820060ea154884629a33bcab2e82d59 |
| attempt_wire_http_sender_all.json | 499d5e66925de17a3b6a14f40d93211116c86cbb58a19870cd48e7f3f5afbc4e |
| request_identity_field_annotations.json | a17f2b9eb74edae88dd36bd79eba1c5056f437395b619537d6e08997a0a515d7 |
| contract_phone_ctor_trace.json | aa6b42dd23704ffcf1f50ec62f4d0cbc8c556d1342220ac614aa57bb92d12801 |
| contract_time_trace.json | 017e14152dead61a3ed9d62c0d644b0f9154484acd27594122356139085296c9 |
| public_media_id_xrefs_trace.json | 6c63391031a2ce299b80e767a97cd75960289d1937d66b7e48df369be1e9771e |
| attempt_config_anon_init_builder.json | 28b66db9e0ff5c7b26f6c94993c6f5b5f275aaff53d210288b8a47706d733ec7 |
| attempt_config_anon_core_defaults.json | e6f61c1004dbcdc243af612a19f2e4461d6a6772e4ab0158aa719f1b7f8c1a64 |
| attempt_pos_config_requests.json | 01bdce7c0f165b1186b06125acac9ce56c67dea899d38519b13ca0c507a933d8 |

当前能确认的增量是发送格式和三个字段的准确来源，以及补入后的真实空结果。完整广告会话、真实展示/消费与服务端任务到账仍未完成；不能继续靠猜设备数据、伪造能力或提交加载 token 来补齐。
