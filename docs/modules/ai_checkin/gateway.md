# AI 账号、扫码与兼容反代

桌面主窗口的“AI 账号与反代”页面管理多账号授权、本机登录态导入和本机模型 API。AI 平台授权使用官方 HTTP 设备流或二维码，令牌只保存在账号库；本机登录态导入只读客户端文件并在当前 Windows 用户下解密。此流程不启动 AI 软件或桌面浏览器。

AI 签到页的“反代集合（统一 API Key）”入口进入网关，可批量导入已接入平台的本机登录态、手动导入平台反代凭据，并导出包含统一 API Key、Base URL 与当前模型列表的 JSON 配置。当前已完成真实文本聊天验证的平台为 WorkBuddy 国内版、WorkBuddy AI 国际版、千问办公、Kimi Work、智谱清言、Trae CN、中国移动云盘灵犀、豆包桌面软件和 CodeArts Agent。中国移动云盘提供 App 或微信扫码授权，也可粘贴 Basic Authorization 并自动查询账号 ID；模型选择使用平台账号级配置。聊天适配依据为用户提供的 mc-loud-proxy 1.3.5 协议说明，扫码适配依据为官网公开脚本。2026-11-30 已用随机会话验证扫码接口的“等待扫码”响应；2026-12-01 已用已保存的真实账号经网关验证文本聊天，扫码确认与入库的完整链路仍未独立实测。豆包支持默认兼容别名与桌面多模型选择，CodeArts Agent 已接入内置模型目录和原生多轮文本聊天，详细验证见下文。Qoder 目前提供本机登录态导入或签到。MiniMax Code、DuMate、LobsterAI 也显示在平台列表中，明确标为尚未接入反代，原有签到继续在 AI 签到页使用。

本机服务默认地址为 `http://127.0.0.1:18000`，兼容 API Base URL 为 `http://127.0.0.1:18000/v1`。从“复制 API Key”取得密钥，再请求 `GET /v1/models` 查看平台模型目录。聊天接口支持 OpenAI `POST /v1/chat/completions` 与 Anthropic `POST /v1/messages`，含流式输出和 function/tool calls；具体模型的工具、图片输入等能力取决于上游。模型名使用 `平台/模型` 格式；同平台启用账号按轮换顺序分配，也可用 `X-AI-Account` 指定账号 ID。当前不提供 embeddings、图像生成等未验证能力；WorkBuddy 目录中明确标记为图片、视频生成的条目会被过滤。目录查询成功不代表每个模型都已逐项实测。

千问办公的 HTTP 429 可能表示额度不足。2026-11-30 本机账号请求 `qwen/qwen3.8-flash` 时，上游明确返回 `balance_insufficient` / `insufficient_quota`；即使仅请求 32 个输出 token 也被拒绝。网关会将这类已确认错误显示为“千问办公账号额度不足”，保留上游 HTTP 状态并返回 `insufficient_quota`，不重试或更换账号绕过限制。请在千问办公官方客户端检查余额或可用额度；更换统一 API Key 无法增加上游额度。其他 429 不会一律判断为额度不足。

兼容 API 区域会自动查询当前模型目录，并分别展示客户端填写说明、可搜索的模型列表、平台能力和请求示例。首次打开页面会自动生成并加密保存统一 API Key；已有密钥继续复用，不会因刷新或重新登录更换。密钥在只读输入框中默认遮蔽，可点击显示或复制；读取失败会明确提示，点击复制可重试。复制接入说明和查看示例不包含真实密钥，也不会发送聊天请求。模型列表显示名称及完整 ID，支持按名称、ID 或平台搜索、按平台筛选和复制完整模型 ID；选择模型后，请求示例与能力限制同步更新。导出的 JSON 保留 `base_url`、`api_key`、`models`，另加 `connection`，包含完整端点、认证方式、平台限制与占位密钥示例。

### 反代用量统计

