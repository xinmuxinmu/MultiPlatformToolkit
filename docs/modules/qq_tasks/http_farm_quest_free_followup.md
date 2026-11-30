# 农场普通免费任务 HTTP 协议核实

核实日期：2026-11-29（Asia/Shanghai）。下列快照来自只读 HTTP。研究代理未执行领奖、条件上报、签到、种植、开箱、购买或兑换；实号后续试验结果由执行方另行追加。下列余额是领取前数值。

## 已落实范围

新模块 src/modules/qq_tasks/farm_quests.py 保留 claim_free_quest16(farm, singer)，另提供受限的 claim_free_quest17(farm, singer) 与 claim_free_quests(farm, singer)。单项只处理对应的 16 或 17，聚合入口顺序检查这两项，各最多写一次，不遍历 18 或其他任务，不执行任务条件。16 与 17 均已完成单次实号领奖和独立资产回验，结果详见下文。

| 用途 | 路径 | 固定请求 | 读取字段 |
| --- | --- | --- | --- |
| 普通任务状态 | /game_smanor.Api/GetQuestList | {"cateGoryType":1,"activityType":0} | seasonId、round、dailyQuestList |
| 农场金币 | /game_smanor.Api/RefreshItem | {"type":8} | assert 中 id=886 的 num |
| 应援棒与守护绑定 | /singer_fans.SingerFansApi/GetSupportHome | {} | singer.singerId、supportStickNum、support |

独立只读结果为金币 20、应援棒 21，守护主页的歌手与当前守护歌手一致。金币 num 为 ASCII 数字字符串，应援棒 supportStickNum 为非负整数。

Balance 不能代替金币查询：官方源码用它更新 UserAssetID.TICKET，对应丰收券，本模块不调用它。

## 官方公开源码

主脚本：

    https://game.y.qq.com/tmegames/plantgrow_qm/assets/main/index.68654.js
    4168201 字符
    SHA256 4f042dc222eb184b41f6fc5a1df3897889c7b2a622fa0781d3487dc68dcb9626

公共脚本：

    https://game.y.qq.com/tmegames/plantgrow_qm/assets/bundle_common/index.86cec.js
    3358473 字符
    SHA256 191f77801838be22bb1e8bf0a17fdf2d841b4a44262b4f5ae9fa72fc6d76e6df

以下位置是同版本本地文本的零基字符位置。

| 脚本/位置 | 内容 |
| --- | --- |
| main，1304615 | RefreshType.Refresh_Assert=8 |
| main，1664661–1665500 | GameUserMgr.reqMyAssets 构造 RefreshItem {type:8}，从 data.assert 刷新资产 |
| main，3591000 附近 | QQ 正式环境金币 886、联盟币 892、联盟赛事币 1025 |
| main，1326701/1326869 | ITEM_TYPE_Assert=2、ITEM_TYPE_EXP=103 |
| main，495655/508739 | QQ 环境 (itemType=2,itemId=1014) 显示应援棒并打开应援棒详情 |
| main，645399–645610 | reqGetTaskReward 调用 QuestFinishReward，retryTimes:0 |
| main，595459 | 普通任务领奖正文绑定当前 data.id/finishCount 和管理器 seasonId/round |
| common，2221524/2224147 | main_net.GetSupportHome 位于 SingerFansApi，AffectAssetType.NULL |
| common，2787503 | refreshSupportHome 使用空正文并校验守护歌手、非负整数 supportStickNum |

必须按 (itemType,itemId) 联合区分奖励。(2,1014) 是应援棒资产，不是经验（类型 103），也不是同号天气道具箱（类型 104）。

## 普通任务只读结果

官方分类：普通任务 category 1，飞花活动日常 category 2，新日常 category 3。普通任务 activityType=0。只读查过 category 1/3、activityType 0；category 2 的飞花查询曾返回 HTTP 500，本研究没有再次发送该组合。

category 1 的 dailyQuestList 是单个对象，包含 cnf/data，不能按列表处理。当前任务：

