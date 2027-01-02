# 福利签到模块

侧栏「每日任务 → 福利签到」。汇总已接入的第三方签到、奖励脚本与平台账号连接，统一在一个页面里配置账号、执行任务、查看日志与最近结果。酷狗与网易云原稿已有的广告、视频、翻倍与抽奖任务已恢复，配置中可分别开关；脚本撰写者和脚本库的推广、引流、署名与面板文案仍不显示（见下文「脚本内撰写者广告的处理」）。

侧栏「一键签到」包含本页所有已配置且开关开启的任务。配置请求排队较久时，会先启动已就绪项，迟到项读取完成后继续补派；真正超时会列出原因。启动请求需等后台确认，执行期间逐个平台查询至完成，左侧选中哪一个平台不影响其余任务的跟踪。11 个福利平台各自在后端独立线程中并行执行；微博超话、吾爱破解、百度贴吧也改为每个平台一条独立线程（`signin-<平台>`）并行执行，互不等待，较晚就绪的平台立即启动，已在运行的平台不重复启动。

微博铁粉模式会单独核实「帖子已赞」与当天「博文互动已完成」。旧的点赞完成缓存和接口回包中的客户端来源不再证明铁粉任务完成；帖子状态或铁粉进度未确认时会保留失败原因，不写入当天完成标记。这些检查经过离线测试，不能据此认定真实账号的手机端任务已成功。

## 平台一览

2027-01-02 接入更新：福利平台新增 **电信AI奇遇**（`telecom`）和 **快手**（`kuaishou`），共 11 个福利平台。沿用现有配置表单、账号保密、一键执行开关、每平台后台线程、日志和结果缓存，无需单独运行附件。按用户最新要求，抖音福利入口已撤下，后续新增接入仅推进快手。既有抖音粉丝团、共享账号库、账号与配置保留。快音附件未注册为本次新增平台，也不用于推导快手的登录与任务协议。

- **雨云**：更新附件《雨云新签到接口+新验证码接口.py》的 `reward=point/ticket`、`cap_token` 格式。可填自行完成验证后获得的有效凭据；旧验证码服务配置保留存储，停止自动请求。新服务为计费挑战求解，不属于本项目免费执行范围。签到状态与余额分别回读；余额增量单列，附件没有本次精确奖励金额回执或关联积分记录，积分奖励和券库存均保留未核验。操作记录按账号哈希保存在 `data/welfare/rainyun_<哈希>.json`：签到按服务端日期（缺失时用北京时间）请求前落盘，同日结果未确认时跨次运行也不重复提交，明确拒绝可解除；提现受理或响应未知时持续保留同账号、金额与渠道的待确认记录，跨日或改配置也阻止重复申请。当前缺少提现记录查询协议，积分扣减不认定现金到账。
- **电信AI奇遇**：新增“官方活动短信登录”，采用官方移动站实际手机号组件的短信接口；先勾选用户协议，再由用户点击发送、填写验证码并登录。**入口已接入，真实短信送达与完整活动登录仍待验收**，详见 [短信核验记录](telecom_sms_findings.md)。也可填写 `手机号#密码[#真实AndroidID]`，或导入已有会话 JSON。中国电信 App 扫码目前为**官网扫码诊断入口，AI奇遇活动登录尚未接通**：用户真实扫码已到官网回调，但返回 HTTP 412；官网身份到活动会话的兑换也尚未证实。两种入口都只有 AI奇遇会话、同手机号、只读积分和保存回读核验通过才报告保存成功。支持后台登录与会话刷新、身份核对、活动/积分/创作额度查询和已有中奖话费领取。创作、积分抽奖、话费兑换独立开关默认关闭；附件没有明确的静音输出、实时成本和免费积分来源协议，开启后仍保留待办，不生成内容或消耗不明资源。这里的自动续期指登录会话刷新。
- **快手**：根据新增附件接入普通版、极速版已有 App 会话的金币与现金余额查询。配置「App 活动会话」填写真实会话的 Cookie 或每行一个的备注#Cookie，需含实际的 userId、kuaishou.api_st 和 kpn；不填写原脚本的额外字段。按钮「查询账号与余额」和刷新均只读；缺失余额字段不记为零，余额总数不认定新增奖励，响应未返回账号 ID 时不认定身份已核实。此功能已接入代码并经过离线替身测试，尚未使用真实 App 会话验收。官网 HTTP 扫码和独立「手机号登录」的完整链仍未接通：用户实际短信登录后的账号核验收到 HTTP 200、业务码 50，未保存账号，不绕过官方请求校验。仅匿名取码曾实测成功，短信未知结果不自动重发、不自动注册。宝箱、看广告、搜索广告及精彩直播需要真实播放和官方完成凭据，保留待办；附件未提供独立签到。详见 [App 活动接入记录](kuaishou_activity_findings.md)与[登录核验记录](kuaishou_qr_findings.md)。
- **抖音福利**：按用户要求撤下普通版身份核验适配与福利入口，抖音极速版金币、现金福利也不再列为本轮接入目标。原福利配置保留存储，不参与福利平台枚举或一键执行；已有粉丝团和共享账号功能保持原样。
- **WorkBuddy**：复用「AI多账号与反代 → WorkBuddy → 导入多账号」和已有 AI 签到入口，支持多行 `token#uid#备注[#refresh_token]`，无需在福利页重复添加。导入时核对账号身份，签到后独立查询签到状态及积分余额。详见 [AI 签到说明](../ai_checkin/README.md)。

离线替身回归与真实 HTTP 验证分别记录：快手修复后的取码入口已通过一次匿名取码并立即取消；电信用户已实际扫码并推进到官方授权回调，白名单兼容修复后，最新用户截图确认官网回调返回 HTTP 412，活动登录仍未接通。尚未确认新增平台的完整登录链或本次奖励到账，详见各扫码核验记录。

