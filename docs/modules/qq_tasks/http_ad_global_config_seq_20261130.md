# QQ 音乐全局广告配置与请求 seq 实测

日期：2026-11-30，Asia/Shanghai。承接[远程广告位配置读取](http_ad_remote_config_20261130.md)与[第三次加载记录](http_ad_protocol_fields_20261130.md)。

**本轮实际新增 1 次公共全局配置 GET 和 1 次含新 seq 的广告加载 POST。配置返回 retCode=0、禁用动态域名且未覆盖 JSON 加载路径；加载仍返回 HTTP 200、426 字节、空广告列表，无 verify_str。广告任务和乐迷值到账均未验证成功。**

## 1. 全局配置入口与真实返回

公开官方 APK 的冷缓存路径明确生成 GET /sdk/config?version=0。version=0 仅代表版本缓存缺失、null 或空串，不能当作所有正常运行时的配置版本。

- classes23 core/a #34041 PC394–407 创建初始化工作线程；core/b.run #34103 → core/a #34048 PC4、45，传 null Long 给 c0/b.a(Long)。
- c0/b #33847 PC35–45 读取 tme_ads_global_config_ver，PC63–73 将空版本转为 0，PC75–85 构造地址。classes9 f1/b #54868 的生产默认主机为 ad.tencentmusic.com。
- #33842 的整数参数是 Kotlin 默认参数掩码；非空 String 才添加 Exp-Id、非空 Long 才添加 force。上述冷调用均未提供它们，本次也没有发送。
- 响应先按 SdkGlobalConfig 解析，retCode=0 才应用 conf；conf.content 是再次解析的 JSON 字符串，domain 映射到 DomainConfig。

15:48:35 发出一次匿名 GET，未提供 Cookie、Authorization、SDK 设备头、用户身份或设备标识；使用诚实诊断 UA，无重试或跳转。

| 项目 | 实测结果 |
| --- | --- |
| HTTP / 响应媒体类型 | 200 / application/json |
| 响应大小 | 1897 字节，未截断、未压缩 |
| retCode | 严格整数 0 |
| conf / conf.content | 对象 / 字符串；内层 JSON 为对象 |
| domain | 对象 |
| domainSwitch | 严格整数 0 |
| maDomain / maDomainStandby / maPathGetAd | 均缺失，区别于未知值被脱敏 |

[全局配置脱敏结果](http_ad_sdk_global_config_20261130.json)已经读回。本次匿名回包确认采用静态默认 getAd 地址；不是当前账号、当前设备或已安装客户端运行时配置。

实际主机覆盖条件也已闭合：classes23 y1/c #38274 要求 DomainConfig.maDomain 非 null 且 domainSwitch=1，再按 TMEAD_HTTP 主备模式取域名；最终选中值为 null 或空串时回默认。缓存缺失模式为 MAIN，但本轮没有读取已安装客户端的缓存。

classes9 f1/b #54869 对非空 maPathGetAd 直接拼接前导 /，不去除已有斜线；缺失、null 或空串用 /maproxy/getAd。本次动态开关为 0 且路径缺失，故新加载继续使用 tmead.y.qq.com 与 /maproxy/getAd，有依据而非凭空猜测。

## 2. 新 seq 的确切来源

完整 ReqBody 根字段核对中，发现本次请求能够据实生成的 seq：

- classes.dex ReqBody 字段 #30595：Java String，Gson 注解为 seq。
- classes9 k/i.b #58623 PC1084 读取扩展 trace_id；空时 PC1103 调用 UUID.randomUUID()，PC1107 调用 toString()，PC1117 setSeq。
- 此路径没有去连字符、哈希或其他变换；Python str(uuid.uuid4()) 与其标准 UUID v4 字符串表示相符。

seq 是本次真实请求的跟踪号，不是设备身份、CID、观看凭证或完成凭证。没有证明它是服务端必填字段；本次请求和结果不保存其实际值。

## 3. 第四次真实加载

15:48:59 实际发送一次 POST /maproxy/getAd。与第三次相比，仅新加 seq；保留已核实的 ad_channel_id=302157、channel_version=1、msg_phone_info.appid=1511779011913623029，以及发送时实际 Unix 毫秒时间。没有客户端能力声明、设备身份、CID 或账号认证头。

| 项目 | 实测结果或次数 |
| --- | --- |
| 新增广告加载 | 1 次，未重试 |
| HTTP / 响应媒体类型 | 200 / application/json |
| 响应大小 | 426 字节，未截断、未压缩 |
| ret / msg | 均为 null |
| rpt_msg_pos_ad_info | 空数组 |
| 广告位数 / 广告数 | 0 / 0 |
| 非空 verify_str | 未发现 |
| 曝光 / 观看 / 奖励报告 / 领奖 | 各 0 次 |

[含 seq 的加载脱敏结果](http_ad_seq_load_20261130.json)已经读回。响应字节数与此前相同不能证明原始正文相同；空列表也不能证明某一缺失字段必填、广告无库存或用户登录失效。

截至本记录，累计做过 4 次匿名 getAd 加载、1 次广告位配置 GET、1 次全局配置 GET。所有加载均未取得广告或完成凭证，未提交任何广告完成/奖励请求。旧 marker 保留，未通过删除 marker 或更换文件名重放相同请求。

## 4. 不回填的会话状态