| 字段 | 核实值 |
| --- | --- |
| ID / 说明 | 16 / 种植1株雏菊 |
| questType / questParam | 2 / "1" |
| finishCount | 1 |
| isReward / roundIsOver | false / false |
| liveness / platRewards | "0" / 空列表 |
| 奖励 | (2,886)×10、(2,1014)×10 |

两条奖励均为 Bid=0、cts=[]、score 为空字符串，没有凭证字段。seasonId 为非负整数，round 为六位 ASCII 数字字符串；绑定值仅在进程内使用，不写入结果或日志。

category 3 的 newDailyInfo.taskList 有六项，均未达标：

| ID | 条件 | 进度 |
| --- | --- | --- |
| 1151 | 种植任意植物 100 株 | 2/100 |
| 1152 | 道具召唤天气 1 次 | 0/1 |
| 1153 | 获得任意进化 80 个 | 1/80 |
| 1154 | 完成订单 6 个 | 0/6 |
| 1155 | 对应商店购物 60 次 | 0/60 |
| 1156 | 对应商店购物 10 次 | 0/10 |

新日常日活跃和周活跃均为 0，领取索引列表为空，没有可领取活跃奖励。两个种子不足以完成 100 株条件，不能凭空补进度。

## 单次领奖与前置条件

路径为 POST /game_smanor.Api/QuestFinishReward。模块从同一次新鲜 GetQuestList 响应重建六个字段：

    {
      cateGoryType: 1,
      activityType: 0,
      seasonId: 刚读取的非负 int32,
      questId: 对应固定任务 16 或 17,
      currentValue: 1,
      round: 刚读取的六位 ASCII 数字字符串
    }

使用既有保存登录，通过正常 HTTPS 建立会话。不重放旧请求，不调用本机 QQ API，不伪造播放、分享、广告凭证或其他条件报告。

发送前必须同时满足：

- 当前守护歌手与指定歌手一致；读应援棒资产时再次校验绑定；写前再次查询当前守护歌手。
- category 1、activity 0，配置与进度对象 ID 都与所调用的固定任务一致。
- 任务 16 类型为 2、奖励金币 10/应援棒 10；任务 17 类型为 3、奖励金币 20/应援棒 10。两者条件都严格为 "1"、活跃值 0、实际进度为整数 1。大于 1 也超出本次窄范围。
- isReward=false、roundIsOver=false，platRewards 为空。
- 奖励严格匹配所选任务配置（16：金币 10、应援棒 10；17：金币 20、应援棒 10），六字段完整，不接受额外字段或重复奖励。
- 任务对象没有 token、proof、credential、signature、verify、SDK 等未核实凭证字段。
- 两个独立资产接口结构已完整解析。

已领、未达标、过轮次只返回 nothing_available，其他任务返回 outside_verified_scope。

## 回验和不重放

官方返回的 dailyInfo 可能已经推进到下个新手任务，不能只等原任务原位变成已领取。完整成功需要：

1. 领取响应分类正确，rewardArr 精确等于预览、platRewards 为空、dailyInfo 可解析。
2. 独立 GetQuestList 的分类、赛季、轮次仍与写前一致。
3. 独立任务与响应 dailyInfo 一致：同一个任务已领取，或任务编号向前推进且未过轮次。
4. 独立 RefreshItem 金币精确增加对应奖励（16 为 10、17 为 20），其余返回资产不变。
5. 独立 GetSupportHome 应援棒精确增加 10，歌手匹配，support 中应援值、等级及进度不变。
6. 写后再次查询当前守护歌手，确认未变。

写请求超时、HTTP 错误或响应格式不符后，四个只读入口仍逐个尝试，不因前一回验失败而停止后续查询，绝不重发领取。写后异常均 changed=True、state=unconfirmed。响应缺失但余额增加也不自动记为完整成功。

响应诊断只保留固定白名单字段的存在性/类型、公开奖励编号/数量和未知字段个数。奖励六个固定字段逐项保留类型，便于响应零值省略时分析。不复制未知键名、原消息、凭证、歌手编号、赛季或轮次值，不能为取回丢失响应重发领取。

