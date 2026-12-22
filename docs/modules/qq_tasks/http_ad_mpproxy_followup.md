# QQ 音乐广告纯 HTTP：音乐推与小游戏 SDK 补核

研究日期：2026-11-29，Asia/Shanghai。静态研究阶段只用匿名 HTTP GET 获取官方公开 HTML / JavaScript，并分析缓存；主执行流程后续的账号只读对照及字段确认另列在第 6 节。本研究子流程没有账号请求。没有浏览器、电脑 UI、QQ 客户端、本机 API 或 bridge 执行；没有请求广告、素材播放、曝光、点击、统计、领奖或勋章条件上报。没有生成设备证明、签名或广告完成凭证。

## 结论

`mp_reward_light` 的真实入口属于“音乐推”独立 SPA，确有新的 `mpproxy/v2` HTTP 业务接口。不过沿当前生产包闭环后，免费点亮的广告仍由 UniSDK 请求和展示；业务领奖的 `verify_msg.verify_str` 来自实际奖励视频完成事件，不是活动查询接口返回值。

因此本轮新增了明确的接口位置、参数来源和事件门槛，但没有得到可实现为纯 HTTP 广告自动完成的完整链。本轮没有新增 `http_ads.py` 或宣称该任务可自动执行。结论只针对下列已核对版本，不推断服务端或其他版本不存在 HTTP 广告协议。

## 1. 公开生产资源

真实任务跳转地址仅保留公开来源及路径：`https://y.qq.com/tmead/promotion/h5/fans-medal`。查询参数、片段及账号值不进入本记录。页面标题为“音乐推”；加载网页音乐 / 视频播放器只证明页面具备媒体组件，不能证明奖励广告可在 Web 上获取凭证。

本轮缓存位于 `C:/Users/xinmu/AppData/Local/Temp/qq_http_ads_public_v2_20261129`，以下哈希均为匿名下载原始字节 SHA256。源码偏移为 Python 解码 UTF-8 后的字符索引，仅用于定位该版本。

| 公开资源（公共前缀为 `https://y.qq.com/tmead/promotion/h5/`） | 原始字节数 | SHA256 |
| --- | ---: | --- |
| `fans-medal` | 3375 | `c85557d45c0af9ee7fb22107559880824e1e1386aca82e09fc6e2bdd885fa086` |
| `assets/main-CmHWCBjm.js` | 539901 | `ff17ce6868c846cceb3a89c15c4e29ed19bdba1746a952f976b4c4c904e79953` |
| `assets/index-C-3KmhYq.js` | 6721 | `e8436e5a895a298bc39bb374aa4d291c24e0711c5b3b71cb73a56914112bdada` |
| `assets/typing-oyIaK8G-.js` | 10017 | `61e68e15e8d74f50bc6165be0c0a5066617330e452137a1372a27c7bbcf899fa` |
| `assets/index-h8rkIxoq.js` | 28650 | `a5e4b659e5e423a7a2dff9088619ddafaace16fce9ec55f5b957cf617391a5b0` |
| `assets/index-CIopzbVW.js` | 80523 | `820353c3db9daedd01749bcbeb8426afd165bd121e71dd5b8cf0be7f047a936f` |
| `assets/index-BAH-1WAP.js` | 3245 | `9df539a1d7b57eeab7684cc2d60cc33e21a5d8dc18849bd033fa3be51aacb25b` |
| `assets/FreeLight-VsK3pT4h.js` | 3990 | `11cb0a8ffb444fd69c454fa168a27d4ef126448a1b88bc6b88f011252aa0472e` |
| `assets/vendor-utils-DTaqGefU.js` | 49465 | `d4daf512cbbc313f9d2bef32e83f9e7495ace728e48eb186085961288c261669` |

另核对公开音乐库 `https://y.qq.com/lib/commercial/h5/music-2.4.0.min.js?max_age=2592000&v=20240709`：201570 字节，SHA256 为 `63b45d794666e6df7e378e2d84afaff7736d016232a2698fe954f55c8c4fafb9`。缓存名为 `promotion_music_2.4.0.public.js`。

`promotion_free_light_manifest.json` 保存本轮免费点亮相关 chunk 的公共 URL / 文件名 / 字节数 / 哈希；此目录没有账号 Cookie、UIN、Token 或完整账号响应。

## 2. 歌手任务到免费点亮页面

