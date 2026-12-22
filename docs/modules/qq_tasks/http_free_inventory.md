# QQ 音乐当前免费任务只读盘点

此处任务数量和分类是 2026-11-29 的历史快照。2026-12-03 生产分流已禁止对广告、分享及无入口浏览任务直接空动作上报；当前自动能力请以 core._task_capability() 为准。摇钱树普通免费签到另已接入日常执行器，不属于这份勋章任务列表。

日期：2026-11-29，Asia/Shanghai。范围：当前已选勋章的 `GetTaskList`，通过项目现有 `core.load_music()` 登录态与 `MusicClient._medal_call` 仅读取；不重新登录，不用浏览器、电脑控制、本机 QQ API 或本机应用桥。本轮没有账号写入、广告、购买、抽奖、发帖、条件上报或领奖请求。

本记录只保留任务类型、安全标题、状态、进度/额度、当前分流及公开 host/path。没有 Cookie、UIN、TaskID、完整响应、入口 query 或任务凭证。普通抽卡余额和领取由另一条研究处理，本盘点没有调用相关卡池接口。

## 结论

当前有效任务共34项，服务端确认完成9项。现有 `_task_capability` 分类为 `auto=13`、`paid=12`、`manual=9`、`unavailable=0`。13项自动分流中，9项已完成；尚未完成的仅农场、翻卡、合成、盖楼4项。`auto` 表示实现具备受约束的协议分流，不代表今天仍有免费次数或本次已经完成。

未发现仅因标题、BtnState 或完成判断而被错排的当前免费任务，也未发现陌生的未完成免费浏览/免费领取类型。本结论仅针对这次真实任务集合，不代表将来不会新增任务。

## 分流与前提审计

- 12项 `paid` 都能按明确付费 TaskType 判定；没有仅因标题命中购买/开通等字样而被排除的任务。入口分别指向付费弹窗、商品详情、购买歌曲或付费推广。没有访问这些入口。
- `BtnState` 分布为0：26项，1：4项，2：4项。4项 BtnState=1 全部已完成，没有未完成任务被这一分支拦住。当前生产包枚举将1定义为灰色且不可点击；2为灰色但可点击，不等于免费领取。
- `Status` 只有0：25项、2：9项；没有 Status=1（AVAILABLE）、3（HIDDEN）或4（FINISH）的当前任务。所有 Status=2 项的 AchievedTimes 均已达到 TotalTimes，GotTimes 与 AchievedTimes 一致，没有完成状态与次数矛盾。
- 执行器先跳过 `_task_done` 再分类。9项完成任务不会因为按钮仍可点击而重复执行，也没有证据表明这9项还存在独立的未领取免费奖励。
- 当前翻卡项目外层为0/1，但已核对扩展进度为3/6；`_task_view` 已按扩展字段展示3/6，未把部分局数算作完成，也不是被跳过的零进度。
- 全树遍历原始任务响应发现35个唯一 TaskType/TaskID 形状对象；超出34项的一个唯一形状，是每个任务都附带的 `DoubleTask` 空占位（共34处）。类型/标题为空，无状态、次数或入口，不是遗漏的任务或可领取资格。
- 9项 `manual` 为4种常规/盲盒广告、1种推广广告、听歌、两种分享、AI唱歌，均已有专项研究；本轮没有重复广告SDK研究，没有把 NeedReportCondition 或已准备的页面当作动作完成。
- 当前没有 `set_medal_role_ai_player_singer` 任务；它不是被名称或按钮逻辑漏掉，而是本次服务端列表未提供。

## 当前完整清单

次数列为服务端 AchievedTimes/TotalTimes；它是任务进度，不是充值余额或可消费游戏体力。完成判断同时检查 Status。入口仅列公开 host/path，省略全部 query。

### 自动分流（13项）