桌面端在“AI 账号与反代 → 用量统计”查看，网页端在网关页面查看“反代用量统计”。提供今日和累计输入、输出、缓存读取/创建、总 Token、请求结果、平均完整处理耗时、RPM/TPM、缓存命中率、按平台/模型汇总、趋势与最近 20 条调用。时间范围可选今天、近 7/30/90 天，按天或小时查看；日期按北京时间（UTC+8）。桌面页显示时每 15 秒刷新，网页可见时每 30 秒刷新。RPM/TPM 统计近 60 秒开始且已经结束的请求；进行中的请求会在结束后记账。

请求记录保存在本机 `data/ai_gateway/usage.sqlite3`（设置 `APP_DATA_DIR` 时随数据目录移动），重启后保留，从启用此功能后的调用开始累计，不能补回以前没有保存的历史用量。流式、非流式和两种兼容 API 共用记录链路，每次成功、失败、取消仅记一次；模型目录查询和刷新统计不计入聊天调用。账号 ID、模型、时间、结果和计数会保存，提示词、回答正文和凭据不落入统计库。

用量优先采用上游 `usage`，重复的累计事件不会重复相加。没有完整上游用量时，仅对纯文本按 UTF-8 字节数除以 4 向上取整作本地粗估，明确标为“本地估算”；它不等于模型真实分词结果或平台账单。工具、多模态等无法估计的调用显示“未知”。输入包含缓存，输出包含推理，缓存与推理不会再次加进总 Token；缓存命中率为缓存读取 Token / 输入 Token。

“配置参考单价”按完整 `平台/模型` ID 设置每百万 Token 的美元单价，普通输入、输出、缓存读取、缓存创建分别计价。未配置表示未知，0 表示免费。费用按请求开始时的配置快照保存，后续修改不重算历史；任一有量分项缺少单价、用量未知或组内有未计价调用时，合计费用显示未知，同时显示已计价/未计价数量。这是本地参考费用，不代表平台实际扣费或账户余额。

仅本机管理接口 `GET /ai-gateway/api/usage?days=7&granularity=day` 提供统计，支持可选 `provider` 和完整 `model` 筛选。`GET /ai-gateway/api/usage/pricing` 查询单价，`PUT` 同路径以 `{model,input,output,cache_read,cache_creation}` 更新，其中单价为非负数字或 `null`。统计接口不含网关 Key，沿用账号管理的本机地址与同源约束。统计存储故障不会中断聊天响应。

### 平台使用说明

中国移动云盘使用方式：在“AI 账号与反代”选择“中国移动云盘（灵犀）”→“扫码添加账号”，使用中国移动云盘 App 或微信扫描二维码并在手机确认。二维码有效期约 5 分钟；过期或取消后关闭窗口重新发起。确认后先验证账号身份与模型目录，再将凭据加密入库。同一账号重新扫码会更新已有授权，保留账号 ID、启用状态和统一 API Key。也可通过“导入反代凭据”粘贴本人完整 `Basic …` 授权串，或选择 mc-loud-proxy 的 `config.json`；用户 ID 可留空自动查询，配置文件只读取授权与账号字段，不采用其中的服务器地址或 API Key。接入时从目录复制 `mcloud/模型名`。

豆包桌面软件使用方式：先在本机豆包客户端登录，再到“AI 账号与反代”选择“豆包”并导入本机登录态。旧账号需重新导入，以补齐桌面设备上下文。客户端选择 OpenAI Chat Completions，从目录按模型名称搜索并复制完整 ID，例如 `doubao/seed-lite-7b`（豆包 2.1 Lite）或 `doubao/person-deepseek-v4-1-flash-261017`（DeepSeek V4.1 Flash）；`doubao/doubao` 保留为原默认入口。图片输入选择“不支持”。目录按账号实际下发，过滤需要升级订阅的模型与独立思考档位；不把任务模式展开成重复模型。目录缓存 5 分钟，订阅状态变化后稍候刷新。导入只读取本机会话及设备参数，不启动软件或浏览器；凭据加密保存在账号库。