歌手页 `star_detail.723eafafb400ec2d225d.bundle.js`（上一轮已核验哈希见 `http_ad_followup.md`）中，`MP_REWARD_LIGHT` 映射至 `Wa`，约偏移 `1084558` / `1054412`，与常规广告的 `fi` 分支不同。`Wa` 主要打开真实任务跳转；其可选 `NeedReportCondition` 上报不等于广告观看凭证获取。

音乐推主包约 `315357` 将 `/fans-medal` 路由到 `index-C-3KmhYq.js`。该 chunk 的实际页面导出为 `ie`，内部组件 `te` 的免费路径：

1. 从路由读取实际 `singerId`；`heat` 存在时进入另一条付费点亮路径，本轮不执行。
2. 调用 `typing` 导出的 `p` / `q`，分别读取 `/GetFreeRecommSongBySingerId` 和 `/GetUserFreeLightInfo`。前者以真实 `singer_id` 查询推荐点亮歌曲；后者读取用户免费点亮历史。
3. 若用户已有免费点亮记录，设置 `light_auto=1`；依据歌曲 `has_light` 选择 `FreeLightDetail` 或 `FreeLightDefault`。
4. 主包约 `294054` 的详情路由加载 `index-CIopzbVW.js`；约 `296709` 的默认路由加载 `index-h8rkIxoq.js`。默认页展示歌曲信息并导航至详情，不产生广告完成 Token。

`light_auto` 不是服务器完成标志。详情 chunk 约 `69751–69853` 读取该参数后，等待广告预加载结束并调用 `preCheck`，仍继续实际广告分支。它不能作为免广告领奖依据。

也已补核未自动展示时的手动“点亮”按钮 `index-BAH-1WAP.js`：点击函数 `E` 先调用同一 `/CheckParticipateFreeLight`，再执行 `t({adType:o.FreeLight,...})`；这里的 `t` 仍为主包 `xd`。奖励成功回调 `D` 将收到的 Token 作为 `typing.f` 第二参数，仍是同一凭证提交路径，没有额外 Web HTTP 广告分支。

## 3. HTTP 业务接口与真实凭证来源

### 业务请求封装

主包 `qa`（约 `266872`）的 Axios 基址为 `https://tmead.y.qq.com/mpproxy/v2`，带 Cookie；`za`（约 `269646`）默认使用 POST。以下均为源码发现的接口形状；静态研究阶段没有账号请求，主流程后续对用户历史 getter 做了两次有控制只读对照，并各读取一次推荐歌曲、单曲活动、用户单曲信息，见第 6 节。

`typing` chunk 中与此入口直接相关的包装：

| 包装 / 接口 | 字段来源 | 性质 |
| --- | --- | --- |
| `X` → `/GetFreeRecommSongBySingerId`，约 `7223` | 入口实际 `singer_id` | 推荐歌曲信息读取 |
| `P` → `/GetUserFreeLightInfo`，约 `7320` | 登录会话 | 用户历史信息读取 |
| `l` → `/GetFreeLightInfoBySongId`，约 `5213` | 查询得到的实际 `song_id` | 活动信息读取 |
| `m` → `/GetUserFreeLightInfoBySongId`，约 `6016` | 实际 `song_id` | 用户单曲参与信息读取 |
| `u` → `/CheckParticipateFreeLight`，约 `5467` | `song_id`、当前场景、可选真实团队 ID | 参与前检查，不能视为广告完成或领奖 |
| `f` → `/ParticipateFreeLight`，约 `5697` | 实际 `song_id`、真实广告回调凭证、当前用户及上下文 | 奖励提交 / 状态写入；本轮未请求 |

`f` 构造 `verify_msg`，其中包含 `seq_no`、`uid`、`verify_str`。`verify_str` 是 `f` 的第二个参数，不是这里计算出的签名，也没有从查询接口派生的后备值。随机请求关联序号不能替代该广告凭证。

主包约 `376834` 定义 `X-MP-TRACEID`、`X-MP-SOURCE`、`X-MP-REPORT`、`X-MP-User` 等头名。请求拦截器按运行环境、广告上下文及当前登录状态填充；客户端分支在显式需要签名时另调 `tmeAdSignature` bridge。头名公开不代表允许编造 QIMEI、用户、客户端来源、签名或广告完成凭证。没有据此实现或请求签名。

### 广告到领奖的调用闭环

详情 chunk 开头将 `main` 的 `aS` 导入为 `R`、`aT` 导入为 `U`；主包导出表中，`aS` 实际为 `xd`，`aT` 为广告类型枚举 `Ce`。`typing` 的 `c` / `d` 分别导入为 `Ne` / `qe`，对应检查和参与接口。

