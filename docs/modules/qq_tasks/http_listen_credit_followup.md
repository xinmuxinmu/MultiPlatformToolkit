# 真实听歌服务端记账与归因的后续 HTTP 证据

日期：2026-11-29，Asia/Shanghai。本记录接续 http_listen_followup.md 与 http_listen_free_followup.md，避免重放此前 110 秒单曲。研究代理仅阅读本地代码与公开 HTTP 源码，没有浏览器、电脑控制、QQ 本机 API、账号写入、音频获取/统计、SDK 遥测、任务报告或奖励请求。下述账号查询结果来自主执行代理，仅列已告知的安全摘要。

## 新发现及当前结论

新增了一个不同于勋章任务进度的服务端读取候选：music.individuation.ListenReportSvr.GetBar。公开的原始第三方实现使用它读取听歌报告的 listenTime.listenTimeSec，另以 GetRank 读取歌曲听歌排行。主执行代理已用项目原有网页登录请求公共参数读取 GetBar，业务 code=0、listenTime/bar 均为对象。无需复制原实现的安卓设备字段即可取得这一响应。

不过 code=0 与三个零计数不能证明返回数据已经绑定本账号，也不能证明统计进入了勋章业务。没有找到官方 GetBar 调用源码或已确认的身份字段规则。该读取先作为“服务端报告查询”的额外观察，不能单独称为“账号听歌流水已验证”。

另找到腾讯音乐官方开源 qqmusic-skills 的听歌报告文档，明确有纯 HTTP 的 /me/report。它使用独立的账号 API Key 鉴权，不是现有 QQ Cookie 通道，也不是 GetBar 的字段映射依据。没有申请/读取/输出 Key，也没有请求该服务。

本轮仍未找到有正式公开调用依据的、适用于现有自定义 HTTP 音频处理器的独立 start/heartbeat/end 或原生听歌凭证生成链。此前网页统计的 HTTP 200 不能替代这些归因证据。

## GetBar / GetRank 的原始实现线索

原始代码而非二次转载：

    https://github.com/yakult-green-tea/qq-music-api/blob/main/src/services/recommend/listeningReport.ts
    https://github.com/yakult-green-tea/qq-music-api/blob/main/src/services/recommend/listeningRank.ts
    https://github.com/yakult-green-tea/qq-music-api/blob/main/src/services/recommend/sessionMusicu.ts

作者注释明确称接口来自 2026-11 App 抓包/带会话实测，没有给出可独立核对的官方网页 URL。因此属于直接实现线索，不是官方对网页听歌信用的承诺。下列参数是源码已存在的日维度固定形状，不追加猜测的账号、客户端或设备参数：

    module: music.individuation.ListenReportSvr
    method: GetBar
    param: {type:1, optionType:1, token:"", uin:"", version:"v2"}

    module: music.individuation.ListenReportSvr
    method: GetRank
    param: {type:1, uin:"", version:"v2", token:""}

GetRank 只列为未经本项目实号验证的读取候选；本研究代理没有发请求，也不把其名称当作可以查询任意他人账号的许可。

### 字段与单位

| 路径 | 代码实际处理 | 当前可表达的含义 |
| --- | --- | --- |
| listenTime.listenTimeSec | 非负安全整数 | 作者称所选期间听歌秒数；字段名与此一致，主代理已读到整数零 |
| listenTime.listenCnt | 可选非负安全整数 | 原样计数，不解释为完整歌曲数或任务完成数 |
| listenTime.activeHour | 可选非负安全整数 | 原始实现不校验 0–23，不扩大解释 |
| bar.optionResults | 对象；期间键对应 null 或条目数组 | 图表，不是本次播放位置查询 |
| bar.optionResults[期间][] | id/name/value/rank | value 单位未明确，不能按秒求和 |
| availableDates | 字符串数组 | 可用期间；没有验证是否反映本次服务器日界 |
| highLights[] | type/title/subtitle/value | 展示内容；数值语义不明，不用于信用判断 |
| GetRank.rank[] | track、listenCnt | 作者称歌曲及该期间次数；本项目未验证 |

原始测试中有 userInfo.uin/nick 与 token 的模拟对象，用于验证隐私字段不输出。测试 fixture 不是实号样本，不能据此认定 userInfo.uin 是可靠、固定、可以与保存登录直接比对的响应字段。正式 decode 也没有验证该字段。

### 凭据与安卓包装器不能混用