CodeArts Agent 使用方式：先登录官方客户端，再在“AI 账号与反代”选择 CodeArts Agent 导入本机登录态。已有已续期的网关账号可直接刷新目录，保留原统一 API Key。使用 OpenAI Chat Completions，模型 ID 从目录复制，例如 `codearts/glm-5.3-flash`。支持原生 system/user/assistant 多轮纯文本及推理内容输出；暂不支持工具调用、图片、Anthropic Messages 或思考开关。`temperature`、`top_p`、`max_tokens` 或 `max_completion_tokens` 会传给上游，两种 token 上限参数只能选一种；`frequency_penalty`、`presence_penalty` 和 `seed` 仅校验并通过忽略参数标头披露。

中国移动云盘、Trae CN、智谱清言和豆包兼容客户端附带的 `temperature`、`top_p`、`max_tokens`、`max_completion_tokens`、`frequency_penalty`、`presence_penalty` 和 `seed`：校验类型、范围后接受，但当前已核实的厂商协议没有相应映射，因此不传给上游，采样和输出长度仍使用上游默认值，不保证客户端指定的 token 上限。成功的流式和非流式响应通过 `X-AI-Gateway-Ignored-Parameters` 标头列出这些未生效参数的字段名，不包含参数值。空工具列表、`tool_choice: "none"`、空停止列表、默认文本格式等无作用缺省值可兼容；实际工具调用、非空停止序列、强制 JSON 与 logprobs 仍明确拒绝，未知参数的错误会列出安全字段名以便定位。

Trae 等客户端添加自定义模型时，各字段对应如下（地址以页面实际显示为准）：

| 客户端字段 | 填写方式 |
| --- | --- |
| API 格式 | OpenAI Chat Completions；Anthropic 格式仅用于目录中明确支持的平台。 |
| 请求地址，完整 URL 关闭 | 页面 Base URL，例如 `http://127.0.0.1:18000/v1`，不额外追加路径。 |
| 请求地址，完整 URL 打开 | 完整聊天端点，例如 `http://127.0.0.1:18000/v1/chat/completions`。 |
| 模型 ID | 从本页目录复制完整的 `平台/模型`。例如目录中的 `workbuddy/deepseek-v4.1-flash` 不能省略成 `deepseek-v4.1-flash`，也不要自行猜测平台前缀。 |
| 模型显示名称 | 自定义可读名称，不参与路由；可以使用平台名与模型名。 |
| API 密钥 | 使用“复制 API Key”取得的统一网关密钥，不使用平台登录 token。 |
| 高级配置 → 支持图片输入 | 接入中国移动云盘、Trae CN、智谱清言、豆包或 CodeArts Agent 时，选择“不支持”；这些反代适配目前只接受文本。 |

本机已核实的 Trae CN 3.4.25 自定义模型表单默认启用图片输入。上述平台的反代目前只接受文本，连接测试前应关闭该选项；模型名中的 `vision` 不表示反代已实现图片上传。

模型 ID 格式错误会在请求上游前返回 HTTP 400，并提示复制完整 ID。格式正确不代表所有 IDE 功能均兼容；尤其 Trae CN、智谱清言当前不接受 IDE 默认 Agent 请求中的 system、历史消息和工具。平台能力页会明确列出这些限制。仅本机可访问的 `GET /ai-gateway/api/connection` 提供同一套公共接入信息，不含 API Key、账号身份或签名模型配置；它只查询模型目录，不调用聊天接口。

账号凭据和网关 API Key 存于 `data/ai_gateway/accounts.json`，由 Windows DPAPI 绑定当前 Windows 用户加密；换 Windows 用户后不能解密。账号管理接口只允许本机访问，兼容 API 需要 Bearer API Key 或 `x-api-key`。
模型目录查询会跳过无法解密的单个账号；若该平台提供本机登录态导入，则按账号 ID 尝试恢复对应密文后再查询，避免一个损坏账号遮挡其他可用平台。