| 平台 id | 页面名称 | 来源附件 | 凭据格式（配置框里填写） | 基础任务 | 广告任务与限制 |
| --- | --- | --- | --- | --- | --- |
| `kkidc` | 白嫖服务器 | `白嫖服务器_签到.py` | Cookie，每行一个，可写 `备注#Cookie` | 每日签到、读取积分记录 | 无（原脚本无广告逻辑） |
| `gpt456` | GPT 中转站 | `gpt中转站每日自动签到白嫖50算力.py` | `username----password`，每行一个（也支持 `::` / `&` / JSON 数组） | 每日签到领 50 算力、已签自动跳过 | 无 |
| `rainyun` | 雨云 | `雨云新签到接口+新验证码接口.py` | API 密钥；或 `备注#用户名#密码`；需要验证时提供有效 `cap_token` | 每日签到（积分/券）、独立回读、积分自动提现（仅账密模式） | 不调用计费挑战求解服务，旧配置仅保留 |
| `bing_rewards` | 必应积分 | `必应积分助手_v1.4.1.py` | Cookie 每行一个，可写 `备注#Cookie`；推荐点「快捷登录（必应）」自动写入 | 每日搜索、每日集、问答、每日精选任务、每日签到、自动领取待领积分 | 无（原脚本无广告逻辑，精选任务为必应官方任务） |
| `cmcc` | 中国移动 | `移动签到脚本 cmcc_checkin.py` | `app_token` + 手机号 + 省份 / 地市编码 | 签到、`domark`、领取累计 / 连签奖励 | 无 |
| `kugou_elder` | 酷狗免费版 | `酷狗免费版.py` | `备注#token#userid#mid#dfid#devid` | 签到；3001 兑换专区、1105 定时领取、1108 四餐补贴、23 听书、1101 听歌、3003 登录、1129 听歌时长 | 已恢复 45 应用推广、9 刷创意视频、1107 抽奖及广告换机会、1164 试玩流程、`double_code` / `use_uni_award` 翻倍；广告、翻倍、试玩开关默认开启 |
| `kugou_youth` | 酷狗概念版 | `酷狗概念版跑25W金币多账号.py` | `备注#token#userid#mid#dfid#devid`（缺 mid/dfid 时由 token 推导） | 签到、每日小任务、盲盒 / 新人 VIP / 翻牌、听歌上报、1105 定时领取循环、福利中心 | 已恢复 45 直达广告、2022 我页广告、9 视频、翻倍链、广告 VIP 查询；广告和翻倍默认开启。2124 试玩的 SDK 回传原稿也未实现，继续跳过 |
| `kugou_withdraw` | 酷狗概念版提现 | `酷狗概念版提现iOS.py` | `备注#token#userid#openid#nickname` | iOS 提现：校时、定点守候开窗、多通道齐射抢档位（默认只抢 1 元档） | 无（原脚本无广告逻辑） |
| `netease_yunbei` | 网易云云贝 | `网易云.js`、`网易云.云贝任务.py` | Cookie 每行一个，可写 `备注#Cookie`，必须含 `MUSIC_U` | 每日签到、预约领云贝、探索小众歌曲、领取已完成任务、查询云贝余额 | 已恢复 L1 视频与 L2 追加、定时宝箱、刮刮乐 / 翻卡 / 扭蛋及广告换次数、红包雨；红包雨与宝箱追加沿用原稿默认关闭。打开应用原稿只有入口查询，执行需在 App 内完成 |
| `telecom` | 电信AI奇遇 | `电信白嫖话费(自动任务+推送+自动续期+积分自定义兑换).py` | 官方短信入口（真实登录待验收）、账密或已有会话 JSON，见上文 | 会话刷新、活动/积分/额度查询、已有中奖话费领取 | 创作及积分消费缺少所需协议，保留待办 |
| `kuaishou` | 快手 | 快手 JS 附件与官网 SSO SDK | App 活动会话：备注#Cookie；原扫码/短信链仍待接通 | 普通版、极速版金币及现金余额只读查询（离线已验） | 宝箱、看广告、搜索广告、精彩直播待接入；真实登录及奖励未确认 |

说明：

- `netease_yunbei.py` 按可读的 `网易云.js` 移植，包含基础与广告任务；没有反编译同目录的 Python 字节码附件。恢复来源是本地原始附件，未新增未经验证的接口协议。
- `kugou_elder.py`、`kugou_youth.py`、`kugou_withdraw.py` 基于原脚本适配，保留原有请求协议与任务间隔，由文件末尾适配层提供 `FIELDS` / `run` / `status`。翻倍循环有次数上限，避免异常响应导致无限执行。
- 雨云支持 `reward=point/ticket` 与用户提供的有效 `cap_token`；不运行挑战求解器或调用计费验证码服务，旧验证码 API 配置仅保留。账密写接口先获取 `X-CSRF-Token`；配置 `api_key` 则优先使用 `x-api-key`，API 密钥模式不提现。服务端仍可能要求验证；完成以独立任务回读为准，积分另行查询。
- 必应积分原脚本是「国内版 Rewards」流程；精选任务为该账号在必应官方页面列出的任务，不是第三方广告。

## 脚本内撰写者广告的处理

附件脚本里由脚本库 / 撰写者插入的推广、引流、署名内容，全部没有进入模块代码：

| 附件脚本 | 原脚本里的撰写者广告 | 处理 |
| --- | --- | --- |
| 除 `网易云.js` 外的 8 个 Python 脚本 | 页头、页脚（个别脚本正文中间还重复一次）的广告注释块：`# 当前脚本来自于 http://script.345yun.cn / http://2.345yun.cn / http://2.345yun.cc / http://ql.xmox.cn 脚本库下载！`、`脚本库官方QQ群：429274456 / 1077801222 / 433030897 / 619866778`、6 行「免责声明」 | 复制代码时整块剔除；模块源码里没有任何脚本库网址、群号、免责声明 |
| `必应积分助手_v1.4.1.py` | docstring 里的 `作者: 满天星`、`活动地址：rewards.bing.com/welcome?rh=9EBB0665&ref=rafsrchae`＋`走走链接谢谢`（作者推荐链接）、`main()` 里的 `print("作者By-cyt  |  v1.4.0")` 署名横幅 | 未搬运 `main()` / `__main__` 入口；模块 docstring 重写，不带作者名和推荐链接 |
| `酷狗概念版跑25W金币多账号.py` | docstring 里的 `上面的变量可以自己抓包，或者我发码给你扫，获取`（发码引流）、`青龙面板 / Dumb-Panel 多账号聚合推送版`；`send_notify()` 的青龙 notify / SendNotify.py 推送兜底 | 未移植 `main()`、`send_notify()` 与推送逻辑；docstring 重写，只描述任务逻辑 |
| `酷狗免费版.py` | `青龙零依赖单文件` 等面板文案 | docstring 重写，只描述任务逻辑 |
| `移动签到脚本 cmcc_checkin.py` | `参考 config.example.json 填写，或设置对应环境变量`、Server酱 / Bark 推送、上游仓库署名 | 未移植推送与命令行入口；docstring 去掉署名与推送字样 |
| `酷狗概念版提现iOS.py` | `青龙`、`--offset=`、`--info`、`KG_IOS` 等原脚本运行方式说明 | 日志与注释改为本工具的配置项说法（如「提前开抢毫秒数」） |
| `白嫖服务器_签到.py`、`gpt中转站每日自动签到白嫖50算力.py`、`雨云每日签到+自动提现（自动过验证）.py` | 同上的脚本库页头 / 页脚广告块 | 整块剔除；运行逻辑未改 |