| 类型 | 安全标题 | Status / BtnState | 任务次数 | NeedReportCondition | 公开 host/path |
| --- | --- | --- | --- | --- | --- |
| `sign_in` | 每日守护 | 2 / 0 | 1/1 | 0 | 无网页入口 |
| `farm_game_plant_fan_flower` | 在农场守护TA，收获乐迷花☀️ | 0 / 0 | 2/3 | 0 | `game.y.qq.com/tmegames/plantgrow_qm/index.html` |
| `mini_game_singer` | 参与翻卡挑战，赢更多乐迷值 | 0 / 0 | 0/1；展示 3/6 | 0 | `y.qq.com/m/client/starlight_game/index.html` |
| `mini_game_singer` | 参与合成勋章挑战，赢乐迷值 | 0 / 0 | 0/1 | 0 | `game.y.qq.com/tmegames/qm_merge_arena/index.html` |
| `mini_game` | 参与TA的盖楼挑战，赢更多乐迷值 | 0 / 0 | 0/1 | 0 | `game.y.qq.com/tmegames/web_pages/qm_tonglou/index.html` |
| `page_browsed` | 勋章•封面限时福利！特邀嘉宾亲签惊喜掉落 | 2 / 2 | 1/1 | 1 | `y.qq.com/forest/MmBuRsz-tRmYo-yA/index.html` |
| `medal_praised_singer` | 为荣誉榜乐迷点赞 | 2 / 1 | 3/3 | 0 | 无网页入口 |
| `page_browsed` | 小红书分享你抽到的巅峰榜盲盒！赢随机艺人周边 | 2 / 2 | 1/1 | 1 | `i2.y.qq.com/n3/medal_collection/pages/medal_collection_v3/skin_blind_box.html` |
| `page_browsed` | 小红书分享你抽到的Star Power系列盲盒！赢泡泡玛特盲盒 | 2 / 2 | 1/1 | 1 | `i2.y.qq.com/n3/medal_collection/pages/medal_collection_v3/skin_blind_box.html` |
| `page_browsed` | 小红书分享你抽到的拾叶寻梦系列盲盒！赢泡泡玛特盲盒 | 2 / 2 | 1/1 | 1 | `i2.y.qq.com/n3/medal_collection/pages/medal_collection_v3/skin_blind_box.html` |
| `page_browsed` | 来QQ音乐年度颁奖礼当评委！小红书带#Q莱美 话题晒图抽惊喜盲盒！ | 2 / 1 | 1/1 | 1 | `y.qq.com/m/private_music_awards/index.html` |
| `medal_card_draw_card` | 抽1次TA的独家歌词卡 | 2 / 1 | 1/1 | 0 | `i2.y.qq.com/n3/client/pages/draw_cards/index.html` |
| `jump_external_app_singer` | 去逛逛TA的微博超话 | 2 / 1 | 1/1 | 0 | `weibo.com/p/10080857b3593b49a1cef3b2585f65295e0419` |

### 仍需已验证动作（9项）

| 类型 | 安全标题 | Status / BtnState | 任务次数 | NeedReportCondition | 公开 host/path |
| --- | --- | --- | --- | --- | --- |
| `watch_ads_new` | 看视频得大额乐迷值✨ | 0 / 0 | 0/1 | 0 | 无网页入口 |
| `watch_ads` | 看视频得乐迷值✨ | 0 / 0 | 0/8 | 0 | 无网页入口 |
| `watch_ads_spbox_singer` | 福利任务得乐迷值 | 0 / 0 | 0/8 | 0 | 无网页入口 |
| `watch_ads_blind_box_singer` | 看视频，开乐迷值盲盒 | 0 / 0 | 0/1 | 0 | `y.qq.com/m/client/medal_blind_box/index.html` |
| `listen_song` | 完整收听歌曲 | 0 / 0 | 0/6 | 0 | 无网页入口 |
| `share_song` | 分享歌曲 | 0 / 0 | 0/3 | 0 | 无网页入口 |
| `share_medal` | 分享乐迷勋章 | 0 / 0 | 0/3 | 0 | 无网页入口 |
| `mp_reward_light` | 看视频助力TA推广歌曲(独唱) | 0 / 0 | 0/2 | 0 | `y.qq.com/tmead/promotion/h5/fans-medal` |
| `ai_sing_singer` | 去唱TA的歌为TA应援 | 0 / 0 | 0/3 | 0 | `y.qq.com/n3/venus/pages/ai_timbre/event_detail.html` |