| 平台 | HTTP 登录 / 本地导入 | 聊天反代 | HTTP 签到 | 已核实边界 |
| --- | --- | --- | --- | --- |
| WorkBuddy 国内版 | 支持 / 支持 | 支持 | 支持 | OpenAI 与 Anthropic 兼容实测；签到使用 HTTP，多个已有国内账号可独立导入。 |
| WorkBuddy AI 国际版 | 支持 / 支持 | 支持 | 未核实 | 账号 realm 隔离；国际版签到暂不执行。2026-11-28 修复官方桌面会话请求头后，`fast-model` 真实聊天返回 `OK`；之前 CLI 请求头返回业务码 11128。 |
| 豆包桌面软件 | 不支持 / 支持会话及设备上下文导入 | 支持 OpenAI 纯文本 | 已适配，最近实测领取失败 | 2026-12-01 使用桌面 `/samantha/chat/completion`、本机登录态及设备上下文，经网关路由验证流式与非流式返回 HTTP 200、`OK`、`stop`，流式含 `[DONE]`。保留 `doubao/doubao`，并动态公开当前账号可用的桌面多模型；2026-12-01 当前账号含默认别名共 16 项，需升级订阅的 Pro 已过滤，Lite 与 DeepSeek V4.1 Flash 的网关流式/聚合均已实测；system 与历史角色通过文本标签模拟，不支持工具、图片、思考开关或 Anthropic Messages。旧账号需重新导入设备上下文。签到为独立能力：2026-11-29 修正过期 Profile 选择和桌面请求参数后，已读取 V3 每日签到状态；当次 HTTP 领取和官方活动页按钮均返回 710010702“系统错误”，未确认领取。聊天成功不代表签到领取问题已修复。 |
| 千问办公 | PKCE 设备授权 / DPAPI+AES 本地导入 | 支持 | 无签到任务，已移除 | 授权入口已实际访问，但真人扫码入库未实测。MaaS 独立会话 mint 已真实验证；2026-11-28 通过统一 API Key 调用 `qwen/flash` 返回 `OK`。2026-11-29 从签到列表、默认配置和调度入口移除，历史勾选不再生效；账号授权、只读本地导入和聊天能力保留。 |
| Trae CN | 不支持 / 支持 | 支持单轮纯文本 | 支持 | 复用 Trae CN 桌面端加密登录态及设备上下文。2026-11-28 修正主聊天 v2 入口、官方客户端版本/设备请求头，并原样转发同账号目录下发的签名模型配置后，`Doubao-Seed-Code` 真实返回 `OK` 和 done/stop；随后通过原统一 API Key 调用 `trae/Doubao-Seed-Code`，流式与非流式均返回 `OK`，流式含 stop 和 `[DONE]`。2026-12-01 `trae/Doubao-Seed-2.1-Turbo` 也已通过真实账号网关文本验证，返回 HTTP 200、`OK` 和 stop。文本与推理按增量追加，辅助事件不会混入正文；签名配置不进入公开目录。旧请求曾返回 4011；该码在官方客户端表示账号/访问限制，不应仅理解为短暂限流。暂不支持 system、多轮历史、图片、工具或 Anthropic 消息接口；七项生成参数按上述兼容规则处理，其他目录模型尚未逐项实测。 |
| Qoder 国际版 / 国内版 | 不支持 / 支持 | 暂未接入 | 沿用签到模块 | 目录需要官方 WASM 签名及响应解码，聊天还需要独立的认证上下文。普通桌面 token 与 userinfo 不足以复现，暂只导入账号。 |
| 智谱清言 | 微信扫码 / Chromium Cookie 解密导入 | 支持单轮纯文本 | 支持 | 2026-11-28 按官方前端格式调用签名 SSE 入口，`glm-5.3-flash` 真实返回 `OK` 和顶层 `finish`；随后通过现有统一 API Key 流式调用 `zhipu/glm-5.3-flash`，返回 `OK`、stop 和 `[DONE]`。2026-12-01 `zhipu/glm-5.3` 也已通过真实账号网关文本验证，返回 HTTP 200、`OK` 和 stop。增量和最终全文快照不会重复追加。暂不支持 system、多轮历史、图片或工具；七项生成参数按上述兼容规则处理，不提供 Anthropic 消息适配。签到接口按奖励积分回执确认；首次扫码需微信账号已绑定手机号。 |
| Kimi Work | 微信扫码 / DPAPI+AES 本地导入 | 支持，需独立 Work 凭据 | 未核实 | 按账号 ID 读取官方桌面端已有的 v2 Work 模型密钥，支持自定义 shareDir。固定请求 `agent-gw.kimi.com/coding/v1`，不把桌面登录 token 当成模型 Key。2026-11-28 目录返回 3 个模型，`k3d1-agent` 真实聊天返回 `OK`。未在官方桌面端初始化 Work 的账号会明确报缺少模型凭据。 |
| CodeArts Agent | 不支持 / 支持本地导入、自动续期 | 支持 OpenAI 多轮纯文本 | 未核实 | 2026-12-01 修正官方 AK/SK 签名后，身份接口 HTTP 200，内置模型目录返回 9 项。使用实际加密账号库、Gateway 和 FastAPI 路由调用 `codearts/glm-5.3-flash`，流式与非流式均返回 HTTP 200、`OK` 和 stop；已验证 system 及多轮消息，流式含 `[DONE]`，聚合保留 reasoning_content 与 usage。其他目录模型未逐项实测；不支持工具、图片、思考开关和 Anthropic Messages。 |
| 中国移动云盘灵犀 | App / 微信扫码；手动 Basic 凭据导入 | 支持 OpenAI 纯文本 | 未核实 | 2026-12-01 使用真实账号经网关调用 `mcloud/vlm_huoshan_2_0_lite_thinking_vision`，返回 HTTP 200、`OK` 和 stop；已兼容模型切换成功时的 `data: null` 回执和流中的 `finishReason: processing`。官网扫码接口的匿名等待状态已实测；手机确认与授权成功、失败、取消、过期流程有离线覆盖，扫码确认与入库完整链路尚未独立实测。Authorization 凭据由账号库加密保存；userDomainId 可留空自动查询。模型切换是账号级副作用，调用按账号串行；模型目录仅公开账号可切换的条目。支持 system/user/assistant 纯文本上下文和思考输出，不支持 tools、工具结果、图片或 Anthropic Messages。聊天协议依据用户提供的 mc-loud-proxy 1.3.5，未复制其代码，未执行附件内容。 |
| MiniMax Code / DuMate / LobsterAI | 网关暂不导入 | 暂未接入 | 沿用签到模块 | 已有代码仅核实签到、积分等接口，本机已查范围未发现可验证的客户端登录环境；不猜测模型目录或聊天协议。 |