约 `66478–67400` 的详情业务先执行 `Ne({song_id})`，通过后执行 `R({adType: U.FreeLight, ...})`。只有 `onRewardSuccess` 收到凭证，才将其传入 `qe(songId, token, user.uin, {})`，然后提交参与请求。

主包的 `xd`（约 `519036`）明确区分广告生命周期：

- 广告位由 `Dc`（约 `391245`）选取当前操作系统的 `FreeLightRewardIOS` / `FreeLightRewardAnd`，公开常量为 `30260101` / `30260102`。广告位 ID 本身不是可领取凭证。
- 预加载走 `ys`（约 `277097`）→ `Kt.reqRewardAd`。展示走 `Fs`（约 `277240`）→ `Kt.showRewardAd`。
- `ys` 虽会返回初次广告请求响应里的 Token，但 `xd` 只将其真值用于预加载状态；没有把它赋给领奖使用的完成 Token，也没有直接用于 `verify_str`。
- `fs.Finished`（事件 `5`）从真实事件对象保存 `token`；`fs.Close`（事件 `3`）时，只有已保存非空 Token 才调用 `onRewardSuccess`。缺失则 `onRewardFail`，并不使用等待时长、请求成功码或随机串替代。
- `onRewardSuccess` 将同一 Token 传至 `/ParticipateFreeLight` 的 `verify_msg.verify_str`；因此该 HTTP 领奖端点依赖上游真实广告凭证。

`Kt.reqRewardAd` / `Kt.showRewardAd` 向下经过 `Jt` → `Ht` → `qt`。`qt`（约 `197538`）尝试取得 `window.UniSDKJSB`，通过 `unisdkscheme` 初始化；`send`（约 `198559`）最终调用 bridge 的 `callHandler`。没有发现该分支在缺少 bridge 时改走 HTTP 广告分发、Web 播放和凭证兑换；缺少 bridge 的行为是失败返回。

### 可供单次账号读取评估的最小请求形状

优先预检可使用源码实际的 `POST /GetUserFreeLightInfo`，请求体为空且不设置 `Content-Type`；它读取 `has_free_light_record`，不执行广告、参与或领奖。Cookie 只能使用当前已有真实会话，不另取客户端凭证。此处记录源码形状；主流程后续的失败及成功对照见第 6 节。

- 基址：`https://tmead.y.qq.com/mpproxy/v2`；网页来源 `https://y.qq.com`，公开 Referer 为 `https://y.qq.com/tmead/promotion/h5/fans-medal`。
- `X-MP-TRACEID` 是普通请求关联 UUID，不是广告证明。
- `X-MP-SOURCE` 使用 `Ke` 枚举：客户端 `1`、非客户端非 iOS 网页分支 `3`、iOS 网页 `4`，不能与独立遥测 `Xe` 枚举的 `AndroidH5=4` 混用。
- `X-MP-REPORT` 为 JSON，包含入口实际 `adtag` 与 `search_id`；未提供时均空串。主包约 `410933` 明确将 `window.adtag` 初始化为入口 `adtag` / `ADTAG` / `ad_tag` 或空串。
- `X-MP-User` 为 URL 编码 JSON：`uin` 只能取真实现有用户值（网页初始化也允许尚未知晓时的空串）；`dev.app_ver` / `dev.qimei36` 无真实来源时按官方网页 fallback 留空，不能填造客户端、设备标识。
- 不发送 `X-MP-Req-Signature` / `X-MP-Req-Nonce` / `X-MP-Req-Timestamp`；当前 getter 未启用签名选项，主包拦截器也仅在客户端且显式需要签名时调用原生签名桥。

另一只读入口 `/GetFreeRecommSongBySingerId` 的 JSON 仅为真实 `singer_id`；不要把它与无请求体的用户历史接口混合。接口响应应检查外层业务码及实际存在的 `data.ret_code` / `data.retCode`，不凭 HTTP 200 判断可领取。已登录与已在音乐推注册是不同状态：源码区分 `UnLogin=10003` / `ProxyUnLogin=-9001027` 和 `UnRegister=10005` / `ProxyUnRegister=-9001043`。取得其中任一码都不能改用空广告凭证提交参与。

### 空 POST 的构造差异与网页登录准备