GetBar/GetRank 的 param 本身没有设备字段，但 sessionMusicu.ts 的实际带登录包装器调用 buildAndroidComm 和 androidRequestHeaders。其外层包含 ct/cv/v/chid/tmeAppID，以及 QIMEI/QIMEI36/OpenUDID/aid/os_ver/phonetype/devicelevel/rom 等设备字段，带凭据时还有 qq/authst/tmeLoginType 和 Cookie。

这些是该项目的安卓会话实现，不是本项目网页版的缺失参数，不应复制、随机生成或谎称为当前设备。主代理自己的 code=0 结果来自既有 MusicClient._medal_call 网页公共参数，没有切换 ct=11、authst 或设备身份。

该成功响应只证明请求获得了可解析的服务端报告结构。尚无足够证据排除“匿名默认零值”或其他未绑定结果，不能把保存 Cookie 在其他服务可用等同于此服务绑定已经验证。后续若要验证身份，必须先有真实的固定字段或官方调用依据，不凭猜测新增字段/请求。

## 腾讯音乐官方独立 HTTP 报告通道

公开的一手文档：

    https://github.com/tencentmusic/qqmusic-skills/blob/main/qqmusic/SKILL.md
    https://github.com/tencentmusic/qqmusic-skills/blob/main/qqmusic/me.md

其 HTTP 形状为：

    POST https://a.y.qq.com/me/report
    Authorization: Bearer <既有且与账号绑定的实际 API Key>
    Content-Type: application/json
    {params:{timeKey:"d"},comm:{skill_version:"0.0.3"}}

me.md 明确日维度返回 dayData.listenTime（当日秒数）、singerListen[].sum（歌手秒数）、songListen[].sum（歌曲播放次数）。周维度 weekData.listenTime 是“本周日均秒数”，不能当作周累计。

这证明官方存在 HTTP 获取聚合听歌数据的产品通道，但不证明网页统计一定进入它，也不说明其响应和 GetBar 可逐字段互换。API Key 是独立凭据；本项目现有 QQ Cookie 不能冒充 Bearer Key，没有为此要求用户重登或打开任何页面。远程 SKILL.md 的初始化命令仅作为文档内容阅读，未执行其中输出 Key 或修改 shell profile 的指令。

## 歌词卡 Type3 的实际点击与刷新链

重新检查正式 draw_cards 脚本，而不是把勋章 listen_song 的 0/6 与歌词卡 10 分钟混为同一个任务：

    https://y.qq.com/n3/client/pages/draw_cards/index.7ced2e79adce314b7a63.bundle.js
    bytes: 920423
    SHA256: d9db199d2c3134e488a6f80ae59dea93c0bbe087fa271a58e4330a99e8f22b5f

下列是 UTF-8 解码后零基字符位置：

| 位置 | 正式代码行为 |
| --- | --- |
| 9669 | ETaskTypeListenTask=3 |
| 797724 | Type3 未命中特殊任务分支，进入通用分支，先打开原 Btn.Scheme |
| 797862 | 歌曲列表非空时 500ms 后调用 playSonglist，传 songid 字符串列表和 hideLoading=1 |
| 800935 | 任务读取 GetTaskList 使用 GroupKeyType=PoolID、GroupKey=当前池、From=CardHomepage |
| 801991 | 歌曲来源 UnifiedHomepageSrv.GetSongList，SingerMid、TabID=song_sing、Order=1、PageSize=20 |
| 802902 附近 | visibilityChangeV2 页面重新可见时只刷新任务，不产生听歌完成报告 |

Type3 分支没有 CgiTaskReport、持续心跳、HTTP 播放会话或开始/结束报告；playSonglist 参数也没有歌词卡任务 ID、池 ID、ExtInfoStr、来源标签或完成凭证。这是网页对客户端的分发说明，本研究没有执行。不能用跳转任务 Type6 的 CgiTaskReport 模仿 Type3 听歌。

因此 Type3 也没有给现有 HTTP 处理器提供可直接补上的“漏报任务”步骤。读取歌词卡进度、GetBar 和勋章任务仍是三种不同观察，不能以其中一个计数替代另外两个。

## 本地读取器审查与已知实测状态

本节保留读取器最初版本的审查及观察结果；后续发现的真实响应身份、三种只读对照及最终硬校验，见下方“2026-11-29 账号归属专项验证”。当前代码已不再返回未绑定计数。