`tests/test_welfare.py` 的 `AuthorPromoRemovalTests` 会扫描 `src/modules/welfare/` 全部源码与 `welfare_page.py`、`welfare_login.py` 以及页面元数据：不得出现脚本库域名、QQ 群号、作者署名、推荐链接、「发码」「公众号」「青龙」「SendNotify」「Server酱」「Bark」等字样；源码里的外部域名白名单只保留各平台官方接口（含酷狗登录接口 `login-user.kugou.com`、网易云 `music.163.com`）和雨云默认验证码求解服务（`mf.yinxiaoxing.dpdns.org`，可在配置中改掉）。

## 快捷登录（扫码 / 浏览器登录 / 表单登录）

「配置」卡片顶部会根据平台能力显示「快捷登录」按钮，登录结果由后端直接写回该平台的凭据配置，不需要手动复制 Cookie / token：

| 平台 | 登录方式 | 流程与写回内容 |
| --- | --- | --- |
| `kugou_youth` 酷狗概念版 | App 扫码登录（弹窗显示二维码） | 点「扫码登录（酷狗概念版）」弹出二维码（酷狗登录接口 `/v2/qrcode`，appid 3116、clientver 11440）；用酷狗概念版 App 扫码并在手机上确认后，`/v2/get_userinfo_qrcode` 返回 `status=4` 与 token / userid，自动在 `accounts` 里写入 `酷狗账号<userid>#token#userid#mid#dfid#`（mid / dfid 用 `kugou_youth.derive_mid` / `derive_dfid` 从 token 推导）；同一 userid 再次扫码原地更新并保留已起的备注 |
| `kugou_elder` 酷狗免费版 | App 扫码登录（弹窗显示二维码） | 同上，appid 3166、clientver 24360；用酷狗免费版 App 扫码确认，写入 `kugou_elder` 的 `accounts` |
| `netease_yunbei` 网易云云贝 | 浏览器快捷登录（复用 `app.quick_login`，独立 profile `login_profiles/welfare_netease`，独立调试端口 9360） | 点「打开登录窗口」→ 在弹出的专用浏览器里登录（默认手机号登录，登录框右下角二维码角标可切换扫码）→ 登录成功后弹窗自动读取、校验并保存；窗口被关掉或重启过时，也会从专用 profile 兜底读取 → 调 `music.163.com/api/nuser/account/get` 校验后，写成 `昵称#Cookie`（Cookie 必须含 `MUSIC_U`）；同一 `MUSIC_U` 再次登录原地更新 |
| `bing_rewards` 必应积分 | 浏览器快捷登录（独立 profile `login_profiles/welfare_bing`，独立调试端口 9362） | 点「打开登录窗口」→ 直接在 `rewards.bing.com/earn` 登录页完成 Microsoft 账号登录 → 自动通过 CDP 读取包含 HttpOnly 在内的完整 Cookie，调必应 Rewards 面板 / earn 页校验登录态；校验通过后会再打开一次 `cn.bing.com` 补取搜索身份 Cookie `_U`（只登 Rewards 拿不到搜索分）并二次校验，再写入 `cookies`；登录成功会自动保存并关闭窗口，窗口被关掉或重启过也会从专用 profile 兜底读取；保存时替换同账号并清掉缺少 `_U` 的残缺旧 Cookie |
| `kkidc` 白嫖服务器 | 浏览器快捷登录（独立 profile `login_profiles/welfare_kkidc`，独立调试端口 9364） | 点「打开登录窗口」→ 在弹出的 `my.kkidc.com/passport/login.html` 用微信扫码 / 手机验证码 / 账号密码登录 → 自动读取 Cookie，调积分记录接口校验登录态（该接口未登录也返回 `code=0`，按 `msg` / `data` 识别「登录超时」）→ 写成 `备注#Cookie`；同一 `token`（或 `PHPSESSID`）再次登录原地更新 |
| `kugou_withdraw` 酷狗概念版提现 | 主入口「微信扫码登录」 | 用已绑定酷狗概念版的提现微信扫码确认，一次 OAuth 授权完成酷狗登录；只读校验提现登录态后，原子保存真实 userid、账号 token 和 `wechat_auth` 中的 openid。同账号有效旧 token 与备注、附加字段保留，旧 token 失效才替换。「酷狗 App 登录」与「微信扫码补全授权」保留为备用入口，后者仅补授权、保留原 token。App 已绑定微信不等于 App 扫码接口会返回 openid。取消、过期、配置变更、身份不符或需要额外安全验证时不保存 |
| `gpt456` GPT 中转站 | 表单快捷登录（弹窗填用户名 + 密码） | 点「快捷登录（GPT 中转站）」→ 填用户名、密码 → 调 `/api/user/login` 校验 → 成功后写入 `accounts`（`用户名----密码`，同一用户名原地更新，JSON 账号列表也兼容） |
| `rainyun` 雨云 | 表单快捷登录（弹窗填备注 + 用户名 + 密码） | 点「快捷登录（雨云）」→ 填备注（可选）、用户名（手机号 / 邮箱 / 用户名）、密码 → 调雨云 `/user/login` 校验（触发验证码时如实提示）→ 成功后写入 `accounts`（`备注#用户名#密码`，同一用户名原地更新），并尝试回显当前积分 |
| `cmcc` 中国移动 | 表单快捷登录（弹窗填手机号 + app_token + 省市代码） | 点「快捷登录（中国移动）」→ 填中国移动 App 抓包 `appTokenLogin` 请求体里的 `token`、手机号及 `provinceCode` / `cityCode`（已保存过的字段可留空沿用）→ 实际调 `appTokenLogin` 换取活动会话并查询签到状态校验 → 成功后写入 `phone` / `app_token` / `province_code` / `city_code` |