`typing.P` 只传 `url` 和 `more`，没有 `data`。`vendor-utils` 约 `18763` 默认优先使用 XHR；其 XHR 适配器约 `28269–28283` 对 undefined 请求体调用 `setContentType(null)`，约 `29076` 执行 `send(o||null)`。因此这个 getter 的官方网页形状是无请求体、无 `Content-Type`，不是空 JSON，也不是空表单。

离线构造检查仅对 `example.invalid` 创建 Request 并运行 urllib 的请求准备步骤，没有网络发送：`data=b""` 会自动得到 `Content-Type: application/x-www-form-urlencoded` 和 `Content-Length: 0`；`data=None, method="POST"` 不添加 `Content-Type`，底层 HTTP 仍可计算零内容长度。实际有控制对照见第 6 节。JSON getter 则应保留与其真实 JSON 请求体对应的类型，不能把此处例外扩展到所有接口。

音乐库约 `65630` 在非客户端网页设置固定公开标记 `music_ignore_pskey`，Domain 为 `y.qq.com`、Path 为 `/`；它不是账号认证或广告证明。主流程只在内存确认现有 Cookie 已有非空该标记，没有添加或替换。这个标记不是两次对照间的新变量。

主包约 `411407` 的网页初始化调用 `initUserStore(false)`，约 `270869` 并发读取 `/CheckLogin` 和 `/balance`；`CheckLogin` 存储前端用户资料。路由展示未等待此初始化完成，mpproxy 头也可直接通过 `Music.userGetUin()` 使用现有 Cookie；没有发现 getter 必须先交换额外认证令牌的证据。本研究没有调用这些账号接口。页面 `outsideLogin=1` 只是网页登录流程配置，不证明需要重新登录。

此处 mpproxy 使用独立 Axios 实例，不经过 `Music.ajax`，不要额外加入该库自己的 `comm`、`g_tk` 或平台字段。Axios 默认 XSRF 同源规则也不能推成跨源必需头；网页 `y.qq.com` 与请求 `tmead.y.qq.com` 的源不同。没有证据将此前返回码归因于 UA，不据此伪装客户端来源、设备或原生签名。

### 推荐歌曲与单曲 getter 的字段白名单

下表的路径以原始成功 JSON 外层对象为起点：`data` 是业务载荷。字段来自当前官方消费者源码；主流程后续对部分字段做了只读存在性和类型确认，范围见第 6 节，其余字段仍仅为静态证据。字段缺失或类型不符应返回未知，不使用前端的真值判断、`+value || 0` 或缺省值制造状态。

| 只读接口 | 可保留的原始响应字段路径 | 官方消费者定位 |
| --- | --- | --- |
| `/GetFreeRecommSongBySingerId` | `data.song_id`；`data.has_light` | fans chunk 约 `5336–5662`，选择歌曲及详情 / 默认路由 |
| `/GetUserFreeLightInfo` | `data.has_free_light_record` | fans chunk 约 `5662`；第 6 节成功对照确认该字段为 true |
| `/GetFreeLightInfoBySongId` | `data.light_info.participants_num`；`data.light_info.song_light_achieved` | detail chunk 约 `69424–69751` |
| 同上 | `data.light_info.curr_activity.status`、`.create_time`、`.end_time`、`.rounds_in_real`、`.stage_light_achieved`、`.stage_light_target` | detail 约 `67628`；FreeLight 模型约 `1400`、`2230–2440`、`3226–3800` |
| 同上 | `data.light_info.last_lighted_stage_record.is_highest`、`.is_fastest`、`.cost_time` | FreeLight 模型约 `2877–2990` |
| `/GetUserFreeLightInfoBySongId` | `data.remain_ad_view_count`；`data.rank`；`data.level_up_number`；`data.user_ranking_info.contribute_count` | detail 中 `Ye` 对应 typing 的导出 `k`；约 `61361–62377`、`68892` |

建议只输出下列白名单的数值、布尔或 null，并按实际字段逐项验证：

- 正数 ID：`song_id`。只可把验证通过的真实返回 ID 用于后续查询，不接受任意 URL、片段或账号字段。
- 非负整数：`participants_num`、`song_light_achieved`、`create_time`、`end_time`、`rounds_in_real`、`stage_light_achieved`、`stage_light_target`、`cost_time`、`remain_ad_view_count`、`rank`、`level_up_number`、`contribute_count`。这里允许零只表示可安全记录该数值；计算进度时 `stage_light_target` 必须大于零。时间字段在源码中按秒乘 1000 使用，不输出未经验证的日期字符串。
- 枚举：`curr_activity.status` 仅接受 `0..5`：Unknown、WaitAudit、AuditFailed、Ongoing、Finished、Expired（FreeLight 模型约 `1400`）。活动 Ongoing 不等于当前用户可领奖。
- 严格布尔：`has_light`、`has_free_light_record`、`is_highest`、`is_fastest`。源码真值用法不证明线上一定为布尔；字符串 `"0"` / `"false"`、数字及容器不得按布尔输出。

