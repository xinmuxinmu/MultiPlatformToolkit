# 普通歌词卡免费入口后续 HTTP 核对

研究日期：2026-11-29，Asia/Shanghai。对象为当前所选普通歌词卡池。这里只读取已有登录态的任务、主页及收集状态，并以不携带 QQ Cookie 的 HTTPS 请求检查官方返回的公开小红书短链。没有浏览器、桌面控制、本机 QQ API 或应用桥；没有任务报告、关注、发帖、邀请、抽卡、领奖、广告动作或重玩游戏。原始账号响应、Cookie、UIN、TaskID、UniqueID、ExtInfoStr、认证请求 URL 及跳转安全参数值均未保存或输出。

## 当前结论

本轮没有验证出可新增接入的免费完成项。年度诗歌跳转已为 1/1；卡了个卡此前已由主流程通关，本轮没有重玩。其余任务中，小红书关注任务值得区分官方的“跳转奖励”与真实的外部关注动作；仅 HTTP 访问公开短链并没有使该任务进度或抽卡余额变化。收集进度虽然已达 64/64，当前收集奖励任务列表却为空，不能据此调用领奖接口。

## 只读账号观测

仅请求以下已由正式前端确认的读取方法：

- `music.medalCard.MedalCardSrv / GetCardHomepage`，参数 `PoolID` 为当前所选池。
- `music.medalCard.MedalCardTaskSrv / GetTaskList`，参数 `GroupKeyType=1`、`GroupKey` 为当前所选池、`From=1`。
- `music.medalCard.MedalCardTaskSrv / GetCollectTaskList`，参数 `GroupKeyType=1`、`GroupKey` 为当前所选池。

上述请求均返回业务 code=0。主页明确 `SVipPool=false`、`SinglePrice=0`、`TenPrice=0`、`StatusInfo.Status=0`；`RemainDraws=276`、`TodayFreeDraws=0`。本记录没有消费已有 276 次机会。

`GetCollectTaskList` 返回 `Progress=64`、`Total=64`、`Cards` 有 67 个条目、`TaskList=[]`。因此目前没有 `Status=Available` 的收集奖励可验证或领取。`Cards` 条目数与总收集进度使用不同口径，不把 67 条解释为多出可领奖阶段。响应中的 `concerned=false` 对应该收集模块的艺人关注/勋章前提，与小红书账号关注不是同一状态。

| 类型 | 当前任务 | 次数 | 本轮判断 |
| --- | --- | --- | --- |
| 1 | 本页面开通超级会员，享专属权益 | 0/1 | 开通会员，不属于免费入口 |
| 2 | 看视频，赢抽卡机会 | 0/8 | 需要真实广告流程；本轮没有广告凭证或奖励请求 |
| 7 | 看视频，开歌词卡盲盒 | 0/1 | 官方入口是歌词卡盲盒页，不能凭页面访问冒充看视频完成 |
| 6 | 小红书带“年度音乐诗篇”话题分享海报 | 1/1 | 已完成；不再报告 |
| 15 | 挑战卡了个卡，赢惊喜奖品 | 0/0 | 特殊任务计数；此前已通关，不由 0/0 决定重玩 |
| 14 | 参与翻卡挑战，赢抽卡机会 | 3/6 | 按钮已为“看广告”；剩余 3 次不是当前可直接开启的免费挑战 |
| 3 | 收听封茗囧菌歌曲10分钟 | 0/10 | 要真实计时收听及服务端计入，不能用空任务报告替代 |
| 4 | 收藏封茗囧菌歌曲 | 1/1 | 已完成，没有新增收藏动作 |
| 5 | 邀请好友首次抽卡 | 0/100 | 要真实新受邀者完成首次抽卡；不伪造邀请或代替他人操作 |
| 6 | 关注“QQ音乐歌词卡”小红书 | 0/1 | 见下节；本轮仍未完成 |

## 小红书任务的官方嵌套跳转

该任务的服务端 `Btn.Scheme` 使用 `qqmusic://qq.com/ui/openUrl?p=...`。只在内存中进行 URL 解码及 JSON 解码后，`p` 含 `target`、`url` 两个字段；真正的公开目标是：

    https://xhslink.com/m/J0QGaHecgB

这个短链本身没有认证查询参数。以普通 HTTPS GET、不携带 QQ Cookie、不携带小红书登录态、逐跳人工校验 host 的方式读取，结果为：

1. `xhslink.com/m/...` 返回 HTTP 302，指向 `www.xiaohongshu.com/user/profile/<公开资料标识>`。
2. 资料页返回 HTTP 302，指向同站 `/login`。
3. 登录页返回 HTTP 200，页面标题为“小红书 - 你的生活兴趣社区”。

重定向携带小红书分享/安全参数，因此本记录只保留 host、路径形状及字段名，不保留值或完整目标 URL。没有提交登录请求、点击关注，也没有向外站转发 QQ Cookie。HTTP 200 属于登录页，不作为成功加载目标资料或完成关注的证明。

短链访问后独立回读 `GetTaskList`，同标题 Type6 仍为 0/1；`GetCardHomepage.RemainDraws` 仍为 276。这里只能证明“访问公开短链本身未观察到自动奖励”，不能推断官方报告接口的未测试行为。

## 官方前端与任务语义

核对正式公开脚本：

    https://y.qq.com/n3/client/pages/draw_cards/index.7ced2e79adce314b7a63.bundle.js
    bytes: 920423
    SHA256: d9db199d2c3134e488a6f80ae59dea93c0bbe087fa271a58e4330a99e8f22b5f

该版本 `ETaskTypeJumpTask=6`。统一点击分支约字符 797133 起：先构造 `GroupKeyType`、`GroupKey`、原 `ExtInfoStr` 并等待 `CgiTaskReport`，然后才打开原 `Btn.Scheme`。在这个分支里没有外部关注状态查询、回调凭证或小红书关注 API；它在前端记录的是跳转任务行为。这个源码事实不等同于已经证明服务器只靠点击报告就会发奖，也不等同于已经进行了外部关注。

方法定义约字符 66657 为 `GetCollectTaskList`，收集组件约字符 877000 起用其读取 `TaskList`、`Progress`、`Total`、`Cards`、`concerned` 等状态。另一方法 `GetCollectTaskReward` 是明确的领取/抽奖操作：前端只在 `Status=ECollectTaskStatusAvailable(2)` 时调用，并根据奖励类型可能显示抽奖、装扮、勋章或乐迷值。本轮没有此可用项，因此没有请求该方法。

## 可继续推进的范围

当前没有已验证的下一项免费领取。可继续独立研究 Type3 的真实 HTTP 播放与计入协议，前提是使用真实音乐资源、实际播放时长和服务端回读，不能把任务报告当作收听。小红书任务暂不并入现有年度诗歌精确 URL 白名单：当前 HTTP 访问停在登录页，尚无目标访问或外部关注证明，也未验证其跳转报告奖励。收集阶段只有在后续只读响应出现真实 `Status=2` 候选时，才有明确的免费领取研究对象；不能根据 64/64 或空列表臆造请求。

本轮只新增本研究记录，没有修改 `core.py`、已验证任务模块或自动任务白名单。