说明：

- 三个酷狗平台的扫码走福利模块自己的 `modules/welfare/login.py`，不读写 `kugou` 模块的配置与账号中心，和「音乐平台签到」里的酷狗登录互不影响；设备 `mid` 保存在 `data/welfare/login.json`。
- 酷狗提现的登录扫码与微信授权扫码分开。已有账号点「微信扫码补全授权」，用提现所用的微信确认后，自动将 openid 写入同账号 `wechat_auth`，保留原 token；多账号先选择目标账号。也支持手工填写 `userid#openid#昵称`。
- `kugou_wechat.py` 通过微信 `client_credential → sdk_ticket → sdk/qrconnect → long-poll → oauth2/access_token` 获取本次授权，固定使用概念版应用 `wx72b795aca60ad321`。官方前端 SDK 中 `TYPE_APP.YOUTH` 对应此 appid，覆盖 Android lite 与 iOS KugouYouth；主版 `wx79f2c4418704b4f8` 的 openid 不能直接代替。
- 本地微信客户端参数存于被 Git 忽略的 `data/welfare/kugou_wechat_client.json`（`appid` / `secret`），由用户提供的源码配置导入，不向页面或日志输出密钥。会话五分钟过期；关闭、刷新会取消旧会话，按账号核对当前 token 后才保存。openid 仅存入密钥字段 `wechat_auth`，access_token/code 不落盘、不回传。扫码者需使用该账号提现时的微信；此流程不修改酷狗账号绑定，不发起提现，实际提现服务是否接受仍需业务侧验证。
- 网易云会话与通用 `netease` 会话分开注册（key 为 `welfare_netease`，端口 9360），不复用也不覆盖「网易云粉丝」等模块的登录态和保存回调；Cookie 只在后端写配置，接口不回传。
- 必应会话单独注册（key 为 `welfare_bing`，端口 9362），不覆盖其它平台。新版 Rewards 已改用 OAuth 登录（`rewards.bing.com/auth/callback`），旧的手动粘贴 Cookie 常常缺少 HttpOnly 登录字段，表现为面板 `isRewardsUser=false`、earn 页跳到登录页；`status` / `run` 会直接提示未登录并引导点「快捷登录」，不再假装执行搜索任务。任务侧：每日搜索上限已改为 60 分、每次 3 分，且只 GET 搜索页不再加分——`do_search` 会按真实页面请求格式 POST `/rewardsapp/reportActivity`（`url=<搜索页URL>&V=web`），并按 10 秒以上间隔执行避免漏分；「你是否知道答案？」在新版里是普通搜索 offer，走 `report_offer_v2` 的 hash 上报而不是旧答题 DOM。
- 白嫖服务器会话单独注册（key 为 `welfare_kkidc`，端口 9364），Cookie 只在后端写配置，接口不回传；页面不预限制 Cookie 字段名，是否登录成功以后端校验结果为准（避免把首页就会下发的 `PHPSESSID` 误当成已登录）。
- 表单快捷登录统一走 `POST /welfare/api/login/submit`：必填项由弹窗先检查，后端再用各平台真实登录接口校验，失败时保留原配置不变并在弹窗里显示具体原因。
- 浏览器登录弹窗每 1.5 秒刷新一次会话状态，处于 `waiting` 时会安静地自动探测登录态，登录成功即保存并关闭弹窗，不需要再手动点「我已登录，读取并保存」；手动按钮仍保留作为兜底。
- 扫码状态：`status` 1 待扫 / 2 待确认 / 0 已过期 / 4 成功；过期或出错时弹窗提示，点「换一张」重新取码。

## 任务开关与「一键执行任务」

- 「福利签到」页面左侧是统一平台列表：11 个福利平台后面依次是 **微博超话**、**吾爱破解**、**百度贴吧**（原「一键签到」的三个平台，各自只显示 / 只执行自己的平台；登录弹窗打开时默认定位到对应平台）。选中列表末尾的签到条目时，右侧切换到它自己的签到页，不再占用顶部页签。
- 每个任务页左上角都有一个「一键执行」开关（`TaskSwitchBar`）：音乐平台签到的 QQ 音乐 / 网易云音乐 / 酷狗音乐、平台任务的 B站大会员 / 小黑盒 / 抖音粉丝团、福利签到里的每个福利平台详情页，以及列表末尾的三个签到平台。
- 开关状态持久化在 `data/task_switches.json`（默认全部开启）；关闭后点页面的「一键执行任务」会跳过该任务并在提示里列出「已关闭跳过」，单独点该任务的「启动 / 执行任务」仍可手动运行。福利平台的一键执行会把开关开启的平台 id 列表传给 `POST /welfare/api/run-all` 的 `platforms` 字段。
- 微博超话、吾爱破解和百度贴吧页面按「① 登录 → ② 启动 → ③ 结果 → ④ 配置」展示，可在第 4 步修改并保存当前平台配置。结果保留各平台最近一次结论，显示成功、失败、已签到或尚未执行及具体原因。微博铁粉打卡会回读互动进度并指出欠项，超话中其他人的帖子互动不计为博主原创互动。

## 使用