智谱清言与 Trae CN 通过 OpenAI `/v1/chat/completions` 提供流式或聚合文本输出。每次请求创建独立会话，只接受一条 `user` 纯文本消息，`content` 可为字符串或 `type: "text"` 文本块列表。请求中只需提供 `model`、`messages` 和可选的 `stream`；附带的七项生成参数和无作用缺省值按上述兼容规则校验，未知参数或实际不支持的功能仍返回 HTTP 400。中国移动云盘支持标准文本消息历史；选模型会先调用账号级配置接口，再开始对话。模型切换与聊天请求按账号互斥，避免并发请求互相改写当前模型。Trae 的旧账号若缺少设备上下文，需要重新导入本机登录态；此操作更新加密账号凭据，不会更换统一 API Key。

豆包通过 OpenAI `/v1/chat/completions` 接受纯文本，提供流式和聚合输出。system、assistant 消息加上角色文本标签，再与 user 消息合并成一次上游提示词，属于文本模拟上下文，不保证原生 system 优先级或原生多轮会话语义。默认别名使用 `/samantha/chat/completion`；桌面多模型使用 `/alice/slot/action_bar_v3/brief_list` 动态发现，并通过 `/chat/completion` 发送目录下发的 `model_item_key`、额外配置和默认思考档位。当前不支持工具、工具结果、图片输入、客户端思考开关或 Anthropic Messages；七项生成参数按上述兼容规则处理。2026-12-01 当前账号公开 16 个条目（含默认别名），豆包 2.1 Pro 因需升级订阅被过滤，直接请求该模型返回 HTTP 402。新增豆包 2.1 Lite 与 DeepSeek V4.1 Flash 已分别通过真实网关流式、非流式验证，均返回 `OK` 和 stop，流式含 `[DONE]`；模型名称在模型 API、接入信息及桌面/Web 目录中保留，复制和请求仍使用完整 ID。其他目录模型未逐项实测。多模型验收记录见 `data/ai_gateway/probes/doubao-multimodel-gateway-live-2026-12-01.json`，默认别名验收见 `data/ai_gateway/probes/doubao-gateway-live-2026-12-01.json`；两者均使用实际加密账号库和统一网关 Key，通过 FastAPI TestClient 调用上游。此验证不代表 Trae 界面“测试并添加”验收或后台进程已加载改动，启动或重启应用后使用页面实际显示的 Base URL。

