# 快手扫码、手机号接入与核验边界

2027-01-02，按官网公开网页和页面直接引用的 SSO SDK 接入后台 HTTP 链。未控制浏览器、客户端或设备，未运行签名器、验证码或保护绕过逻辑。

## 官方来源

- 官网：`https://www.kuaishou.com/`。官网主包 `ABTestModel` 明确 POST `/rest/v/system/startup`，请求头为 `Content-Type: application/json`、`kpn: KUAISHOU_VISION`、`kpf: PC_WEB`。实现直接读取该官方初始化响应根对象的 `sid` 和 `result`，不依赖首页 HTML 或搜集其他配置中的 sid。
- 页面正式 SDK：`https://p23-plat.wskwai.com/kos/nlav111422/ks-web/assets/index.esm-y8PYc9bs.js`。
- SDK 的 `getQRLoginInfo`：POST `https://id.kuaishou.com/rest/c/infra/ks/qr/start`。普通网页扫码使用 startup 的 `sid`；保留网页启用的 `isWebSig4=true` 业务标志。实现不产生或求解签名；任何服务端保护要求均结束本次流程。
- 扫描与手机确认分别为 `/rest/c/infra/ks/qr/scanResult`、`/rest/c/infra/ks/qr/acceptResult`，使用服务端返回的扫码令牌。
- 手机确认后的扫码凭据仅用于 `/pass/kuaishou/login/qr/callback`。按官方刷新链通过 `/pass/kuaishou/login/passToken` 与官网 `/rest/infra/sts` 兑换网页会话，仅跟随固定官方主机和路径的重定向。
- 最后独立 GET 官网 `/rest/v/profile/get`，非空 `userId` 必须与确认兑换返回的身份一致，才保存登录态。

## 真实 HTTP 结果

初次核验发送 **1 次匿名二维码 start 请求**，sid 来自上述官网 startup 结果。返回 HTTP 200、业务 `result=1`，含 `expireTime`、`qrUrl`、`qrLoginSignature`、`imageData`、`qrLoginToken`、`sid`。没有手机扫码确认、真实账号登录、任务执行或奖励到账。匿名取码成功不能证明后续账号确认和授权兑换已在真实环境完成。

随后用户界面出现初始化失败。核对发现：原实现读取首页并解析 `window.INIT_STATE`，而实测首页返回 HTTP 200 的 JSON（`result=2`、`error_msg=null`），并没有该 HTML 状态对象。原测试仅提供了理想化 HTML，未覆盖这个真实差异。改为官网自身使用的 startup POST 后，普通匿名请求返回 HTTP 200、`result=1` 和有效根级 sid。初始化业务失败会显示 HTTP 状态与数字业务码；缺失配置时显示“快手官网未返回有效登录配置，请稍后重新获取二维码”。

修复后，使用实际 `kuaishou_login.create()` 再执行 **1 次正常匿名取码并立即 cancel**：返回 `stage=waiting`、有效二维码图片、剩余有效期 59 秒，取消返回 `stage=cancelled`。没有轮询确认、手机操作或账号保存；未运行保护脚本、签名器或验证码处理。此结果验证修复后的软件取码入口，仍不代表真实账号登录完成。

## 已实现与离线覆盖

`kuaishou_login.py` 提供 create/poll/cancel，临时令牌只在内存中保留，对外返回随机会话 key 和二维码图片。取消、过期、刷新和确认期间配置变化均阻止迟到结果写回；同一 UID 更新原账号，保留其他账号及平台配置。错误只显示阶段、HTTP 状态和数字业务码，不回显服务端任意文本或临时凭据。

离线替身覆盖扫描等待、手机确认、官方授权重定向、独立身份回读、按 UID 更新、身份不一致、安全验证、超时不重放、取消、配置变更及过期。完整授权链目前仅通过离线替身回归，仍待本人手机确认后的真实验证。