数值建议限定为不超过 `2^53-1` 的整数且排除 Python bool；实际多个字段已确认在线上以字符串返回，解析只允许有界 ASCII 十进制数字串并再次验证范围，不接受符号、空白、指数、小数、NaN 或 Infinity。源码一元 `+` 的接受范围更宽，不照搬其对空串等的转换。尚未确认类型的字段也不应强行转换。成功码应单独按严格数值零解析，不使用这个载荷数字字符串转换规则。

不保留 `curr_activity.content_info`、`user_ranking_info.recommendationMedal`、头像、昵称、singer/user schema、跳转地址、完整对象或未知字段。`GetUserFreeLightInfoBySongId` 的字段位于业务载荷直接子级及 `user_ranking_info`，没有发现 `user_participate_info` 包装；详情中另一分享查询的 `has_lighted` 也不是该 getter 的已证实字段。

## 4. 当前小游戏 SDK 的补核

从金蛋 / 摇钱树 / 农场当前公开 HTML 追到两份生产 SDK，均为匿名 HTTP GET：

| 公开文件（前缀 `https://game.y.qq.com/tmegames/common/`） | 原始字节数 | SHA256 |
| --- | ---: | --- |
| `tmegame-ext-gift-qm-v9.6.7-7f065c4a-release.js` | 599693 | `6f9f0ea44ad529707ed3149d34812e1769dfd9b428354262aac86d5601bc1011` |
| `tmegame-ext-money-qm-v7.0.30-1fb8c1b5-release.js` | 421181 | `9ce9a5f934c4eb860bb0edca64a52db783f7c0562c1beed53e39be1019db50ac` |

Gift 包约 `583600` / `584600` 的 `loadVideoAd` / `showVideoAd` 仍为 `reqRewardAd` / `showRewardAd`，以实际事件 `5`、事件 `3` 和事件 Token 判断完成；Money 包约 `48000–50000` 的对应包装相同。Gift 的默认 Web 广告方法使用 `ht`（约 `56612`）抛出未实现错误，不是 HTTP 后备适配。

Gift 包约 `593000` 的 `videoAdRewardReceiveReport` 调用 `invoke(receiveReward)`，仍走 UniSDK bridge。它不是新发现的公开 HTTP 凭证兑换接口。`getPosIdFromAdToken` 只是拆解既有 Token 的广告位字段，既不生成也不验证完成凭证。

这些 SDK 也包含图文广告回调门槛和原生跳转回调；本轮没有把普通网页导航、等待时长或可获取媒体文件解释为广告完成。优量汇 H5 普通广告网络与激励视频 bridge 的既有区别，见 `http_ad_followup.md`。

## 5. 实现边界与下一条有价值证据

现有证据足够把 `mp_reward_light` 与普通“访问页面即可上报”区别开来，也足够避免把 `light_auto` 当成完成标志。不能以空凭证试领奖、仅靠 HTTP 200 计完成，或重新启用旧版空动作条件上报。

若继续推进广告纯 HTTP，新的有效证据应当是：当前任务适用的官方 Web 激励 SDK / 源码中存在完整的 HTTP 广告请求、真实媒体消费、合法播放回执和服务端凭证签发链，并可用独立任务进度读取确认到账。重复公开入口 GET、重复空任务上报或尝试生成宿主凭证不能补足这条链。

## 6. 主执行流程的真实只读对照及字段确认

2026-11-29，主流程使用现有保存会话对 `POST /GetUserFreeLightInfo` 做两次有控制只读对照。请求使用真实账号值；设备信息按网页 fallback 留空，网页来源标志为 `3`；没有发送原生签名头。认证请求拒绝重定向，响应读取有大小上限，没有自动重试。本研究子流程未发送账号请求。

第一次以 urllib `data=b""` 发送空请求体，自动附带了表单 `Content-Type`。实际结果为 HTTP `200`、外层 `ret_code=200003`；该次是业务失败，未取得可确认的历史状态。

