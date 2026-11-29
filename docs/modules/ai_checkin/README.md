# AI 平台自动签到与账号反代

AI 签到模块覆盖 Trae CN、Qoder 国内版与国际版、WorkBuddy、WorkBuddy AI、智谱清言、豆包、MiniMax Code、DuMate 和 LobsterAI。各平台通过 HTTP 接口查询签到状态并领取；身份凭据从本机文件、数据库或 Cookie 库读取，必要时在本机解密。签到流程不打开平台界面或浏览器。账号扫码、多账号管理和 OpenAI/Anthropic 兼容反代见 gateway.md。

首次升级时，旧配置会一次性启用清单内全部平台；之后页面开关由用户设置控制。登录态缺失、过期或无法解密时，该平台会在日志里说明原因。WorkBuddy 新版本的加密凭据由隐藏的 Electron Node 运行模式调用本机原生密钥绑定进行本地解密；该子进程只返回解密后的令牌，签到本身仍走 HTTP。解密失败时不会发送签到请求。

Qoder 登录令牌通过本机 DPAPI/AES-GCM 解密；若需要更新令牌，会通过 HTTP 续期。MiniMax、Trae、WorkBuddy 等适配器同样只用本地登录态和 HTTP 请求。智谱使用账号库中的多账号登录态，按服务端积分回执判定。

2026-11-29 已从签到列表、注册映射、默认配置和调度入口移除千问办公：它没有签到任务。历史配置中的 `platforms.qwen` 不再生效；单独指定千问签到会明确拒绝，不再查询活动或记录一次跳过。千问的扫码授权、本地凭据导入和聊天反代继续保留，详见 `qwen_protocol.md`。

豆包从客户端 Cookie 库解密登录态，自动选择含未过期 session 的 Profile，使用官方桌面 context（`aid=582478`）查询活动；客户端版本优先读取活动安装目录的 manifest，前端 runtime 版本读取同目录入口脚本的共享参数注册，避免使用滞后的卸载注册表版本或把两种版本混用。V3 详情只按 `daily_signin.daily_checkin.checked_in_today` 判断今日已签，领取只按 `checked_in` 确认成功。未知状态不提交，业务错误保留错误码；`710010702` 后只读复核一次相同活动，明确已签才报告已签，不自动重试领取。

2026-11-29 实测：原 Default 会话已过期，自动选择有效的 Profile 2 后，活动查询返回 `pc_incentive_task_mvp_v3`，V3 详情确认 `checked_in_today=false`。HTTP 领取和隔离 Chromium 活动页测试均返回 HTTP 200、业务码 `710010702`、消息“系统错误”。后续连接真实豆包 2.37.18 客户端，对比确认登录态一致，再点击其“立即签到”按钮：实际请求携带客户端生成的签名参数，仍返回同码；独立只读复核今日未签到、最近签到为 11 月 25 日、共 9 笔历史奖励且无新增。当前错误的具体原因仍未确定，不能报告签到成功。官方 V3 页面调用链、真实客户端证据及脱敏记录说明见 [豆包协议核查](doubao_protocol.md)。

2026-11-30 跨日运行仍返回同码；00:07 只读复核确认未签到、没有新增奖励，今日展示奖励变为 400；00:20 官方独立入口开关返回 `hit_v3=true`。已补充失败响应的安全 `x-tt-logid` 记录用于追查，不改变签到结果或请求次数；长驻应用重启后生效。领取失败仍未解决，本日 43 项相关离线测试通过。

页面和命令行共享同一配置。应用运行期间可用每日定时；应用关闭时可使用 Windows 计划任务：

```powershell
.venv\Scripts\python.exe src\install_ai_task.py --time 09:30
.venv\Scripts\python.exe src\install_ai_task.py --remove
```

离线测试位于 `tests/test_ai_checkin_workbuddy.py` 和 `src/modules/ai_checkin/tests/`；测试以模拟响应验证流程，不会提交真实签到请求。