两个独立调用接口为 claim_free_quest16(farm, singer) 与 claim_free_quest17(farm, singer)。成功结果字段：state、quest_id、claimed_tasks、changed、verified、rewards、readback。错误类型 QuestRewardError 提供 changed、farm_quest、readback、受约束的 error_source 和数值 error_code，不透传未知异常原文。生产开关由主执行器管理。

聚合入口 claim_free_quests(farm, singer) 顺序调用两个受限入口，汇总 quest_ids、claimed_tasks、rewards、changed、verified、quests（每项安全结果）。未命中或未达标只读；任何异常立即退出。若 16 已确认成功，随后 17 的预检失败，错误也保持 changed=True，汇总 state=partial 并保留已确认的数量和奖励；若某次写结果不确定，汇总 state=unconfirmed。错误的 readback 仍指失败单项，farm_quest 为聚合摘要。

## 首次单次实号验证

2026-11-29，主执行代理调用该 helper 只提交了一次任务 16 领奖。返回 state=claimed、verified=true；独立回验结果：

| 核对项 | 结果 |
| --- | --- |
| 金币 | 20 → 30，精确增加 10 |
| 应援棒 | 21 → 31，精确增加 10 |
| 守护绑定、赛季与轮次 | 前后一致 |
| 应援值与等级进度 | 未变化 |
| 普通任务 | 推进到 17，task_transition=advanced |
| 领取响应 | 两条奖励的六个字段齐全，匹配预览 |
| 回验错误 | 空列表 |

随后仅只读查询任务 17：类型 3（收获数量）、条件参数 "1"、实际进度 0，isReward=false、roundIsOver=false，奖励为金币 20 与应援棒 10。该次只读核实时未达到收获条件，没有为它发领奖；当时也未把 helper 范围扩到 17。

## 任务 17 的受限扩展与植物范围审计

在前述只读快照之后，经主执行代理指示新增了 17 独立入口与 16/17 聚合入口。本研究代理没有执行收获或领奖；主执行代理的 17 实号结果另记于下节。

本地同版本公开源码明确区分 QuestTypeHarvestNum=3（main1306704）与 QuestTypeHarvestIdNum=9（main1307004）。任务引导 gotoHarvestPlant（main3536717）只有类型 9 才拆取 questParam 的第二项植物编号，并调用 getCenterNearMaturePlantIdSeq；类型 3 直接调用 getCenterNearMatureSeq。前者在成熟之外检查 pId 相等，后者（main2659087）只判断 isPlantMature，不筛植物编号、scene 或植物类型。

普通 Harvest 成功后会刷新类型 3/9（main2757159）。UpdataTaskProg（main676867）只是调用任务读取，不在本地增加 finishCount。因此客户端语义支持任意普通成熟植物用于类型 3，包括已知配置 scene=0 的竹笋 224；服务端是否实际记入仍须在真实自然 Harvest 后通过 GetQuestList 独立确认，不能只根据刷新事件直接认定达标。

## 任务 17 的真实自然种收与单次领奖

2026-11-29，主执行代理使用普通种植接口仅种植一次竹笋 224，独立库存确认种子 2 → 1。实际等待 540 秒自然成熟后，仅提交一次普通 Harvest；返回 errCode=0，独立查询确认原地块为空、种子仍为 1，果实列表有 2 行。没有催熟、修改时间或伪造收获。

收获后的独立 GetQuestList 显示任务 17 的 finishCount=1、isReward=false、roundIsOver=false，确认这次普通竹笋自然收获真实计入类型 3。随后主执行代理单次调用 claim_free_quest17，返回 state=claimed、verified=true，独立回验结果：

| 核对项 | 结果 |
| --- | --- |
| 金币 | 30 → 50，精确增加 20 |
| 应援棒 | 31 → 41，精确增加 10 |
| 守护绑定、赛季与轮次 | 前后一致 |
| 应援值与等级进度 | 未变化 |
| 普通任务 | 推进到 18，task_transition=advanced |
| 回验错误 | 空列表 |