1. 重启工具箱，进入「每日任务 → 福利签到」。
2. 左侧选择平台；原有 9 个平台支持「配置」卡片顶部的「快捷登录」（酷狗系扫码、网易云 / 必应 / 白嫖服务器浏览器登录、GPT 中转站 / 雨云 / 中国移动表单登录），登录成功后自动写入凭据；电信AI奇遇可点「官方活动短信登录」，勾选协议后获取验证码，填入验证码并点「登录并保存」，活动核验与保存回读都通过才关闭窗口；真实短信登录仍待验收。电信「官网扫码诊断」仍未接通活动登录，目前已观察到确认后的官网回调 HTTP 412；账密或已有活动会话入口继续保留。密钥类字段保存后不会回显明文；再次保存时留空表示保留已保存内容不变。
3. 点击「保存配置」，再点「执行任务」。任务在后台线程运行，日志实时输出在下方日志区；完成后自动刷新「最近结果」。
4. 选填「刷新状态」：只读查询账号当前积分 / 余额 / 任务进度，不签到、不领奖（酷狗提现、中国移动等平台只读查询同样不产生领取动作）。
5. 同一平台同一时间只允许一个任务在跑；不同平台互不影响。

酷狗概念版提现的执行按钮为「开始后台守候」。默认开启 `guard_enabled`，即使距离开窗超过原来的 300 秒阈值也会静默等待，显示下次开窗的北京时间；临近开窗才重新查询，不持续发送 HTTP 请求。`guard_hours=0` 表示持续守候，`guard_poll_seconds` 仅控制本地等待检查间隔。「停止守候」会阻止后续申请和重试，已发出的请求返回后才显示停止完成。运行中刷新显示最近查询及实时守候状态，不并发修改提现账号。程序服务需保持运行，退出或电脑关机、休眠期间无法执行；此功能不会安装系统常驻服务。

未发起申请、今日次数已用满、停止或达到守候时限均不记为成功。服务端受理申请显示「申请已受理；到账待核验」，与实际到账区分；本模块尚无独立到账核验。

## 存储位置

- 配置：`data/welfare/config.json`（跟随 `APP_DATA_DIR`，实际路径以页面 API 返回的 `config_path` 为准），按平台分节保存。
- 最近结果：`data/welfare/state.json`，记录每个平台最近一次执行结果或状态刷新结果。
- 中国移动 jwt 缓存：`data/welfare/.cmcc_jwt_cache_<手机尾4>.json`。

## 本地接口（`src/modules/welfare/routes.py`，前缀 `/welfare`）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/welfare/api/run-all` | 请求体可选 `{"platforms": ["<id>", ...]}`；只启动列表内平台（不传则全部），运行中 / 未配置凭据的分开返回 |
| GET | `/welfare/api/state?platform=<id>` | 平台列表、字段定义、掩码后的配置、最近结果、线程状态、日志序号，以及快捷登录能力 `login`（`supported` / `mode` / `button` / `title` / `hint` / `tip`，表单模式还带 `fields` / `submit_label`） |
| POST | `/welfare/api/save` | 请求体 `{"platform": "<id>", "config": {...}}`；密钥字段留空则保留原值 |
| POST | `/welfare/api/run` | 请求体 `{"platform": "<id>"}`；启动后台任务，运行中重复调用返回 `ok: false` |
| POST | `/welfare/api/stop` | 请求体 `{"platform": "<id>"}`；支持停止的平台发出取消信号，返回实际 `running`、`phase` 等快照；请求停止不代表已发 HTTP 请求结束 |
| POST | `/welfare/api/refresh` | 请求体 `{"platform": "<id>"}`；只读刷新状态；提现守候运行中返回缓存和实时守候状态，其他平台运行中返回 409 |
| GET | `/welfare/api/logs?platform=<id>&since=<seq>` | 增量日志、`running` / `done` / `summary` 快照 |
| POST | `/welfare/api/login/qr-start` | 请求体 `{"platform": "<id>"}`；酷狗 App 扫码登录取二维码，返回 `key`、`img`（base64 图片）、`msg` |
| GET | `/welfare/api/login/qr-poll?platform=<id>&key=<key>` | 酷狗 App 扫码状态：`stage` 为 `waiting` / `confirm` / `expired` / `success` / `error`；`success` 时账号已写入配置 |
| GET | `/welfare/api/login/wechat/accounts` | 仅返回已保存提现账号的 userid、备注，供补授权选择 |
| POST | `/welfare/api/login/wechat/start` | `{"mode":"login"}` 无需预先配置账号；默认 `auth` 模式配合可选 userid 为原账号补授权 |
| GET | `/welfare/api/login/wechat/poll?key=<key>` | 微信扫码、确认、过期与保存结果；login 模式在身份与提现登录态校验通过后同时保存账号和 openid |
| POST | `/welfare/api/login/wechat/cancel` | `{"key":"<key>"}`；取消会话，阻止尚未发生的保存 |
| POST | `/welfare/api/login/start` | 请求体 `{"platform": "netease_yunbei" \| "bing_rewards" \| "kkidc"}`；打开对应平台的专用登录窗口 |
| POST | `/welfare/api/login/grab` | 请求体同上；读取并校验 Cookie，成功即写入配置（响应不含 Cookie 明文） |
| GET | `/welfare/api/login/status?platform=<id>` | 浏览器快捷登录会话状态（`stage` / `msg` / `who`） |
| POST | `/welfare/api/login/submit` | 请求体 `{"platform": "gpt456" \| "rainyun" \| "cmcc", "values": {...}}`；表单快捷登录，校验通过后写入配置并返回 `stage: success` / `error` |

平台 id 无效、平台不支持对应登录方式、缺少二维码 key 返回 400，任务忙返回 409，其它异常返回 500，统一为 `{"ok": false, "error": "..."}`。

## 代码结构