在核对第 3 节官方 XHR 行为后，第二次只改为 `data=None, method="POST"`，保持同一会话、Cookie 和其余请求头不变，明确不设置 `Content-Type`。实际结果为 HTTP `200`、外层 `ret_code=0`、`data.ret_code=0`，并确认 `data.has_free_light_record=true`。这个不带 `Content-Type` 的空 POST 对照成功，支持此前失败与空请求构造差异有关的解释。没有新增 Cookie 标记、刷新登录、调用本机 API 或改造设备凭证。

在当前官方公开缓存及主包错误枚举中仍未找到 `200003` 的通用语义；这一次对照不能将其普遍定义为 Content-Type 错误，更不能解释成登录失效、未注册或缺少原生签名。源码另有明确登录错误 `10003` / `-9001027`、未注册错误 `10005` / `-9001043`，它们不能与第一次返回混为一谈，也没有因此要求重新登录。

响应检查还需防止前端宽松默认造成假完成：外层必须有严格数值成功码；存在的内层 `data.ret_code` / `data.retCode` 也必须成功，内层零码不能覆盖外层失败。缺码、类型错误、相互冲突或缺少历史字段均不能按“没有历史”或“可以领奖”处理。

成功只证明现有 HTTP 会话可读取该历史字段以及已有免费点亮记录；不证明广告已观看、本日剩余次数、任务已到账或奖励可领取。两次对照均没有调用参与、广告生命周期、领奖或条件上报。账号值、Cookie、用户头及完整响应均未写入记录或输出；没有将本研究结果作为广告自动完成接入日常任务。

随后主流程从已选勋章实际 `mp_reward_light` 入口取得真实 `singerId`，各做一次以下只读请求。三者均为 HTTP `200`、外层 `ret_code=0`、`data.ret_code=0`：

- `/GetFreeRecommSongBySingerId`：确认 `has_light=true` 和 `valid_song_id=true`；实际歌曲 ID 未输出。
- `/GetFreeLightInfoBySongId`：确认 `data.light_info.curr_activity.status=3`；`participants_num`、`song_light_achieved` 及 `curr_activity` 下的 `create_time`、`end_time`、`rounds_in_real`、`stage_light_achieved`、`stage_light_target` 实际 wire 类型均为字符串。只记录类型，没有输出或编造这些数值。
- `/GetUserFreeLightInfoBySongId`：`remain_ad_view_count`、`rank`、`level_up_number`、`user_ranking_info.contribute_count` 实际 wire 类型均为字符串。只记录类型，没有输出或编造这些数值。

状态 `3` 在当前官方枚举及文案中为 `Ongoing` / “点亮中”；当前值不是源码定义的 `Finished=4` 或 `Expired=5`。源码约 `67628` 还会在 `status===Ongoing` 且转换后的 `end_time` 非零时计算 `max(end_time*1000-now,0)`；所以不能仅靠 Ongoing 推断尚有剩余时间或当前用户可参与。次数字段的字符串存在性也不代表其值大于零。

三次读取未调用 `/CheckParticipateFreeLight`，也未进入广告、参与、领奖或条件上报；完整响应未保留。已证实纯 HTTP 能读取这些活动 / 用户状态，仍未证实纯 HTTP 可获得合法广告完成凭证。

## 7. 2026-12-03 抓包交叉核对

对用户提供的 `qqmuaic.zip` 做了只读筛查。压缩包包含 1,662 个请求/响应记录，混有 QQ 音乐及无关域名流量；筛查只按 QQ 音乐域名归类，没有将原始请求头、Cookie、令牌、设备标识或账号响应保存到项目。

这批记录再次显示音乐推的只读活动查询、参与前检查、广告投放和参与提交各处于不同阶段。参与链依赖广告 SDK 事件提供的动态验证凭证；抓到的广告素材/投放响应、HTTP 200、遥测请求或参与预检都不能证明观看完成或奖励到账。另一个广告任务列表响应的列表为空。抓包没有补足可信的激励广告完成凭证链，也没有发现可直接加入免费自动任务分发的新动作；现有 `music_promotion.py` 仍只查询历史，现已挂到状态刷新界面作为独立只读诊断。

因此没有新增广告请求、参与/领奖代码，也没有把这些广告流程接入自动调度。QQ 任务页仍保留官方音乐推入口；用户从该入口返回时会触发一次延迟状态刷新，只有任务列表回读的实际进度决定任务状态，历史 getter 仅作独立诊断。原始抓包包含会话凭证及账号/设备标识；若该会话仍有效，建议撤销并重新登录。
