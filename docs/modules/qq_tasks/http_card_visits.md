# 普通歌词卡免费页面任务 HTTP 验证

## 2026-11-29 实测

所选普通歌词卡池的年度诗歌页面任务已通过真实 HTTPS 访问完成。访问后只发送一次官方任务报告，独立读取同一任务的 TaskID、UniqueID 和 AchievedTimes，确认由 0/1 变为 1/1；再读取卡池，已有抽卡机会由 270 增至 271。本次没有抽卡、兑换、购买、看广告或发布内容。

这是歌词卡池任务，不能作为乐迷勋章任务完成数；所选勋章仍为 9/34。

## 官方依据及边界

核对的公开正式脚本：

    https://y.qq.com/n3/client/pages/draw_cards/index.7ced2e79adce314b7a63.bundle.js
    SHA256: d9db199d2c3134e488a6f80ae59dea93c0bbe087fa271a58e4330a99e8f22b5f

该脚本的数值类型 ETaskTypeJumpTask 为 6。点击处理会调用 MedalCardTaskSrv.CgiTaskReport，参数仅为 GroupKeyType、GroupKey、ExtInfoStr，再打开服务端 Btn.Scheme。这里先确认真实页面访问，再发送相同报告，最终以独立任务进度为准。

目前只支持直接指向以下已核验页面的类型 6 任务，保留服务端原查询参数：

    https://y.qq.com/m/annual_poem/index.html

任务标题涉及分享海报不等于实际进行了分享。此适配器只实现官方跳转任务；没有把访问当作 share_song、share_medal、关注账号或公开发帖。

## 自动流程

complete_free_card_visits 在 core.MusicClient.complete_card_pool_visits 中封装，并在现有歌词卡池“全部免费任务”门槛内自动执行。仍使用已有歌手选择和卡池发现结果，关闭该模式不会执行。签到、页面访问、翻卡各自处理，一项失败不阻断独立的后续项。

- 卡池必须明确为 SVipPool=false、SinglePrice=TenPrice=0、Status=0，且抽卡余额完整。任务响应 Svip 描述账号会员状态，不用于判断卡池收费。
- 只处理整数 TaskType=6、TotalTimes=1、AchievedTimes=0，且 TaskID、UniqueID、ExtInfoStr 均完整的任务。
- 初始和每轮回读后均检查任务凭据冲突；本轮已提交的凭据不得再次使用。
- HTTPS 初始地址、每次重定向和最终响应地址均必须仍为精确年度诗歌官方路径；跳转登录页或其他路径时不报告。Cookie 只发往 .y.qq.com。
- 每次报告后独立回读同一双重标识任务。接口响应成功但进度不变时仍为 pending；已尝试项不会算作未处理。
- 报告响应不明确时仍回读一次，但不重试、不继续下一任务。只保留安全错误摘要，不返回凭据、账号标识或原始 URL。

实现和离线用例分别位于 src/modules/qq_tasks/card_tasks.py 与 tests/test_qq_card_tasks.py；自动入口和计数用例位于 tests/test_qq_tasks_core.py。

## 歌词卡看视频任务的进度确认

数值类型 2 的条件上报每次都独立核对同一 TaskID、UniqueID、任务总数和凭据。连续写请求间隔至少 1.6 秒；首次回读未增长时只增加延迟 1 秒、2 秒的两次只读确认，不重发该次报告。仍未增长、身份变化或回读失败时停止本轮后续上报。响应拒绝保留数字错误码。

日志分别显示上报次数、完整完成项数和本轮确认增长次数。例如从 0/8 增至 1/8 后停止，会显示“完成 0 项、进度增加 1 次，当前进度 1/8”及停止原因；该任务仍计为待完成，不将一次进度增长记作完成整个任务。以上为离线回归覆盖，未重新执行账号任务。
