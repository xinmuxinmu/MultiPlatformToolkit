# QQ 音乐广告响应会话状态实测

日期：2026-11-30，Asia/Shanghai。承接[全局配置与 seq 加载记录](http_ad_global_config_seq_20261130.md)。

**本轮实际新增 1 次匿名 getAd POST：16:25:18 返回 HTTP 200、426 字节，已识别广告位列表为空；根 cookie、time 均为 null，没有取得可复用会话状态。脚本触发未知根字段保护并停止，未发送条件后续请求。广告任务、真实观看及奖励到账仍未验证成功。**

## 1. 本轮真实请求与停止原因

本轮为核对先前投影未保留的响应会话字段，执行一次引导加载。固定 HTTPS 主机 tmead.y.qq.com、路径 /maproxy/getAd，不跟随跳转、不重试。请求保留公开来源已核对的 ad_channel_id=302157、channel_version=1、msg_phone_info.appid=1511779011913623029，并为这次真实请求生成当前 Unix 毫秒时间和新 UUID v4 seq；未发送账号 Cookie、Authorization、设备身份、CID 或 SDK 能力声明。

| 项目 | 实测结果 |
| --- | --- |
| 开始与结束时间 | 2026-11-30 16:25:18 +08:00 |
| 本轮网络请求尝试 | 1 次；已收到响应 |
| HTTP / 媒体类型 | 200 / application/json |
| 响应大小 | 426 字节，未截断、未压缩 |
| 根 cookie / time | 字段均存在，类型均为 null |
| 根 ret / msg | 均为 null |
| rpt_msg_pos_ad_info | 空数组；已识别广告位数、广告数均为 0 |
| 已识别广告结构中的非空 verify_str | 未发现 |
| 条件后续加载 | 0 次 |
| 曝光 / 观看 / 奖励报告 / 领奖 | 各 0 次 |

首个停止码是 unconfirmed_response_root_fields：响应至少有一个根键不在本地已确认的 21 项 Gson 注解白名单中。这是诊断器采取的保守停止条件，不是服务端业务错误，也不证明该回包不合法。未知键名和值没有输出或落盘，因此本轮不能还原它们，更没有修改白名单后重发。

cookie/time 的类型投影在白名单检查前完成；两者均为 null 是本次直接观察。即使将未知根字段问题留待后续静态核对，本次也没有可原样传入下一次请求的非空 cookie 和有效整数 time。没有补空值、默认值或本地时间来凑会话状态。

[脱敏实测 JSON](http_ad_session_state_20261130.json)与 Temp 结果逐字节一致。HTTP 200、响应长度相同或已识别列表为空，均不能证明广告库存、账号登录状态、某个字段必填或观看完成。未知根字段未被广告结构投影覆盖，不能将局部未发现凭证扩大为对整个原始正文的完整扫描结论。

截至本记录，累计真实请求为 5 次匿名 getAd POST、1 次广告位配置 GET、1 次全局配置 GET。本轮没有新增配置请求，也没有发送任何广告完成或领奖请求；旧 marker 均保留。

## 2. 会话状态的源码依据与测试边界

公开官方 APK 中，响应字符串在 classes9 方法 #58601 PC435 取得，PC449–455 明确解析并转换为 RspBody。classes.dex 的根字段 cookie（#30604，String）和 time（#30619，Long）分别有精确 SerializedName 注解；getCookie/getTime 直接返回对应字段。方法编号均以所标 DEX 为范围。

- #58601 PC459/467 读取 cookie，非 null 时写入广告会话状态。
- PC479/503/511 读取 time，排除 null/-1 后原值写入；后续请求的 last_pull_time 来自该状态。所查链路没有时间单位换算或客户端时钟替代。
- 广告响应 cookie 与 QQ 音乐账号 Cookie 用途不同；这条更新链不支持拿账号 Cookie 替代广告会话字段。

脚本最多允许 1 次引导加载和 1 次条件后续加载，不存在第三次调用。后续请求只使用同次运行中首个真实响应给出的会话值，保留字符串内容和整数值，仅在内存存续。每次请求的本地 time 和 seq 都重新生成。

本地诊断门槛比已核对的原生赋值条件更严格：要求 HTTP 200、严格 UTF-8 JSON、根键均在 21 项明确注解白名单内、已知广告位列表恰为空数组、其他根字段为空；非空根 seq 仅允许与本次真实请求 seq 完全一致。另外要求 ret 为严格整数 0、cookie 为有界非空白字符串、time 为正的有符号 64 位整数。

