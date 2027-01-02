# 电信AI奇遇官方活动短信登录核验

核验日期：2027-01-02。用户授权同时继续扫码排查和接入官方活动短信登录。本轮仅通过后台 HTTP 读取官方公开页面及其声明的脚本；没有控制浏览器或设备，没有发送真实短信、提交真实验证码、执行奖励任务或确认新增奖励。

## 官方入口与实际组件

活动 fusion 主包的 `goToLogin` 明确指向爱音乐移动登录页，带 `loginType=1` 和原活动 `backUrl`。普通 HTTPS 读取该页、其主包、manifest 及路由 chunk 均返回 HTTP 200。没有通过运行挑战、改身份、求解签名或猜测接口继续访问。

```text
https://m.imusic.cn/h5v/vmusic/login?loginType=1&backUrl=<URL编码后的活动页>
https://ai.imusic.cn/h5v/fusion/ai-luck-winnew?cc=156000008410
https://m.imusic.cn/h5v/vmusic/static/js/app.e6050cf555da0179427d.js
https://m.imusic.cn/h5v/vmusic/static/js/manifest.59c99e4be67b5a67d817.js
https://m.imusic.cn/h5v/vmusic/static/js/46.696b44c608777e6f320c.js
https://m.imusic.cn/h5v/vmusic/static/js/58.a3d5cc7e9dc40e5d8cff.js
```

`/login` 对应 chunk46 的 `K31e` 组件，提供“验证码登录”，通过命名路由进入 `/loginPhone`。chunk58 的 `qwYD` 是实际手机号组件；普通分支由“获取验证码”按钮触发，不是从 fusion 共享组件的默认模式推断。其 `PARTNER_CHANNEL` 为 `5708`；只有伙伴渠道才展示图形验证码并调用 `send_validcode_dx`。本活动渠道 `156000008410` 使用普通分支。不使用伙伴图形验证码分支，不主动调用任何验证成功事件。若真实服务另行要求验证，停止并提示。

手机号组件的协议同意默认是 false，发送前必须同意用户协议与隐私政策。验证码校验为 4–6 位数字，成功发送业务码为字符串 `0000`，随后倒计时 60 秒。项目窗口保留 5 分钟是本地状态期限，不代表官方验证码有效期。

## 已核对的正常请求

| 步骤 | 移动站官方 API | 参数 |
| --- | --- | --- |
| 普通手机号发送 | `POST /vapi/vue_login/send_validcode` | `channelId`、`portal:45`、`mobile`、`msgType:login` |
| 验证码确认 | `POST /vapi/vue_login/match_validcode_v2` | 同上及 `validCode`、`backUrl`、`loginType`、可选 `openid` |
| 移动站用户资料 | `POST /vapi/new_member/get_user_info` | 未加密查询参数 `channelId`、`portal:45`、`mobile`；仅此移动站请求使用刚取得的 Bearer |

实际 `/loginPhone` 普通分支调用 `4UJP.v` 发送、`store.loginSixCode → 4UJP.u` 确认；不是旧 fusion 共享组件的 `send_validcode_sms_v2` 分支。`+qCX` 公共封装显式设置 JSON Content-Type，以 `imencrypt` 元数据与查询参数 `formData` 进行正常请求封装，并解码响应；项目复用已有传输实现，发送到移动站的实际 API 主机 `m.imusic.cn`，不使用写死活动主机的 URL，也不把逻辑参数误作裸表单或替换为业务通知短信。

成功后 store 将 `result` 作为移动站 Bearer token；组件先等 `getInfo` 用户资料读取成功，才导航到验证码确认响应的 `backUrl`。项目补齐同一主机的资料读取前置，由 CookieJar 按正常域策略接收服务端 Cookie。公开源码不足以证明真实 `backUrl` 必含活动凭据，也不能证明移动站 Bearer 可以直接当作 AI奇遇身份。项目只消费官方登录实际返回的活动回跳，再独立核验活动 SSO、输入手机号与只读积分；没有活动授权桥或身份不符时停止保存。不会把移动站 token 或仅限移动站的 Cookie 当成活动凭据。

