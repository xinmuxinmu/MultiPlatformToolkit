# 2027-01-01 月初适配、矿工最终校验与卡了个卡未确认续接

执行环境：只走 HTTP 后台（`http_only=true`、`miner_browser_enable=false`），未控制桌面、浏览器、客户端或模拟器。

## 背景

14:39 的一键执行在 14:47:16 后因执行环境离线中断，14:59 断线时 `resume_run.py` 停在卡了个卡步骤（`changed=true`，无回读）。恢复后只读核验并补跑：

- 家族周奖励：领取第 5 档（乐迷值 +40、扭蛋券 +1、加速卡 +1）与第 4 档（乐迷值 +40、扭蛋券 +1），领取次数 2 → 0。
- 乐迷抽抽乐：21 次（幸运池 20 + 超会池 1，服务端另赠超会球 1），共 245 乐迷值，余 2 个幸运球；本轮 20 次上限已到。
- 歌词卡免费访问/看视频抽卡机会：无待办（看视频 8/8），纯只读。
- 卡了个卡与星光矿工当时未重开，余额 705。

## 当月宝箱：月份编号不补零

原 `monthly_box._snapshot` 以 `f"{medal}-{年}-{月:02d}"` 构造 BoxID；2027 年 1 月服务端返回 `974436-2027-1`，读取失败报「当月宝箱读取或校验失败」。

现改为校验服务端 `BoxID` 是否匹配 `<勋章ID>-<4位年>-<1或2位月>` 且年月等于北京时间当月，奖励 ID 正则使用服务端 BoxID 本身。修复后实测返回 `nothing_available`（经验 0/2，当月宝箱暂无可领）。`qq_tasks` 目录内没有其他本地拼月份的位置。

## 农场免费通行证：新赛季直接种子

赛季 9（begT 1798646400，endT 1801065600）第 1 档免费轨奖励为 `{itemType:100, itemId:319, itemNum:"1"}`，不在原已核对白名单 `(100, 274)`，报「通行证奖励超出已核对的免费范围」。

`_DIRECT_SEEDS` 扩为 `((100, 274), (100, 319))`，按实际单一奖励种类核对种子库存。实测领取 1 档，种子 319 库存 0 → 1，其余回读通过，付费轨保持锁定。白名单仍是逐项核对过的种子表：后续赛季若换新种子，或可领档位混合多种奖励，仍会跳过并提示，不会猜测领取。

## 星光矿工：最终校验过严

12-29、12-30、12-31、01-01 的每日 marker 均为 `pending_verification`：其中 12-30、12-31 余额不变，01-01 余额 705 → 706（+1 抽卡机会）。这几天的最终校验要求：

- `SettleInfo.FinalScore == 本局累计分`，缺省值按 0 比较；
- `RewardInfo.RewardName in ("抽卡机会", "抽卡次数")`。

核对官方前端（`data/qq_tasks/miner_assets/index.web.105681.6683a6d0.js`）确认：`FinalScore` 是可选读取（`typeof ... === "number"` 才采用，否则保留本地分数）；奖励名由服务端下发、默认回退「奖励」，歌词卡池里的奖励配置名带卡池前缀（例如「歌词卡抽卡机会」）。因此缺失的 `FinalScore` 和带前缀的奖励名都会误报。

修改（`miner_http.py`）：

- `FinalScore` 仅在响应返回且非 null 时，要求等于最近一关由 `SettleLevel.CurrentScore` 已确认的累计分；缺省时依赖逐关已确认的分数。
- `RewardInfo` 缺失按 0 奖励；奖励名接受可打印、≤32 字、包含「抽卡」且含「机会」或「次数」的短语。
- 校验不通过时，把 `expected_score`、`final_score_present`、`final_score`、`reward_num`、`reward_name_ok`、`reward_name` 写入待确认 marker，便于下一天核对。
- 独立回读门槛不变：体力正好 -1、普通卡池余额正好 +earned。

改动已离线覆盖；下一次免费体力时实测到账。

## 卡了个卡：执行日记与未确认续接

新增按账号、卡池、北京时间日期的执行日记 `data/qq_tasks/match_runs/<YYYY-MM-DD>-<账号指纹24位>-<卡池>.json`，不保存订单号、cookie、token 等凭据。

- 预检（首页、任务、奖励规则、资源版本）全部通过后，在 `GenerateOrderID` 前写入 `start_attempted`（记录 `remaining_before`、`balance_before`、`attempts`）。
- `StartGame` 成功后记 `playing`；核验通过记 `verified`（含 `earned`、`remaining_after`、`balance_after`）；真实超时且服务端确认 2 的记 `failed`（`verified=true`）；异常记 `pending_verification`。
- 同一天再次进入：`verified/failed` 不重开；未确认记录先只读核验「剩余次数、抽卡余额、任务进度」，三者与开工前快照完全一致且当日尝试次数 < 2 时允许自动续接 1 次，否则保持待确认并抛 `changed=true`（不重复写）。
- `core._run_card_pools` 对 `pending` 计数并给 warn 日志，不再把未确认续接记录成普通跳过。

### 实号执行（18:41–18:45）

- 预检：`LeftPlayTimes=1`、`RuleID=4`、`GetCardHomepage.RemainDraws=706`。
- 两关真实通关：点击 327、消除 327、峰值卡槽 7、`elapsed_ms=201628`、`heartbeat_count=17`；`SettleGame` 返回 ClearStatus 1，奖励 15 次抽卡机会。
- 独立回读：剩余次数 1 → 0，余额 706 → 721；日记落 `verified`（`earned=15`）。
- 说明：14:59 断线的那次未确认尝试实际未扣次、未到账。

## 仍无法经 HTTP 补全的免费待办

这些不是本地逻辑缺失，而是缺少可合规取得的服务端凭据或真实行为：

- 看视频广告类（主任务看视频得大乐迷值/盲盒/福利任务/推广，额外入口二次激励×4、勋章盲盒惊喜、好礼N选1、看视频得乐迷值、免费领礼物）：需原生广告 SDK 的完成凭据，不伪造、不拼凑。
- 歌词卡盲盒（广告子进度 0/4，票 0）、翻卡/星光矿工/合成的广告加次数或体力：同上。
- 限时惊喜下载类：需广告 SDK 资格与真实安装/激活。
- 完整收听（勋章 0/6、卡池 10 分钟 0/10）：网页收听计账链路未验证，不扩大试错。
- 歌曲推广（看视频助力独唱 0/2）：需广告完成凭据。
- 去唱 TA 的歌应援、邀请好友首次抽卡：需本人演唱、真实好友，不做虚假账号或上传。

## 测试

`tests/test_qq_*.py`：**867 passed, 12 skipped, 1500 subtests passed**。

- `tests/test_qq_match_card_game.py`：新增 `JournalTests` 5 例（成功落 verified、未确认但回读未变时续接一次并成功、回读变化不重开、第二次未确认不重开、真实超时核实后不再挑战）。
- `tests/test_qq_miner_http.py`：新增 3 例（带前缀奖励名/缺省 FinalScore 接受、失败局无 RewardInfo 记 0、分数或奖励名冲突保留诊断）。
- `tests/test_qq_tasks_core.py`：补 `pending` 计数用例。
- 前序：`tests/test_qq_monthly_box.py`（不补零月份可领/错月拒绝）、`tests/test_qq_farm_rewards.py`（新赛季直接种子）。