`kuaishou.py` 的 run/status 均只读核验保存账号。视频、广告、签到及奖励后台协议尚未接入，保留具体待办，不将网页账号登录当作任务完成。

## 手机号登录源码证据与接口

同一官方 SDK 导出 `Fr as requestMobileCode`、`Wr as login`。官网首页的 `loginModel.requestVerification` 调用前者，`verificationLogin` 调用后者。代码链与业务参数为：

- 发短信：POST `https://id.kuaishou.com/pass/kuaishou/sms/requestMobileCode`，表单 `sid`、`type=53`（SDK 的 `LOGIN` 枚举）、`countryCode=+86`、`phone`。不采用注册用途 `type=42`。
- 短信登录：POST `https://id.kuaishou.com/pass/kuaishou/login/mobileCode`，表单 `sid`、`countryCode`、`phone`、`smsCode`、`setCookie=true`；SDK 接受 `createId`，本软件明确传 `createId=false`，只请求登录已有账号，不使用其创建账号默认值。保留网页的 `isWebSig4=true` 业务标志，不运行任何签名器。
- 短信提交成功还不能作为软件登录成功。继续共用官方 passToken→STS 网页会话交换，然后独立 GET profile，核对提交返回的 UID 与 profile UID 一致，才保存 Cookie；不保存短信验证码或手机号。
- 首页明确处理业务码 `100110031` 为多账号选择。当前短信实现不猜测默认用户，提示改用扫码；不会调用账号选择接口。
- SDK 中 `400001..410999`、`100110013`、`101100128` 为额外官方验证分支。软件终止并显示安全的业务码，不调用安全验证页面、重试挑战、伪造指纹或生成保护签名。

`kuaishou_sms.py` 提供 `send(phone, country_code="+86", transport=None)`、`confirm(key, sms_code)`、`cancel(key)`，仅支持中国大陆手机号。手机输入只作为内存临时会话字段；返回掩码手机号与不透明随机 key。每次显式调用最多发送一次请求，重复发送受本机最少60秒间隔限制，取消不清除此限制。返回 `retry_scope=local_minimum` 明确该间隔不代表服务端限制；`expires_in` 是本机最多5分钟窗口，`expiry_scope=local_session`，不宣称短信服务端有效期。

`code_sent` 只表示官方接受短信请求，`unknown` 表示写入响应丢失、异常 HTTP 或非有效 JSON，均不推断短信已送达。未知结果保留可取消 key，拒绝验证码提交与自动重发。验证码提交同样只做一次，结果不明不重放。取消、到期、配置变化、身份不一致都阻止保存；成功保存后的迟到取消维持成功凭据并保留已保存账号。成功结果必须含 `session_saved=true`。

手机号登录目前仅用 HTTP 替身离线回归通过，覆盖正常参数、独立核验、保护分支、未知写入、单次发送/提交、取消、到期与配置冲突。**没有真实发送短信，没有用真实手机号试登，没有完成真实手机登录或执行任何奖励任务。** 仅匿名扫码初始化曾按上节真实核验。

## 用户后续手机号登录反馈

上述“没有真实发送短信”限定于开发进程的测试。用户随后在软件中自行进行手机号登录，截图显示独立账号核验阶段 HTTP 200、业务码 50，完整链路未完成，账号未保存。不能继续把该链写成“完整手机确认尚未实测”；当前已有实际失败证据。普通会话正确性复核未发现可确认的 Cookie 丢失或重定向顺序错误，不生成保护签名、不绕过官方请求校验、不改用免核验保存。

账号核验遇到 50 时明确显示“被官方请求校验拒绝，登录链路未完成，未保存账号”。登录入口说明同步显示尚未接通，身份查询通过不记作福利任务完成。验证码输入框已按用户要求改为明文显示。新增隔离回归覆盖该实际错误形状、终态不重放及无配置落盘，开发进程没有重发真实短信或执行奖励任务。