共享 Cookie 只接受服务端明确签发到 `imusic.cn` 父域、原本即可正常用于活动域且未过期的 Cookie，或活动域自身 Cookie。现有会话配置只支持名称和值，因此仅保留根路径 Cookie，避免扩大受限路径；移动站 host-only Cookie、`m.imusic.cn` 专属 Cookie 和 `189.cn` Cookie 不转为活动身份。源码中 `SET_TOKEN` 只写 localStorage，`SET_LOGIN_STATE` 只写未指定父域的 `loginState`；没有前端生成父域 `user118100cn` 或 `tokenCode` 的依据。服务端是否实际签发共享 Cookie 仍需真实登录确认。

移动站 store 在用户资料中记录的 `phone` 来自提交参数，不是服务器独立返回的手机号，不能据此算身份核验成功。项目只把资料请求视为正常登录前置；活动 SSO 必须实际返回与输入一致的手机号，随后再次核验活动会话并读取积分。

源码定位：移动主包字符偏移约 31380 为加密请求封装、51489 为渠道读取、60764 为伙伴渠道、61788 为资料 API、64700 为发送接口、66200 为验证码匹配、103145 为 store 登录处理、103813–105595 为 `getInfo`、133246–134053 为 Cookie 工具、346865 为资料请求封装；活动 fusion 主包约 509072 为登录参数读取。偏移仅适用于本记录哈希对应的文本。

## 软件行为与验收边界

福利页电信平台增加“官方活动短信登录”，复用现有短信 POST 路由。发送由用户在软件内明确点击触发；协议默认不勾选。手机号与验证码不需发送到聊天。

发送与确认各只请求一次；同手机号并发受保护，发送有本地最小间隔。请求结果未知、业务拒绝或安全验证要求会停止，不重放验证码提交。关闭窗口取消本地会话；取消先于提交时阻止晚到结果保存，提交已完成则保留同一成功回执。

只有活动身份与积分核验通过才合并已有会话配置；保留其他账号和选项，拒绝覆盖登录期间被更新的同手机号。保存后通过任务实际使用的配置读取与账号解析回读凭据，界面还要只读检查 `has_sessions` 才自动关闭。保存或回读失败保留窗口并显示原因。

本轮离线测试不代表真实短信送达、官方验证码确认或完整活动登录已验收；上述三项仍需用户在软件内操作后确认。官网扫码的问题另见 [扫码记录](telecom_qr_findings.md)：用户真实确认后的官网回调 HTTP 412 已有截图证据，官网身份兑换活动凭据的链仍未证实。

最终联合离线回归覆盖电信短信后端和路由、电信二维码和活动适配器、快手短信、公共短信弹窗、新平台登录、微信弹窗及福利核心，共 **383 项、23 个子测试通过**。其中电信短信后端为 57 项，二维码为 65 项。编译检查及 `git diff --check` 通过；仅测试框架弃用提示和现有工作区换行提示，无新增失败。测试全部使用临时配置与替身，不控制设备、不访问真实账号。

## 官方公开源码摘要

临时研究目录内保存原始公开文本，未保存账号资料。

| 文件 | SHA-256 |
| --- | --- |
| `mobile_login.html` | `40a16f30539dc10b01ed9e500e1d8c2b84298a5fa8f7f3c4be3e4270ca2b4ef6` |
| `mobile_app.js` | `2adddd54b21c1db9e6ad34f8f51845c1aa7fe4064370c3399b2a8a0ac6dba5a1` |
| `mobile_manifest.js` | `166ebc9d9bfd99b05e7e29729e2df0d5e2ec1d49c59b9275173c961f36c581c6` |
| `mobile_login_chunk46.js` | `7cfead8aadb1d2c5bc689858790c99f0ad0bb69938d2374bc2bd1fed715e1296` |
| `mobile_phone_chunk58.js` | `af41ef09e05b96cb2c527e54417773ccc3def837a23fe9ad30aaaddd18d3084f` |
