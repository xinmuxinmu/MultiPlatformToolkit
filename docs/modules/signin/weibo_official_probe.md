# 微博官方授权通道实测

`src/modules/signin/official_probe.py` 是独立验证入口。它调用微博官方
`@weibo-ai/weibo-cli`，由 CLI 管理 OAuth 授权；不导出令牌，也不将网页登录的
`SUB` 作为手机会话。本入口没有接入日常自动任务。

2026 年 12 月 23 日已完成官方设备授权、开发者认证和免费体验开通，并成功调用
`users show/biz`，账号 ID 与当前工具账号一致。授权后全量目录共 75 个接口，
体验开放 51 个，包含 `attitudes create`，未发现明确的铁粉互动或打卡接口。
官方第三方点赞是否计入铁粉仍待实测，不能由授权成功或帖子已赞推断。

## 使用

在项目根目录运行。Node.js 与官方 CLI 仅此验证入口需要，主程序不新增启动依赖。
当前隔离安装位置为 `data/diagnostics/weibo-cli-probe/`；其他安装可用
`--cli-entry` 指向官方包的 `dist/index.js`。登录使用 CLI 的设备授权流程，
无需在工具配置中复制 access token 或 App Secret。

```powershell
$env:PYTHONPATH = (Join-Path (Get-Location) 'src')
# 默认只读取账号、服务状态和当天任务，不消耗点赞体验次数
.venv/Scripts/python.exe -m modules.signin.official_probe

# 任务未完成时，最多提交一次官方点赞；保存不含登录凭据的报告
.venv/Scripts/python.exe -m modules.signin.official_probe --submit --output data/diagnostics/weibo_official_probe.json
```

提交前要求 CLI 登录账号、当前网页登录账号和铁粉配置 UID 一致，且免费体验仍
有效、官方点赞接口明确开放。正式服务不会执行写操作。官方体验每账号限一次，
有效期 7 天，点赞接口限 3 次；剩余额度以官方服务页为准，`me` 未返回可量化
的剩余额度。到期或额度不足时不会自动购买或重试。

现有 Cookie 只用于读取身份、原创帖子和任务进度；点赞动作由官方 OAuth 服务
提交。已完成当天任务时直接返回 `already_complete`，不做新的点赞，也不把原有
完成状态归因于本次验证。只选择目标博主且详情确认未赞的原创帖，不取消旧赞。

报告分别包含 `request_acknowledged`、`post_liked`、`task_completed`。只有本轮
三项均确认且未跨本地日期时，才返回 `counted` 和 `credit_verified: true`；
请求成功但任务未完成返回 `not_counted`。传输结果不明或跨日返回 `inconclusive`，
不重试、不修改配置或每日完成缓存。并行在手机操作可能影响归因，实测期间
请只执行一次验证。

参考资料：微博开放平台 CLI 使用手册与已授权命令目录、
`sinaweibosdk/weibo_ios_sdk`、`Hellager/weibo_supertopic_sign`。后者要求外部
提供手机客户端会话，未提供独立手机登录流程，超话签到成功也不能证明铁粉计入。