### 付费/购买类（12项）

| 类型 | 安全标题 | Status / BtnState | 任务次数 | NeedReportCondition | 公开 host/path |
| --- | --- | --- | --- | --- | --- |
| `open_medal_year_supvip_singer` | 宠粉限时4天！开超会双周卡 | 0 / 0 | 0/10 | 0 | `i2.y.qq.com/n3/cm/pages/popup/pay_ark_popup/index.html` |
| `open_medal_quarter_supvip_singer` | 开通超会双周卡，得2张勋章兑换券 | 0 / 0 | 0/6 | 0 | `i2.y.qq.com/n3/cm/pages/popup/pay_ark_popup/index.html` |
| `open_medal_week_supvip_singer` | 限时！开超会双周卡快速心动❤ | 0 / 0 | 0/1 | 0 | `i2.y.qq.com/n3/cm/pages/popup/pay_ark_popup/index.html` |
| `open_medal_day_supvip_singer` | 限时！开超会天卡快速心动❤ | 0 / 0 | 0/1 | 0 | `i2.y.qq.com/n3/cm/pages/popup/pay_ark_popup/index.html` |
| `buy_product_singer` | 付邮得QQ音乐生日勋章 | 0 / 0 | 0/2 | 0 | `i2.y.qq.com/n3/cm/pages/putao/product_detail/index.html` |
| `open_medal_month_supvip_singer` | 开超会双周卡！得连续心动补签卡 | 0 / 0 | 0/2 | 0 | `i2.y.qq.com/n3/cm/pages/popup/pay_ark_popup/index.html` |
| `buy_product_singer` | 「上新」购买超级会员月卡送蜡笔小新周边套餐 | 0 / 0 | 0/3 | 0 | `i2.y.qq.com/n3/cm/pages/putao/product_detail/index.html` |
| `buy_product_singer` | 「上新」购买超级会员季卡送相拥毯套餐 | 0 / 0 | 0/2 | 0 | `i2.y.qq.com/n3/cm/pages/putao/product_detail/index.html` |
| `buy_product_singer` | 「上新」购买超级会员4月卡送pingu保温杯套餐 | 0 / 0 | 0/1 | 0 | `i2.y.qq.com/n3/cm/pages/putao/product_detail/index.html` |
| `buy_product_singer` | 「上新」购买超级会员5月卡送蜡笔小新全套周边套餐 | 0 / 0 | 0/1 | 0 | `i2.y.qq.com/n3/cm/pages/putao/product_detail/index.html` |
| `mp_light_activity` | 付费助力推广TA的歌曲(独唱) | 0 / 0 | 0/3 | 0 | `y.qq.com/tmead/promotion/h5/fans-medal` |
| `buy_new_song_singer` | 支持1首TA的单曲(独唱) | 0 / 0 | 0/1 | 0 | `i2.y.qq.com/n3/cm/pages/album/buysong/index.html` |

## 可继续研究的边界

当前任务层面没有新增的免费领取入口可直接接入。农场的2/3、翻卡的扩展3/6，以及未完成的合成/盖楼均已进入已有免费实现；还需由对应业务的只读余额/前提确认是否允许继续，不应重新报告条件来凑进度。普通卡池是否还有免费领取机会由并行研究独立核对，此处不作余额或抽卡承诺。

AI唱歌的制作额度/音色前提、真实HTTP分享动作、听歌计入和广告完成凭证应沿各自已定位协议继续验证；不能仅因任务免费就把缺失前提改成成功。后续如服务端出现新任务类型或AVAILABLE/待领取状态，应重新盘点真实入口和免费资格，本次不预先扩大自动白名单。

## 独立歌词卡池新增机会：卡了个卡（只读预检与后续实测）