主代理新增 listening_report.py 及 11 项离线测试，全部通过。本研究代理只读审查：仅调用一次 GetBar，固定日参数，无重试、播放/统计/奖励方法；只输出受限计数及明确的未验证标记；未知字段、图表、文本、个人资料、令牌不输出。get_daily_listening_report 明确返回 account_binding_verified=false，比较函数同样保持该标记为 false；比较函数对下降计数保留可能重置语义，且始终 track_attributed=false、medal_verified=false，没有把聚合增量直接当作某首歌或勋章信用。未发现需要扩大发送范围的理由，本研究代理未修改代码。

主代理告知的初始独立查询为 listenTimeSec=0、listenCnt=0、activeHour=0。该摘要没有身份绑定证明；本记录不把它升格为已验证的本账号听歌账本。

## 第二次有界真实音频实验结果

2026-11-29，主执行代理完成第二个有界实验，执行进程正常退出（退出码 0）。所研究的问题是“真实消费后的单条网页统计，是否在服务端报告出现可观察变化”，没有重放此前 109 秒歌曲。本研究代理没有参与账号操作；以下由执行方提供并确认：

| 阶段 | 已确认结果 |
| --- | --- |
| 免费歌曲 | ID 201668266《蠢货》，元数据 210 秒 |
| 完整媒体实体 | 官方 CDN，2,564,352 字节 |
| 实际 PCM | 10,087,236 样本 / 48,000 Hz = 210.15075 秒 |
| 真实节奏消费 | 单调时钟耗时 210.922 秒，自然 EOF |
| 单条网页统计 | 仅发送 1 次原官方序列化统计；HTTP 200，reported_seconds=210，task_verified=false |
| 独立任务回读 | 立即、约 15 秒、约 60 秒，均 AchievedTimes=0、GotTimes=0、TotalTimes=6、Status=0；TaskID 与总次数未变 |
| 独立 GetBar 回读 | 三次均 listenTimeSec=0、listenCnt=0 |

没有增加 native/app 身份字段、没有伪造时长或 SDK 凭证、没有空报任务完成。结果仍然只验证完整媒体处理和单条统计传输，没有验证勋章听歌信用；观察窗口内 GetBar 也没有出现计数变化。三次零值不能排除匿名或未绑定报告，因此 account_binding_verified 继续为 false，不能据此声称已验证账号账本或断言以后永不异步入账。

该实验能力仍不得接入自动任务完成路径。需要新的正式记账或身份归因证据后再继续，不能通过重复发送统计、换来源/设备参数或扩大次数试错。主执行代理已完成本轮完整 QQ 回归：共 413 项，401 项通过、12 项旧浏览器用例跳过，无失败；新增读取器及其测试也已读回，UTF-8、Python AST、文档链接及空白检查通过。

## 2026-11-29 账号归属专项验证

主执行流程随后发现，真实 `GetBar` 响应确有 `userInfo.uin` 字段。仅有该字段还不足以证明数据归属，必须与现有登录账号在内存中核对；不能把测试 fixture 当成实号响应证据。以下均为各执行一次的只读查询，没有重放媒体、网页统计、任务报告或领奖。

| 有界查询 | 结果 | 归属判断 |
| --- | --- | --- |
| 原网页公共参数，仅将请求 `uin` 明确为当前保存账号 | RPC `0`，三项计数为零 | 返回身份与保存账号不匹配，未验证 |
| 同一显式账号请求，仅在局部公共参数新增真实 `qq` / `authst` | RPC `0`，三项计数为零，响应身份为零值或空值 | 仍未验证 |
| 保持相同业务参数，改用当前官方网页公共参数及各自真实 CSRF 计算，仍沿项目原传输 | RPC `0`，三项计数为零，响应身份为零值或空值 | 仍未验证 |

第二个变体的映射来自同一原始实现的 `auth/androidDevice.ts`（`buildAndroidComm`）及 `auth/musicuProtocol.ts`（`credentialCookieHeader`）：`qq` 与保存 UIN 同源，`authst` 与 Cookie 中 `qqmusic_key` / `qm_keyst` 同源。只使用已有真实会话字段，没有借用 `p_skey`、生成设备身份、增加原生客户端参数或猜测 `tmeLoginType` / `qqmusic_login`。这不是官方网页默认鉴权的证明，也没有修改全局 `_comm()` 或将该试验变成日常请求。

返回零身份不等于证明服务完全匿名，也不能据此判断整个 QQ 登录已失效；它意味着该响应无法满足当前账号归属核验。先前三个零值仍只是不确定归属的报告内容，不能据此宣称本账号没有听歌流水。