- `src/modules/welfare/core.py`：平台注册表 `PLATFORM_IDS`、配置读写与密钥掩码、`Task` 任务线程与日志缓冲、状态缓存、`refresh()`；`state()` 附带 `login.info(platform)`。
- `src/modules/welfare/routes.py`：FastAPI 路由（含 6 个快捷登录接口）。
- `src/modules/welfare/login.py`：快捷登录。酷狗扫码协议（`qr_start` / `qr_poll`、写入账号配置、`login.json` 保存设备 mid；酷狗提现扫码后用 `kugou_withdraw.probe_token` 校验，读取受支持的有效授权回包并保留本工具已保存的同账号 openid；未读取到不代表 App 未绑定，独立微信授权扫码由 `kugou_wechat.py` 处理，保留原账号 token）、浏览器快捷登录（注册 `welfare_netease` / `welfare_bing` / `welfare_kkidc` 会话、校验接口、写入 Cookie 配置）与表单快捷登录（`form_submit` 校验并写入 GPT 中转站 / 雨云 / 中国移动配置）。
- `src/modules/welfare/kugou_wechat.py` / `kugou_wechat_login.py`：微信 SDK 二维码、单次 code 兑换、普通开放平台登录及提现登录态核验。微信临时 access/refresh token 不落盘；本机应用配置保存在 `data/welfare/kugou_wechat_client.json`，不向界面或日志输出。只使用官方扫码确认所授予的权限，不能获得无限权限或保证登录态永不过期。
- `src/modules/welfare/<平台 id>.py`：11 个适配器。每个适配器声明 `NAME`、`GROUP`、`DESCRIPTION`、`ADS_REMOVED`、`NOTES`、`FIELDS`，并实现 `run(config, log)` 与 `status(config, log)`。
- `src/app/desktop/welfare_page.py`：自包含的 Qt 页面（平台列表、说明、动态表单、快捷登录按钮、执行与状态树、日志）。构造时不发任何请求；主窗口在服务就绪并切到本页时调用 `on_activate()` 首次加载平台列表，之后每 2 秒调用 `poll()` 在任务运行中增量拉取日志。左侧平台列表在 11 个福利平台之后追加「微博超话 / 吾爱破解 / 百度贴吧」三个签到条目，右侧用 `QStackedWidget` 在福利平台详情与对应签到页之间切换。
- `src/app/desktop/welfare_login.py`：登录弹窗 `WelfareQrDialog`（扫码二维码 + 2 秒轮询）、`WelfareBrowserLoginDialog`（打开登录窗口 → 读取并保存）与 `WelfareFormLoginDialog`（填写凭据 → 提交校验）。
- `src/app/task_switches.py` / `src/app/desktop/task_switch.py`：每个任务左上角「一键执行」开关的持久化与控件（`TaskSwitchBar`）；`src/app/desktop/task_run_bar.py` 的一键执行只启动开关开启的任务。
- 接入点：`src/app/server.py` 注册 `welfare_router`；`src/app/desktop/window.py` 的侧栏 `specs` 增加「福利签到」。
- `tests/test_welfare.py`：注册表、密钥掩码、任务线程、路由契约、账号解析、广告任务不变量、快捷登录（签名、扫码状态机、写回与去重、网易云 Cookie 写回、路由契约、弹窗流程）、桌面页流程的离线测试。

## 开发与检查

```powershell
# 运行模块测试（离线，全部网络调用已 mock）
.\.venv\Scripts\python.exe -m unittest tests.test_welfare

# 查看平台元数据
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -c "from modules.welfare import core; [print(p['id'], p['name'], len(p['fields'])) for p in core.platforms()]"
```

## 验证情况

以下保留历史核验记录，其中普通抖音福利身份适配已按用户最新要求撤下，不再提供福利入口。

- 2027-01-02（撤下抖音福利）：删除福利注册、专属身份适配和登录提示，保留旧配置及既有粉丝团、共享账号功能。新增回归确认旧 `douyin` 配置不会进入平台列表、默认一键执行或显式一键过滤。福利核心、短信界面、批量执行与全局签到共 6 份离线回归：168 项、4 个子测试通过；未执行真实任务或新增奖励核验。