任务 16 与 17 两次已确认领奖合计增加金币 30、应援棒 20；这不等同于外层乐迷勋章任务已确认完成，后者必须独立查询。

## 任务 18 的只读边界

任务 17 领奖后，本研究代理使用保存登录，仅通过 HTTP 建立会话并独立读取普通任务列表，没有执行出售或领取。快照如下：

| 字段 | 只读结果 |
| --- | --- |
| 配置/进度任务编号 | 18 / 18 |
| 类型与条件 | questType=4、questParam="1" |
| 实际进度 | finishCount=0 |
| 状态 | isReward=false、roundIsOver=false |
| 活跃值 | liveness=0 |
| 奖励一 | itemType=2、itemId=1014、itemNum=20（应援棒 20） |
| 奖励二 | itemType=100、itemId=12、itemNum=2（种子 ID 12，共 2 枚） |

同版本主脚本 main1306753 定义 QuestTypeSellFruitNum=4，即出售果实数量；main1326744 定义 ITEM_TYPE_SEED=100。因此任务 18 条件为出售 1 个果实，当前未完成。种子 12 的植物名称未在本次核实，不根据编号猜测。

此任务未纳入 helper 或写接口允许范围，没有调用出售、条件上报或任务 18 领奖，也没有为继续推进而消耗果实。

## 任务 18 的单次出售与领奖实测

2026-11-29 晚间，重新读取守护歌手、仓库、金币和任务状态后，使用仓库中干净的竹笋果实批次（pId=224、bid=4、数量 2、cts 为空、未锁定）仅出售 1 个。请求严格采用官方 `WarehouseSellAll` 结构：`bids=[{bid:4,num:1}]`、按该批次单价计算 `totalCoin`、一次性 `Tid`、`groups=[]`，引导号按官方 `Guide_Sell=3` 传入。

独立回读确认：该批次数量 2→1、金币增加 149、普通任务 18 进度变为 1/1，未重复出售。随后只提交一次 `QuestFinishReward`，并按任务预览严格校验奖励：应援棒 20（itemType=2,itemId=1014）与种子 ID 12 两颗（itemType=100,itemId=12）。独立回读确认应援棒 41→61、种子 ID 12 为 0→2、金币 199 不变、任务推进到下一项，守护歌手与赛季/轮次一致，错误列表为空。

本次没有使用 pId=9999 或带 `cts` 的批次，没有购买、广告、催熟、开袋、条件上报或重放写请求。`farm_actions.py` 新增出售请求白名单与单次回读，`farm_quests.py` 新增任务 18 的受限领奖入口；现有农场测试 64 项通过。

任务推进后的下一项为任务 19（购买 pId=12 雏菊 1 次），奖励预览为金币 20 与应援棒 20；当前 `ShopList` 没有 pId=12 的免费商品，现有商店条目为付费/广告或已领取的乐迷花免费额度，因此没有继续购买或伪造条件。

## 图鉴进度奖励

公开脚本没有找到独立 Achievement 模块，另查了图鉴。只读 HandBookList {bookType:1,scene:0} 的普通植物列表为空；bookType 2 的进化条目 ID 2 为 getCount=1、getCountMax=500、reward=false，未达标。没有调用 HandBookReward。

## 离线验证

    .venv/Scripts/python.exe -X utf8 -m unittest discover -s tests -p "test_qq_farm_quest*.py" -v

原任务 16 的 25 项全部保留通过，新增任务 17 与聚合入口 17 项，共 42 项通过。测试不加载账号、不联网，覆盖精确单次写、教程推进、重复调用只读、已领/未达标/过轮次、任务奖励严格校验、守护绑定变化、资产异常、余额精确增量、其他资产或应援值变化、赛季轮次变化、写异常后全部只读回验、响应与任务不一致、错误与诊断脱敏，以及聚合入口不扩到 18、前项成功不掩盖后项失败、后项预检失败不抹去前项已发生的写入。

主执行代理在收尾时运行完整 QQ 回归：402 项，390 项通过、12 项跳过，无失败。