第三个对照来自当前 `ryqq_v2` 实际引用的 `https://y.qq.com/ryqq/js/vendor.chunk.ef7c4b48b7b99ac2c352.js`：`cv=4747474`、`ct=24`、`platform=yqq.json`，旧 `g_tk` 使用 `skey → qqmusic_key`，`g_tk_new_20200303` 使用 `qqmusic_key → p_skey → skey → p_lskey → lskey`。账号选择及 Cookie 解码按同一源码核对，并先在内存确认选中账号与现有保存账号一致；没有使用原生设备参数。该资源以匿名 HTTP 重取，723,392 字节，SHA256 为 `bc3bc1d4d9edd9dc78ee40177f9b6b05881572630e9f9a66a51b7ae958d22228`，与本地公开缓存一致。

这只是官方网页公共参数对照，不是完整网页传输复现：当前官网另有浏览器签名、加密及 `musics.fcg` 转发链，本次仍保留项目原 `musicu.fcg` 传输。公开脚本尚无 `GetBar` 网页调用点，不能凭此宣称该服务正式支持此网页通道；也不把客户端来源或设备身份轮换作为后续试错方式。

读取器随后收紧为：保持原只读请求，返回计数前严格核对保存账号与响应身份；缺失、零值、布尔、浮点、非十进制或不匹配时返回统一脱敏错误，不再向上层提供未绑定计数。成功绑定时也只确认聚合数据归属，不能确认单曲或勋章信用；比较器还要求两侧的绑定标记严格为 `True`。不输出账号值、Cookie、Token 或完整响应。

更新后的读取器离线用例为 16 项，全部通过；完整 QQ 回归共 418 项，406 项通过、12 项旧浏览器用例跳过。没有将上述失败或未绑定查询加入每日自动完成路径，也没有为本轮研究重复发送音频统计。

原始映射源码：

    https://github.com/yakult-green-tea/qq-music-api/blob/main/src/services/auth/androidDevice.ts
    https://github.com/yakult-green-tea/qq-music-api/blob/main/src/services/auth/musicuProtocol.ts

## 公开源完整性

| 来源 | Git blob / SHA256 |
| --- | --- |
| listeningReport.ts | blob 0dcd27912c4480857b5ab764794c5a6fd6bd7691；SHA256 3f69878346584f631eec8393e4be411965627b5cd54881e91602646c14bb5d30 |
| listeningRank.ts | blob 5cea7875f0d4be85f7952e74c1c37c8ef5bfa536；SHA256 4bb4183333bc8c07ee51383b5951c848af5d324d2e2f9a3316b0a46f7cf151a1 |
| qqmusic-skills/me.md | blob 5ff28a4a997c9ceb1ed8777ff3da4c5bf61c52f7；SHA256 5cd0f5b2aaf3b54900032a0c71cb9b58966e0ab38213542dcdd9568bec3c1c6c |
| qqmusic-skills/SKILL.md | blob ee48f5002607efe0d0b9d6054a485c79f4e0f61d；SHA256 a63779fde9788f8a70e4aec8e1b709368e1a41d9004197e875e0b91682193de9 |

这些源码可明确区分“有了新的服务端读取观察”与“已经找到受支持的听歌写链”。目前后者及 GetBar 身份绑定仍没有充分公开证据，不扩大报告次数或通过来源/客户端/设备参数试错。

## 2026-11-29 官方网页加密只读传输实验

新增实验性 web_rpc.py 与 web_crypto_runner.js，只允许同一公开 RPC 入口中的 GetBar 和乐迷列表读取，并将乐迷列表作为传输对照；不接受其他方法或参数，也不发送播放、广告、参与、领奖或任务报告。加密 runner 仅收到构造加密所需的请求载荷或响应密文，不接收 Cookie；官方公开资源和其中隔离出的安全模块均按 SHA256 固定校验，执行环境禁用动态代码生成并只提供加密所需能力。

离线合成验证确认固定资源可生成请求签名/密文并完成请求和响应往返，演示报告 networkAttempts=0；新增 5 项只读白名单、账号绑定、响应投影、Cookie 隔离和请求边界测试全部通过。2026-11-29 使用当前保存会话只发起一次合并只读请求。客户端返回通用 HTTP 读取失败；由于安全错误处理没有保留响应状态、响应头或响应体，具体原因无法判定。没有跟随跳转或重试，因此没有得到可核验的控制 RPC、账号绑定或听歌计数结果，也不据此判断服务状态。QQ 专项回归共 443 项，431 项通过、12 项旧浏览器测试跳过。该实验仍未接入自动任务路径，也没有触发任何写操作。