中国移动云盘的流事件没有明确的增量/累计模式标志，目前按文本前缀与结束信号兼容两种形式，保留普通重复增量并去重结束全文快照。2026-12-01 已通过一条真实账号文本流；当增量片段恰好构成前一片段的前缀扩展时仍存在歧义，需要更多流样本进一步确认。

历史验收：2026-11-28 21:38（北京时间）的 Trae 统一网关验收使用 `http://127.0.0.1:18001/v1`，当时该端口运行已加载改动的无界面服务，并关闭自动计划；原 `18000` 旧进程未停止。当次服务模型目录共 77 项，其中 Trae 2 项，真实聊天验收模型为 `trae/Doubao-Seed-Code`。验收记录见 `data/ai_gateway/trae-gateway-2026-11-28.json`。此记录不代表当前监听端口或进程状态，客户端应使用应用页面实际显示的 Base URL。

2026-12-01 的三项模型验证使用真实账号和现有网关 Key，通过 Gateway、实际路由及 TestClient 调用上游；请求包含纯文本块和常见客户端参数，三项均返回 HTTP 200、`OK` 和 stop。这不等同于 Trae 界面“测试并添加”按钮验收，也不代表当前后台进程已加载新代码。修改后须重启实际运行的后端服务，再按上述图片设置验证客户端；地址、模型 ID 和统一 API Key 无需因本次修复而更换。

CodeArts 本地会话续期后的账号已存入加密账号库。平台会轮换 refresh token；继续使用“导入本机登录态”重新导入旧桌面会话可能失败，请在 AI 账号页保留已导入的 CodeArts 账号。

CodeArts 的模型目录是账号下发的已启用、可显示的文本模型，查询 `/v1/model/builtin`；聊天使用官方 `/api/v2/chat/completions`，请求体紧凑 UTF-8 字节先签名再原样发送。真实网关验证记录见 `data/ai_gateway/probes/codearts-gateway-live-2026-12-01.json`，协议依据与限制见 `codearts_gateway_protocol.md`。只有正文、合法 finish_reason 和 `[DONE]` 均收到时才返回成功结束；HTTP 200 内的错误事件同样报告失败，不透出上游原文。此次验证使用 TestClient 路由与真实上游，不代表正在运行的服务已加载改动，修改后需重启实际后端。

签到任务也出现在“AI 签到”页面及其应用内计划中。Trae、Qoder、WorkBuddy、豆包、MiniMax Code、DuMate 和 LobsterAI 沿用现有 HTTP/本机解密实现；智谱使用这里的账号库，WorkBuddy 优先使用账号库中的多个启用账号。千问办公没有签到任务，不参与手动或定时签到。WorkBuddy 账号密文无法由当前 Windows 用户解开时，仅在本机导入确认相同账号 ID 后才用桌面登录态签到并重写该账号密文；智谱凭据明确过期时也只更新身份匹配的本机登录态。接口无明确可领状态时会跳过或报告失败，不启动 GUI 冒充成功。

离线协议与兼容层测试可在项目根目录运行（PowerShell）：

    .venv\Scripts\python.exe -c "import sys, unittest; sys.path.insert(0, 'src'); suite = unittest.defaultTestLoader.discover('tests', pattern='test_ai*.py'); sys.exit(not unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful())"
    $env:PYTHONPATH = 'src'; .venv\Scripts\python.exe -m pytest tests/test_ai_gateway_codearts.py -q
    .venv\Scripts\python.exe -m unittest discover -s src\modules\ai_checkin\tests -p "test_*.py" -q

离线测试不会向平台提交真实聊天或签到请求。平台协议可能变化；页面按平台单独显示当前能力和失败原因。