| 根字段 | 已确认的真实来源与处理决定 |
| --- | --- |
| last_pull_time | 从 RspBody.getTime() 取得非 null、非 -1 的值并原样保存；初始化缓存缺省 0 不是必填证据。本次未填。 |
| cookie | RspBody.getCookie() 的广告 SDK 会话缓存，非账号 Cookie。未用 QQ 音乐账号 Cookie 替代，也未伪造空缓存值。本次未填。 |
| sdk_conf_time | 按 SDK_updateTime、Ad_updateTime、Strategy_updateTime 顺序读取成功缓存的配置状态；响应 confUpdateTimeList 用于触发检查，不能直接视为已缓存状态。本次未填。 |

MediumConfig 已核对完整字段和实际使用者，未发现其在默认实现中覆盖 MAD 域名、路径或请求体；amsAppid 的实际消费者属于 AMS，而非邻近的 MAD 初始化。该结论不覆盖反射、JNI 或动态补丁。

## 5. 加载后的两项有界核对

新加载仍为空后，继续检查了实际 JSON 网络请求头。k/i #58622 的新空 header map 只明确加入 JSON Content-Type；k/g #58609 和 classes3 c 的两层派发未发现设备或账号 header 扩展。直连发送器固定补 Accept-Charset=UTF-8、Accept-Encoding=gzip；后者仅协商响应压缩。sdk/config 的设备与账号头没有在所查 getAd 链路中被复制，SDK UA 也不能作为外部诊断身份补入。因此没有仅凭这些协议协商差异再发一请求。此结论不覆盖动态补丁或真实应用的外层 WNS 运行时。

user_info 的原生初始化来源也已在有限范围找到：classes12 business/ad/common/s.j #57855 调 UserHelper.getUin()，为空则 getLastUin()，随后传 InitParams.Builder.userId；登录类型来自原生登录态判断，openid 另取账号 provider。项目自身的网页 MusicClient.uin 来源于网页 Cookie 的 uin/wxuin；本轮没有证明这组网页字段与完整原生 SDK 身份等价，没有直接互换，也没有读取凭证来试填。当前不能据此生成新的、身份来源已闭合的加载请求；这不表示用户需要重新登录。

上述 UserInfo 八字段的构造本身未见 JNI 调用；这里没有把“网页与原生身份映射尚未证实”扩大为“JNI 必填”或“账号字段必然能解决空广告”。

## 6. 脱敏、离线检查与产物

全局配置投影仅接受源明确认的双层 JSON 字段。1 MiB 限制，严格拒绝重复键、NaN、Infinity 和非有限数值；域名及路径只输出已知公开默认白名单值，未知值不输出、不哈希。missing、null、empty、wrong_type、redacted 明确区分，未把隐藏值写成缺失。

本次实际运行全局投影 9 项离线检查并全部通过；传输模拟检查覆盖正常响应、302 不跟随、错误信息脱敏，3 个场景均验证第二次调用被 marker 拦截，真实网络调用为 0。seq 探测器此前的离线预检已确认生成新的标准 UUID v4、请求值不落盘，合成凭证也不会使 reward_verified 变为 true。

本轮临时脚本和证据位于 C:/Users/xinmu/AppData/Local/Temp/qq_ad_native_static_20261130/；原始回包、广告凭证和 seq 值未保存。新 started/result marker 已保留。没有操作桌面或浏览器、运行 APK/SO/JNI、读取已安装客户端私有数据、修改自动广告能力或自动任务白名单。

| 证据文件 | SHA256 |
| --- | --- |
| attempt_global_config_summary.json | 0cc524f5b10626b9f2a2b3ac94b56bcd41e9a5c3cbcd5da115847ef21ce09f07 |
| request_session_state_audit_summary.json | a76883bfbf32736c7b1e3f6eb51309435803c2b991ed2a896c7935b1dafaf7a1 |
| medium_config_audit_summary.json | 79a4ab15fd6695883bd7f44ae6e94e921d18dae71490d913b507f5d1a7a78ec2 |
| contract_builder_trace.json | ee975049fe98cbf781bfb18061e39e1e5bc7110897e97f7d4b4e3438ecf8b120 |
| request_root_defaults_audit_trace.json | 03002dad6ebb928a9b8545ab67afe2ad84e7d79b12abb54c56f47ed7388bd4fa |
| anonymous_sdk_global_config_once.py | 1fff17b757e13772ceecc3fb54c9fb5d0494e5d83e40499c943a17cb9c83877c |
| sdk_global_config_projection.py | e9073ec53e2b95e64832ca5210ed93f4d907484748bc343d1b15947e395f64fc |
| test_sdk_global_config_projection.py | fe4cdbb000ac64bafb175cc21faa36b5b9ba49b78de05253c78df0c71a13b77e |
| anonymous_request_seq_load_once.py | 4328306e6554075dced8e59156367f8e447409ac637726d960935805f733e80d |
| mad_json_header_audit_summary.json | 465bc5711e6640ef180bd86be4462eae49d9d249967210c6874980976fd8c601 |
| request_user_info_audit_summary.json | 0c613773a76f0479003e4e0f7b68daa543b913ff23e148f99383b0f55d57be47 |

本轮缩小的是全局 endpoint 和可据实填写字段的范围。仍缺可用的真实广告会话、真实展示/观看完成及独立任务进度验证，不能宣称自动广告任务成功。

同日后续已完成[响应会话状态实测](http_ad_session_state_20261130.md)：新增一次匿名加载，根 cookie/time 均为 null，未知根字段触发保守停止，未发条件后续请求；另在静态源码中确认了 str_musicid 到原生用户模型的一条直接来源路径，网页账号映射仍待验证。
