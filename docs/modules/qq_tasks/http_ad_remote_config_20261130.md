# QQ 音乐远程广告位配置读取实测

日期：2026-11-30，Asia/Shanghai。实测时间 14:42:36。承接[第三次广告加载及待核对的配置分支](http_ad_protocol_fields_20261130.md)。

**本轮已读通一次公开远程配置：HTTP 200、retCode=0、config 共 368 项，目标 pid=30215701 唯一对应 channelId=302157。广告任务仍未验证完成或到账。** 这是 SDK 默认空身份参数下的匿名配置回包，不是当前账号或设备的个性化策略。

## 1. reqType 分支已闭合

上一轮没有选择未知的布尔分支，本轮追到以下明确常量路径：

| DEX / 方法 | 已核实调用 |
| --- | --- |
| classes9 d1/g.b(String) #53553 PC107–113 | 读取配置缓存并检查为空 |
| #53553 PC127、131–136 | 读取媒体标识；InitParams=null、两个 boolean=false、Long=null，调用 #53549 |
| d1/g.a #53549 PC206、210 | 将原第二个 boolean=false 传给 #53552；FIFO 分支也经 g$a.d / #53546 原样保留 |
| d1/g #53552 PC289、351 | reqType 对应 v18；false 跳到省略 reqType=1 的拼接分支 |

f1/b.a(String) #54868 的生产默认前缀为 https://ad.tencentmusic.com/，运行时非空 DomainConfig.tmeDomain 可覆盖。本次使用静态生产默认主机，不声称确认了当前终端的域名覆盖配置。

userId、userIdType、memberLevel、uuid 分别来自 InitParams 的 userId、sourceType、memberLevel、openUdid。Builder 的两个字符串默认空、两个整数默认 0，已在[前轮证据](http_ad_protocol_fields_20261130.md)核实；uuid 没有用随机数替代。

## 2. 回包模型与投影边界

实际回调链为 d1/s.onReceiveValue #53585 → d1/g.a #53547 → d1/g.b #53554。#53554 PC38–44 将整个响应字符串直接反序列化为 PosConfigResponse，没有 data/result 外壳。

原生成功处理先要求对象非空、retCode=0，再要求 config 非空：PC46、48–59、89–105 分别执行这些检查。根字段已确认 retCode:int、period:int、config:List<JsonObject>。本次仅对根 config 中 pid 严格等于字符串 30215701 的记录投影；没有把 flowStrategies/adPlatforms 或未经确认的 version 字段套进回包。

PosConfigBean 的 pid、channelId 为字符串，requestAd/pbGzip 为 boolean，requestAdByPb 为 int。结果文件另保留了实际观察到的 requestAdByQuic 严格整数类型和值 0；它不是已确认的 PosConfigBean 声明字段，没有将其转换为布尔值或据此选择执行能力。

## 3. 单次真实 GET 与返回

请求主机 ad.tencentmusic.com，路径 /config/uni，查询参数为：

```json
{
  "mid": "1511779011913623029",
  "userId": "",
  "userIdType": "0",
  "memberLevel": "0",
  "uuid": ""
}
```

没有 reqType 参数。User-Agent 为 MultiPlatformToolkit/anonymous-ad-config-diagnostic；无 Cookie、Authorization 或设备标识，不重试、不跟随跳转，响应上限 1 MiB。

| 项目 | 实测结果 |
| --- | --- |
| 本轮配置请求 | 1 次 |
| HTTP / 响应媒体类型 | 200 / application/json |
| 响应字节数 | 102877，未截断、未压缩 |
| retCode | 整数 0 |
| period | 整数 3600；本记录不推定单位或当作版本号 |
| config | 368 项，非对象项 0 |
| 目标 pid | 字符串 30215701，唯一匹配 |
| channelId | 字符串 302157 |
| requestAd | 布尔 true |
| requestAdByPb | 整数 0，与此前采用的 JSON 分支一致 |
| pbGzip | 布尔 true；不表示 JSON 请求需要 gzip |
| 本轮广告加载、曝光、观看、奖励报告、领奖 | 各 0 次 |

[脱敏结果](http_ad_remote_config_20261130.json)已读回，与临时结果一致。原始响应和其中其他配置值未落盘。仅保留固定数值状态、计数、目标广告位的公开标识与严格类型开关，不输出未知字符串、消息、链接或凭证。

这份匿名远程回包与 APK 内置的目标 channelId 一致，因此本轮没有重复之前相同参数的 getAd 加载。它没有返回广告对象，也没有证明完整广告网络策略、当前账号配置、广告库存或观看条件已经满足；配置读取成功不产生广告完成证据。

## 4. 离线检查与产物

发送前用模拟连接覆盖正常 gzip 回包、HTTP 302 不跟随、含敏感测试消息的连接异常三种传输场景；每种场景第二次调用均被 marker 阻止。另检查重复 JSON 键、NaN、错误状态类型、重复目标、数值 pid 冒充字符串、无效或超限 JSON、超限 gzip 与未知字段脱敏。最终检查全部通过，模拟场景真实网络请求为 0。

未修改应用执行源码、自动任务白名单或认证配置，没有运行 APK/SO/JNI、桌面、浏览器 UI 或模拟器，没有读取已安装客户端私有数据。临时脚本 anonymous_remote_config_once.py 和 started/result marker 位于 C:/Users/xinmu/AppData/Local/Temp/qq_ad_native_static_20261130/，保留 marker 防止重复调用。

| 本轮证据文件 | SHA256 |
| --- | --- |
| attempt_config_reqtype_callers9.json | a7e1c3c7f50984bf071e06fbccc1c4a54fd1a8cf2d8300e867ca600dea69bb20 |
| attempt_config_reqtype_wrappers9.json | 160c92a4cf29cd4be22f05201369e4a18662d9fb70da31aa7e787c2fc22df297 |
| attempt_config_reqtype_refresh_constants.json | dbc7bcfc0f1d99d096709be037b212ca9b8f53e34ba472e386bb584dcf59196b |
| attempt_sdk_config_url.json | 0e67a53010305c8bbe2276ad90fdbf81fdc9da6c1ed3a4dd59ce4f30580b9131 |
| config_remote_string_parser_trace.json | 0ebd5d0f3ed0306902845c7aec855349f8579401ec460edf09d4bd89f1e4de5d |
| config_remote_model_fields.json | aa5e22c149933dafdd2509d8f2f39398499535c93979c8a15d641e9af52fed3c |
| anonymous_remote_config_once.py | 6446b32169c503c119948ff53557a3f2e9c59edebfbc0b3b9c8c11959b1f95cd |

本轮闭合的是公开配置传输与目标频道映射。广告任务仍缺可用的真实广告会话、真实展示/观看完成及服务端任务验证，不能据此启用自动领奖。

同日后续已完成[全局配置与新 seq 加载实测](http_ad_global_config_seq_20261130.md)：动态域名开关为 0、未覆盖加载路径，增加本次真实请求 UUID 后仍为空广告列表。