这些额外门槛用于限制本次匿名实验，不能写成原生 SDK 或服务端必需条件；21 项白名单也不是对所有服务端响应字段的穷尽声明。遇到广告、未知或非空元数据、异常表示、无效状态或关闭连接异常均停止，不提交曝光、观看、完成报告或领奖。

本次引导响应未通过门槛，故“真实会话值带入下一次加载”的网络分支没有实际执行；该分支只有合成数据离线测试，不能宣称真实会话复用已成功。

## 3. 原生账号来源的新增静态证据

账号链在上一轮已追到 UserHelper.getUin()、账号 provider 与用户模型 a.b，但仅凭 getMusicUin 诊断名称不能确定与网页 Cookie 的对应关系。

本轮新增直接来源路径：classes21 登录 DTO login/y 的 String 字段 j（#13274）有 Gson 注解 str_musicid。默认实现的 y.C/D/L/M 在 PC35 读取 j、PC37 直接写入用户模型 a.b；y.t() 直接 getter 和 y.K() → z(String,int) → a(String,int) 的构造链也已核对。classes7 登录回调 #60355 将 ModuleResp 中的 JsonObject 送入以 login/y 为目标的反序列化调用，确认了响应 JSON 以该 DTO 为目标的反序列化调用边界；未展开解析 helper 实现或运行时适配器。

这只证明存在该直接来源路径，不能说所有 a.b 写入都同源：另有数字字段转字符串的空值回退、AuthUser、数据库和其他构造入口。仍未证明 str_musicid 与网页 Cookie uin/wxuin/p_uin 等价，也未闭合其他原生登录字段。所查是 APK 内的默认路径，不覆盖 Sword 动态替换。没有读取当前账号凭证来猜填广告身份。

## 4. 离线验证与生产状态

本轮重新运行既有响应投影 8 项测试，全部通过；新探测器独立测试 22 项全部通过。单次新测试运行包含 193 次 main 模拟和 19 次纯解析模拟，所有连接与 CookieJar 入口均被 mock，marker/result 写入独立 TemporaryDirectory；这些模拟次数不是网络请求数。

覆盖原始 cookie/time 原样复用、每次刷新 seq/time、最多两次请求、已存在任一 marker 时阻止网络、异常脱敏、close 异常后清除候选状态并保留尝试计数，以及 302、压缩、超限、重复键、UTF-8 错误、NaN、1e999、非法时间与非空响应结构。测试前后探测器哈希一致。

源码只读复核另确认：core.py 的广告任务能力仍为 manual，complete_medal_tasks 在自动动作前跳过此类任务；ad_diagnostics.py 没有生产调用者，reward_verified 固定为 false。本轮匿名 getAd 不进入账号 RPC 的 Cookie 失效映射，也不能用于判断用户是否需要重新登录。

本轮未改生产自动任务代码或能力白名单。未操控桌面或浏览器、执行 APK/SO/JNI、读取已安装客户端私有数据，未保存原始回包、账号 Cookie/UIN、会话值、seq 值或广告凭证。Temp 中的本轮 started/result marker 已保留。

## 5. 可核对证据

以下临时证据均位于 C:/Users/xinmu/AppData/Local/Temp/qq_ad_native_static_20261130/。

| 文件 | SHA256 |
| --- | --- |
| anonymous_session_state_load_once.py | b6ea48199c265f946a3c11518f98aa5a6702ba897bd9afde96368e139b4e3116 |
| test_anonymous_session_state_load_once.py | 291b0a2218a5710a1d80ecdc962db66ff2ff0f560a920991d047dc3e5cb8bf34 |
| anonymous_session_state_load_once.result.json | 0d75cc37560f36d2ca6df426a7b75d04581ffdbeb44129d593480594bbc8cb38 |
| response_session_rspbody_root_contract_summary.json | e148f0826544c0a00a24164d311b85216e35d2436bb5796f660a601d20f39c84 |
| response_session_rspbody_root_keys.json | 5e163f49dc8122d67fc170ff4e0a7b9ee87e51412debe44f9b6785b50ed090e4 |
| request_session_state_audit_summary.json | a76883bfbf32736c7b1e3f6eb51309435803c2b991ed2a896c7935b1dafaf7a1 |
| request_identity_namespace_audit_summary.json | df6d492c3da2eab7465671e9dcb65abe3eb0cc07cb9b925f15a54af1c51cf53a |
| request_identity_musicid_write_provenance_summary.json | 7b1f71c7ad6e87eaec0b01ec37e158ee6d6ea399399a73e4c7fb6877e417fee8 |

本轮实际检验的是匿名加载能否给出真实广告会话状态；结果未取得可复用状态。str_musicid 的直接来源路径是新增静态证据，尚未形成身份来源已闭合的新请求，更未形成可自动完成广告任务的链路。