- 2027-01-02（微信单次扫码登录与后台守候）：主入口改为微信扫码，一次确认后执行普通酷狗登录、只读核验提现登录态，再原子保存账号与 openid；取消、重复回包、配置损坏和账号变更均有覆盖。守候覆盖超过 300 秒的下一场等待、次日额度、停止、时限、跨平台并行与刷新竞争；UI 区分申请受理和到账核验。14 份相关离线回归 374 项、100 个子测试通过；收尾复测 48 项、28 个子测试通过，编译与差异检查通过。联网仅确认 login 模式可生成二维码，随后立即取消；没有真人扫码确认、实际提现或新增到账核验。
- 2027-01-02（后续截图与手机号登录）：新增快手「手机号登录」按钮、短信弹窗及三个 POST 接口，官方短信协议后端离线覆盖发送、确认、独立身份、取消、冷却与未知结果不重放；实际未发送短信，尚无真实手机号登录验收。抖音原简略请求头实测 HTTP 200、text/plain、空正文，复用项目已有普通身份查询头后，一次只读请求返回 HTTP 200、JSON 业务成功且 UID 匹配共享账号；未执行福利任务。电信用户截图确定回调收到非 200，但旧版未记录具体状态码；另一次匿名 HTTPS 官网读取返回 412，无跳转，不能将两者混同。现补状态码及固定网络错误分类，活动授权桥仍未证实。20 份相关回归合计 426 项、134 个子测试通过，新增短信界面/路由测试单独 43 项通过，编译与差异检查通过。无真实短信、奖励任务或新增奖励到账。
- 2027-01-02（附件接入与扫码修复）：雨云、WorkBuddy、共享调度与桌面页面相关 15 份测试共 193 项、51 个子测试通过；福利注册、结果显示、电信/抖音/快手及受公共二维码弹窗影响的微信授权相关 10 份测试共 268 项、77 个子测试通过。合计 461 项、128 个子测试，均为隔离回归。快手实测取码成功后立即取消；首页返回 JSON 时改走官网公开 startup 初始化接口，初始化失败保留 HTTP/业务码。电信官方域 HTTP 回调先在本地升级 HTTPS，继续拒绝外域与凭据混淆；用户后续扫码仍需核验活动授权。两平台均覆盖取消先到时不保存、提交成功后迟到取消保留成功回执。抖音与快手身份查询显示为部分完成，奖励任务保留待办；没有新增奖励到账确认。
- 2026-12-22：`tests/test_welfare.py` 34 项离线测试通过（含 3 项撰写者广告清理断言：源码无脚本库域名 / QQ 群号 / 作者署名 / 推荐链接 / 推送字样、源码外部域名白名单校验）；`app.server` 实测 `GET /welfare/api/state?platform=kkidc` 返回 200 并列出 9 个平台；用临时目录做过一次「保存 → 执行 → 轮询日志 → 状态落盘」冒烟（kkidc 配了无效 Cookie，返回「登录超时」属于预期）。
- 2026-12-22（快捷登录）：`tests/test_welfare.py` 52 项离线测试全部通过（新增 18 项：登录能力信息、签名拼接、扫码取码参数、扫码状态机、扫码成功写回与同账号去重、`login.json` 设备 mid、网易云 Cookie 写入与去重、网易云会话注册、账号接口校验、5 个登录路由契约、页面按钮显隐 / 扫码弹窗 / 浏览器登录弹窗流程）。联网冒烟：临时数据目录下经 FastAPI 调用 `/welfare/api/login/qr-start`，`kugou_youth`、`kugou_elder` 均返回真实二维码（`key` 36 位 + base64 图片），随后 `/welfare/api/login/qr-poll` 返回 `stage=waiting`；`app.server.app` 上 `GET /welfare/api/state`（含 `login` 信息）、`GET /welfare/api/login/status` 返回 200，非法平台返回 400；`_netease_login` 在真实 `app.quick_login` 上注册了 `welfare_netease` 会话（端口 9360、独立 profile 目录）。
- 2026-12-22（真实界面冒烟与布局修复）：用户反馈实际窗口下右侧配置区被挤成一条缝、日志区占满。定位为右侧垂直 `QSplitter` 未设初始比例，按 sizeHint 把日志框撑大了；已改为 `setSizes([510, 250])`、配置滚动区 `setMinimumHeight(240)`、日志收进「运行日志」卡片并限制最小高度、禁止折叠，同时修正首次加载后状态栏停在「正在读取平台列表…」。用真实 uvicorn 服务（临时数据目录、端口 18099）+ 真实深色主题 Qt 页面 1320×760 离屏走查：初始分割 `[454, 222]`；酷狗概念版扫码弹窗能拿到 key 并显示二维码；保存后占位提示切换为「已保存凭据，留空保持不变…」；网易云弹窗正常；白嫖服务器未配置点「刷新状态」显示「刷新失败：未配置 Cookie」，点「执行任务」日志区输出原因且只输出一遍；切换平台会清空上一平台的保存/状态提示。期间修复：`WelfareBrowserLoginDialog` 方法 `grab` 改名 `read_login`（原名覆盖了 `QWidget.grab()` 截图方法）；`_apply_state` 丢弃切换平台后迟到的旧平台状态响应；`Task` 在适配器没打任何日志就返回时补写一行原因（如「未配置 Cookie：请先在配置中填写…」）；日志轮询加防重入与按 id 去重，同平台状态回填不再把 `seq` 回调。`tests/test_welfare.py` 54 项离线测试通过（新增迟到响应丢弃、无日志任务补写原因两项）。
- 2026-12-22（必应真实账号验收）：真实 Microsoft 账号 `YiChen Mao` 登录并通过 `/earn` 校验。实际跑通：每日集 3 项 3/3（+30 分）；「你是否知道答案？」按普通 offer 上报成功（+5 分）；领取待领积分 +3；每日搜索按 60 分上限补到 60/60（共 20 次搜索，每次 3 分）。期间修复并验证：新版 `reportActivity` 必须 POST 带 `url=<搜索页>&V=web` 才加分（发 12 次搜索间隔 3~8 秒会漏分到 45/60，改为 ≥10 秒后连续 5 次全部到账）；`get_rewards_user` 从 earn 页 `HeaderProfile_Profile` 正确读取昵称；`status` 返回真实积分 7141、搜索 60/60、可领取 0；所有有积分 offer 均为已完成；`browser_start` → `browser_grab` 真实流程补取 `_U` 搜索 Cookie 并保存（3549 字符），专用 Chrome 自动关闭。`tests/test_welfare.py` 68 项离线测试通过（新增 4 项必应解析/搜索上报/按键清理用例）。
- 2026-12-22（雨云 403 修复与联网验证）：用户实际运行日志为登录成功、积分 200，但 `POST /user/reward/tasks` 报 403。抓包定位到两个问题：① 签到 POST 没有带 `X-CSRF-Token` 头（取到的 token 只给了提现），服务端返回 HTTP 403 `{"code":10012,"message":"CSRFToken 验证失败"}`；② `Session.post` 先 `raise_for_status()` 再解析 JSON，导致 HTTP 400 + `code=10004`「验证码校验失败」被当成普通 HTTP 异常，永远走不到求解验证码分支。已改为所有 POST 自动附带 `X-CSRF-Token`、按 JSON 业务码判定并透出服务端 message。真实账号联网复测：POST 通过 CSRF 校验，服务端要求人机验证，因配置里 `captcha_token` 为空，结果如实停在「需要验证码，自动求解失败」，未签到成功；`tests/test_welfare.py` 77 项离线测试通过（新增 6 项雨云 CSRF / 业务码用例）。
- 2026-12-22（雨云 API 密钥模式）：雨云官方 Apifox 文档（当日更新）要求 `GET/POST /user/reward/tasks` 使用请求头 `x-api-key`；适配器新增可选 `api_key` 字段（密钥字段，留空保留），配置后优先走 `ApiKeySigner`（不登录、不请求 CSRF、不带验证码），`run` / `status` 均支持；未配置时仍走原账密 + 求解 API 流程。`tests/test_welfare.py` 的 `RainyunCheckinTests` 10 项通过（新增 5 项：登录 10004 提示、x-api-key 头与积分读取、API 密钥模式签到不触发登录、服务端验证码 message 如实返回）。
- 2026-12-22（九平台快捷登录 + 页签迁移 + 任务开关）：`tests/test_welfare.py` 98 项、`tests/test_platform_tasks_page.py`、`tests/test_simple_task_pages.py`、`tests/test_desktop_startup.py` 全部通过（全量 `pytest tests` 2952 项通过、12 项跳过；连续 6 次重复运行稳定）。新增覆盖：kkidc 浏览器登录注册（端口 9364 / Cookie 去重 / 未登录识别）、酷狗提现扫码（appid 3114 取码、校验 token、保留旧 openid、校验失败不写配置）、GPT 中转站 / 雨云 / 中国移动表单登录校验与写回（含原地更新、留空沿用已保存字段、失败保留原配置）、`/welfare/api/login/submit` 路由、`/welfare/api/run-all` 的 `platforms` 过滤；福利页四页签与每平台开关绑定持久化、三个签到页签 + 音乐 + 平台任务开关对一键执行的拦截及「已关闭跳过」提示。联网冒烟：临时数据目录下经 FastAPI 调用 `kkidc/gpt456/rainyun/cmcc/kugou_withdraw` 的 `/welfare/api/state` 均返回对应登录模式和按钮文案；`kugou_withdraw` 的 `/welfare/api/login/qr-start` 返回真实二维码（36 位 key + base64 图片）；`gpt456` 空密码提交返回 400 提示。离屏 UI 走查确认：福利签到页签为「福利签到 / 微博超话 / 吾爱破解 / 百度贴吧」，任务左上角开关与配置卡片正常显示；顺手修复了右侧滚动区在较矮窗口下压缩配置卡片导致多行输入框压住保存按钮的问题（`cards` 布局改 `SetMinimumSize`，现在超出可滚动）。
- 2026-12-22（签到平台从顶部页签移到左侧列表末尾）：「福利签到」页面去掉顶部 `QTabWidget`，微博超话 / 吾爱破解 / 百度贴吧作为左侧平台列表的最后三项（排在 9 个福利平台之后），右侧用 `QStackedWidget` 在福利平台详情与对应签到页之间切换；签到页仍在首次选中时才加载状态，切回已加载的签到项不重复请求，从侧栏重新进入页面且停在签到项时刷新当前签到页。`tests/test_welfare.py`、`tests/test_desktop_startup.py`、`tests/test_music_account_refresh.py`、`tests/test_simple_task_pages.py` 全部通过（含新增的列表顺序 / 右侧页面切换用例）；离屏渲染确认左侧 12 项（9 福利 + 3 签到）与右侧签到页显示正常。
- **2026-12-22 尚未完成项**：当日新增的 5 类快捷登录（白嫖服务器浏览器登录、酷狗提现扫码、GPT 中转站 / 雨云 / 中国移动表单登录）没有用真实账号联网走完「登录 → 校验 → 写入配置」全流程（仅验证了接口协议、参数和失败分支）。酷狗提现登录态的后续只读核验见 2027-01-02 记录，不能据此认定提现申请或完整扫码授权链已实测；雨云登录是否触发验证码，以弹窗 / 页面提示为准。旧有网易云快捷登录也未在当日重新实测弹窗扫码。
- 2026-12-24（签到平台分线并行）：微博超话、吾爱破解、百度贴吧的签到任务由「共享一个 Task 依次执行」改为每个平台各开一条独立线程并行执行（`signin.core.Task.start` 只为尚未运行的平台建线程；`/signin/api/run` 额外返回本次实际受理的 `targets`；桌面对已运行平台跳过并提示「正在执行中，未重复启动」，其它平台不再等它结束）。9 个福利平台原本就是各平台独立线程，无需改动。`tests/test_signin_targets.py`、`tests/test_welfare_signin_batch.py`、`tests/test_welfare.py`、`tests/test_global_checkin*.py`、`tests/test_platform_tasks_page.py` 等离线测试通过。
- 2027-01-02（酷狗提现 openid 读取修正）：扫码授权解析补充兼容 `third_info` 与 `base.nickname`，拒绝明确为 QQ 的授权、失败回包与 openid 占位值；未读取到时明确提示「不代表 App 未绑定」，保留原已保存的有效授权。`tests/test_welfare.py` 与 `tests/test_welfare_withdraw_auth.py` 共 114 项测试、17 个子测试离线通过，Qt 使用 offscreen，`git diff --check` 通过。上述改动只是已有回包解析和状态反馈，尚未实现手机授权回包接收、完整自动补取或真实扫码后自动获得微信 openid。
- 2027-01-02（概念版真实只读核验）：所选账号登录态有效；`yutc/youth/v1/user/info` 在 `spec=31`、`h5=1` 条件下未返回 openid。`/youth/v1/withdraw/history` 确有历史提现记录，回包只有昵称、金额、时间、订单状态等记录字段，不含 openid，不能用于自动补填收款授权。本次没有执行提现，也没有确认新增奖励或到账。
- 2027-01-02（官方授权来源排查）：当前 `miniapp.kugou.com/node/v3` 的 `id=231` 跳转至主版 `note` 提现页，其业务接口属于 `mstc`，只能佐证授权回包形状，不能视作概念版后台的同一接口；`id=443` 当日返回 404。主版页面调用原生桥 `mobileCall(795, {partner:2, returnUserInfo:1})`，由 `KgWebMobileCall.getOpenplatInfoStatus` 返回 openid，或用原生回传的 `third_code / third_appid` 调 `relationuser.kugou.com/v1/get_wechat_auth`，再读取 `data.third_info.openid`。该路径依赖原生授权回包，未发现仅凭 token / userid 查询已绑定提现微信 openid 的已证实入口。
- 2027-01-02（新增三份参考脚本静态核对）：`酷狗音乐概念版_撸会员.js` 仅从外部环境变量读取 Cookie 和查询参数，唯一业务请求为 `POST /youth/v1/recharge/receive_vip_listen_song`，没有扫码、微信授权或 openid 读取。`酷狗免费版（修复版）.py` 与 `酷狗免费版.py` 字节完全相同，均为 `appid=3166`、`/yutc/speeder/v1` 免费版金币任务脚本；openid 全文仅出现于第 75 行默认调试账号的占位配置，未被读取或自动取得，环境账号解析也不接收该字段。三份文件均未提供新的微信提现 openid 来源，不能据此接通概念版提现自动填写。本次只读分析附件，没有运行或导入脚本，也没有执行领取、广告或提现。

- 2027-01-02（KuGouMusicApi-main.zip 微信扫码接入）：核对 `login_wx_create/check/token`，确认概念版微信 appid 与官方前端 SDK 的 Youth 映射一致。在线验证能获取 SDK ticket 并生成有效二维码；新增独立微信授权入口、账号选择、过期/取消与按账号安全保存。四份福利/授权相关测试共149项、42个子测试离线通过，`git diff --check` 通过。线上扫码确认及提现可用性单独记录，不用离线测试或取码成功代替实际验证。