这不是勋章34项任务列表中的新条目，而是歌词卡池自己的
`music.medalCard.MedalCardTaskSrv / GetTaskList` 返回的 `TaskType=15`
（`ETaskTypeMatchCardGameTask`），标题为“挑战卡了个卡，赢惊喜奖品”。
AchievedTimes/TotalTimes为0/0，按钮“去挑战”；当前生产抽卡页对该类型
专门排除普通次数禁用判断，因此0/0不能解释成没有机会或无限奖励。
其真实 `Btn.Scheme` 指向公开 `game.y.qq.com/tmegames/qm_match_card/index.html`，
本记录不保存query或账号参数。

只读HTTP预检 `mapi.y.qq.com/match_card.MatchCardApi/GetStartPage` 成功，
当前 `LeftPlayTimes=1`，防作弊规则存在；`GetRewardInfo` 也成功。官方规则为
每个卡池每日可以反复挑战，通关后当日锁定、次日刷新；限时内同面三消，
清空全场通关，槽满或超时失败。通关后抽奖，奖励歌词卡抽卡机会
5/10/15/20/25/30次，对应公布概率40%/25%/15%/10%/6%/4%。
本轮没有请求GenerateOrderID、StartGame、ReportHeartbeat、SettleGame或CheckAdvert，
没有开局、消耗机会、抽奖或领取奖励。

已新增纯计算 `match_card_rules.py`，它没有网络或账号操作，按当前公开生产
OfficialMapAdapter生成一次固定牌局，再求解和逐步验证遮挡、7槽、同面三消。
固定地图为12张/2层和315张/19层；牌面在客户端用真实随机流分配，
不是由服务端给定seed。测试使用相同随机流运行官方原JS作逐值对照，
并核对地图SHA256。10项离线测试通过；315张地图固定随机seed 0至99
的100个样本均被合法清场，规划与回放耗时中位数约0.047秒，范围
0.031至0.110秒。这个离线样本结果不代表真实账号结算或奖励已验证。

生产游戏还要求开局流水、真实游戏期间的心跳和实际完成时刻。SettleGame
成功响应中的 `SettleInfo.RewardInfo` 已包含奖励，页面“收下奖品”只关闭弹窗；
不能通过直接提交通关标志替代生成和逐步解局。完整协议证据继续记录在
`http_match_card_notes.md`，账号协议整合由主执行器处理。

## 核对依据

后续已真实执行单局：双关 327 张牌按实际计时游玩，用时约 156.5 秒，12 次实时心跳；结算与独立读回确认奖励 5 次抽卡机会、余额 271 → 276、今日游戏机会 1 → 0。另有年度诗歌免费页面任务实际访问与回读确认奖励 1 次（270 → 271），本轮共新增 6 次抽卡机会，均未消耗。两条流程已接入现有全部免费门槛。所选勋章仍为 9/34；本页早先的只读描述指预检阶段，不代表后续未执行。详见 http_match_card_notes.md 和 http_card_visits.md。

- 本次仅HTTP只读 `music.medalHall.MedalTaskSrv / GetTaskList`；任务原始数据未落盘，临时分析文件仅包含上述脱敏字段。
- 当前本地 `src/modules/qq_tasks/core.py`：`_flatten_tasks`、`_task_done`、`_task_url`、`_task_capability`、`_task_view`、`complete_medal_tasks`。
- 当前 `star_detail.723eafafb400ec2d225d.bundle.js` 的状态枚举与 `Ta` 按钮判断，使用已核验公共缓存；SHA256为 `0e98d05e6c1115616328a8e27b69ae941031052dd6dada9998c295bc4d5655ec`。Status/BtnState枚举约位于字符8116/8716，`Ta`约位于1040222。没有将通用旧detail页规则覆盖当前歌手页。
- 初始34项盘点未改分类代码；已有针对浏览推广标题、灰色/结束任务、部分翻卡进度、部分农场进度、未知类型与条件标志的离线用例。后续独立“卡了个卡”研究新增了纯规则模块和上节所述10项离线测试。
