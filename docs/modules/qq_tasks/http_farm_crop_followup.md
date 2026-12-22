# QQ 音乐农场竹笋 224 种收、任务领奖与赛季进度 HTTP 核查

核查日期：2026-11-29（北京时间）。协议研究使用官方固定公开源码、已有 Cnf 配置及主任务提供的安全化摘要；后续账户实测由主任务完成，结果已独立回读。本研究子任务只整理证据，没有发账户请求。全程仅通过 HTTP，没有使用电脑控制或本机 QQ 音乐接口，也未重试已返回 HTTP 500 的飞花任务列表。

## 当前实测结果：单颗种收完成，普通任务奖励已到账

主任务仅种植、自然成熟并收获一颗竹笋 224，已独立确认普通任务 17 完成并领取其奖励：

- 普通任务 16 单次领奖后，金币 **20→30**、应援棒 **21→31**；随后出现任务 17，kind=3、param="1"、finish=0，预览奖励为 20 金币和 10 应援棒。
- 仅一次 Plant，竹笋库存 **2→1**；真实自然生长期为 **540 秒**，服务端成熟时间为 **2026-11-29 17:36:53 +08:00**。
- 成熟后使用真实 Tid，仅一次 Harvest；独立回读确认地块为空、竹笋库存仍为 **1**、任务 17 的 finish=1 且当时尚未领奖。
- 随后仅一次领取任务 17，独立确认金币 **30→50**、应援棒 **31→41**，当前任务推进到 18，错误列表为 `[]`。合计两次普通任务领奖，本轮获得 **30 金币和 20 应援棒**，剩余 **1 颗竹笋 224**。
- 外层勋章仍为 **9/34**，普通乐迷花 212 仍为 **2/3**。这颗竹笋不计为第三朵普通乐迷花，也不能据此声称飞花通行证进度增加。

没有使用催熟、广告、购买、开袋或其他道具；以下保留实验前判断及协议分析。

## 历史只读结论（普通任务 16 领取前）

任务 16 领取前，竹笋 224 已具备走普通免费种收协议的基本条件，但当时没有已核实的免费目标需要消耗它，因此当时判断应先保留两颗竹笋：

- 它不是外层普通乐迷花 pId=212，不能把竹笋计为该 2/3 任务缺少的第三朵。
- 当时读取的 category3 任务 1151 是任意植物种植数，进度 2/100，还差 98 次；两颗竹笋无法立即解锁该奖励。
- 飞花 category2 任务列表此前返回 HTTP 500，未重试。缺少对应任务类型、植物限制、目标数量和奖励 liveness，无法证明种植或收获 224 可以完成飞花任务。
- 公开源码将免费通行证经验更新与领取活动任务/挑战奖励相连，不能把普通 Plant/Harvest 的等级经验直接等同通行证 progress。

当时拟定的执行条件是：独立只读信息明确证明某项未完成免费目标接受 pId=224（或任意普通植物/本季植物），缺口不超过可用种子数，无需广告、购买、道具或升级，且已知奖励及最终回读字段。该保留判断只适用于任务 16 领取前；任务 17 随后提供了明确的单次普通收获目标，触发末节记录的单颗实测。

## 静态植物配置与实验前只读条件

官方 Cnf 的 pId=224：

| 字段 | 值 | 可确认含义 |
| --- | --- | --- |
| name | 竹笋 | 与普通乐迷花 212 不同物种 |
| type | 4 | 官方品质文案为传说 |
| scene | 0 | PlantSceneNormal，普通植物分类 |
| pT | 0 | PlantGrowType_NONE，非水生类型 |
| baseT / reBaseT | 540 / 0 秒 | 首次基础生长期约 9 分钟，无后续再生期 |
| hCnt | 1 | 一轮收获 |
| isOpen / isVisible | 1 / 1 | 配置开放、可见 |
| lvCoinPrice | 0 | 配置展示价格为零；不据此发起购买 |
| kbPack / adPack | [] / [] | 无礼包或广告奖励包配置 |
| adPackNum | 0 | 无该类广告包数量 |
| beginTime | 1793635200 | 与当时赛季 7 的活动开始时间一致 |
| havestExp | 461 | 农场等级经验配置，不是通行证经验保证 |
| fanN | 9 | 种子详情展示 txt_fans 的数值，不足以证明 QQ 乐迷值会加 9 |

主任务实验前独立只读摘要：同守护歌手检查通过；224 单批次当时有 2 颗，bId 为正整数、cts=[]、score 为空。Lands 共 64 行，已解锁、未锁定、空地仅 seq=7..15，共 9 块；其余未解锁。此处不保存或打印具体 bId、cts 内容、账号标识、会话或原响应。

已有 Lands 缓存也表明普通空地有 pT=0。场景枚举 scene=0 表示植物的普通分类，scene=1 才是 PlantSceneXG；它不是要求进入另一个付费地块的请求参数。官方普通单株 Plant 没有 scene、seasonId 或土地品质参数。

## 官方真实种植协议

plant_net.reqSeed（main 0-based 字符位置 2723523）从当前选中的自家地块取 seq，使用所选真实种子批次的 pId、bId，并构造：

    POST /game_smanor.Api/Plant
    {seq, pId, bId, rd, guideId, meta}

竹笋的 pId 应为 224；bId 必须来自同一条未耗尽的当前 SeedList 批次，不能拿其他植物/批次替换或自行编造。rd 来自官方 makeSeedRDValue，用于本次种植请求与地块状态关联；guideId、meta 按真实流程提供，不伪造广告、购买或房间凭证。

源码按 pId 与 bId 判断批次并在成功后扣减种子；onSeedResponse 读取业务 errCode、land、level、curExp 等，独立刷新失败地块。成功响应中的等级与经验只是农场资产，不是免费飞花任务已完成的证明。当前通用 run_free_farm 只面向普通乐迷花 212，且将等待上限设为 90 秒，不能直接把 224 塞进这个流程并声称它仍是同一免费花任务。

若继续种植，最小安全种植条件仍应同时包括：

1. 当前同一守护歌手，目标地块仍是自家、isUk=true、lock=false、pId=0、普通土壤 pT=0。
2. 最新 SeedList 中同一 pId=224、正 bId、num>0，且没有未核对的条件词条/积分元数据。
3. 配置仍为非广告、非礼包、非付费的现有种子；不为了凑条件调用 FreeBuy、购买、兑换、开袋、土地解锁或道具。
4. 明确的当前免费目标和领取规则已由只读结果证实，而非由植物名称或品质推断。
5. 单次提交后独立 Lands 确认 pId、seq、rd 及服务端时间，并读取 SeedList 验证对应库存减少。写结果未知时不重试。

## 自然成熟与收获协议

baseT=540 是基础配置，真正成熟时间以 Plant/Lands 返回的 begT、endT 为准；天气或已有被动效果可能改变实际区间，不能只固定等待 540 秒后假定成熟。

game_user.isPlantMature（1624467）要求地块 pId>0、begT/endT>0，且服务端同步时间达到 endT。plant_mgr.getPlantState（2657539）同样用 endT 判断可收果。正常流程可以等待真实时间并只读 Lands 确认；无需发催熟、广告、改时间、施肥或天气道具。

plant_net.reqHarvest（2753338）在自家、未锁定、确已成熟的地块上取得真实 Tid 后调用：

    POST /game_smanor.Api/Harvest
    {seq, pId, guideId, tid, device, ver:1}

其中 ver=1 是官方 HARVEST_VER_AD_SEED_SAFETY 枚举值，并不表示本次看过广告。官方客户端以当前设备元数据构造可选 device；现有纯 HTTP 普通花路径已验证可在不使用本机 QQ 接口的情况下省略该字段，不能为了竹笋伪造设备、广告或安全凭证。本研究子任务未执行该请求；主任务的单颗实测结果见末节。

官方 Harvest 设 retryTimes=0；业务 errCode=0 才进入成功分支，遇 verifyUrl/验证要求停止。返回可包含 land、fruits、seeds、exp、curExp、curBagCap 等；客户端更新农场等级、果实与可能的返还种子。不能预先保证 seeds 一定有掉落，更不能假定它会给普通乐迷花 212。

收获还可能因仓库满、地块变化、锁定、未成熟或安全验证被拒绝。源码有相应错误分支，不能靠自动升级仓库/土地、购买或换种来绕过。hCnt=1 的目标收获完成应以地块最终状态与返回资产、独立库存为准。

## 免费飞花进度如何归因

源码中 Plant 成功后只触发 EVENT_UPDATE_DAILY_TASK 的任务刷新：

- QuestTypePlantNum=2：种植总数。
- QuestTypePlantIdNum=8：指定植物种植数。
- QuestPlantFestivalNum=16：赛季植物种植。

Harvest 成功或部分错误回读后刷新 QuestTypeHarvestNum=3、QuestTypeHarvestIdNum=9。它们只是通知任务模块读取服务端状态，不是独立完成上报，也不能证明当前账号已经解锁相关任务。

飞花免费通行证的明确更新链：

- fly_flower_mgr.getTaskRewardSucess（1043775）：只在 activityType=Fly_Flower 时读取 activityInfo.cnf.liveness；大于零且通行证开放时才 notifyUpdatePassInfo，并触发飞入经验动画。
- reqQuestChallengeReward（1044508）：领取挑战奖励成功后读取当前 challengeCnf.liveness，再通知通行证信息回读。
- notifyUpdatePassInfo（约 1078426）只标记刷新并调用只读 SeasonPassInfo。主源码全部调用点位于活动任务/挑战奖励相关链路，未在 Plant/Harvest 成功分支找到直接调用。
- 通行证另有付费 SeasonPassRecharge 购买进度路径，不属于本研究允许范围。

因此必须先知道具体活动任务/挑战条件和 liveness，再真实完成条件、独立确认任务进度、按官方无付费领奖协议领取，最后用 SeasonPassInfo.orderList[].progress 验证免费经验变化。不能把 Harvest.exp、havestExp=461、fanN=9 或客户端刷新事件当作通行证奖励到账。

飞花活动入口本身还有 FunctionFlyFlower=12 解锁门槛；当前 Cnf 是 unlockLv=10、unlockLands=0、isOpen=true。这是活动功能等级门槛，并非传说竹笋需要付费升级某块土地。种植单株与详情逻辑中未发现 type=4 必须 VIP、广告或土地品质升级的前置判断；但这只是当前客户端与配置证据，不能替代服务端实际准入结果。

## 证据位置和边界

- 固定公开源码：https://game.y.qq.com/tmegames/plantgrow_qm/assets/main/index.68654.js。
- 长度 4,168,201 字符；SHA256：4f042dc222eb184b41f6fc5a1df3897889c7b2a622fa0781d3487dc68dcb9626。
- 0-based 字符位置：场景枚举约 1321946；水生类型枚举约 1322070；reqSeedList 2715600；makeSeedRDValue 2717857；reqSeed 2723523；reqLands 2752813；reqHarvest 2753338；updateTaskAfterPlant 2662852；isPlantMature 1624467；getTaskRewardSucess 1043775；reqQuestChallengeReward 1044508。
- 已有 Cnf 缓存版本：vPlant=141、vBase=159、vFuncUnlock=99；该静态配置文件 SHA256 为 e90bf5f249b14b3829132c371f0cc9b5ace5b88ef49b870d66aa4c14c26d06f0。
- 本研究子任务未新增账号业务 HTTP；最新种子和土地状态由主任务独立核对后提供安全摘要。没有保存完整账号响应。

任务 16 领取前的只读判断是保留两颗竹笋；任务 17 出现后，主任务按明确条件完成以下单颗实验。

## 单颗竹笋 HTTP 实验（已完成并核验奖励）

主任务先领取已完成的普通任务 16，并独立回读到金币 20→30、应援棒 21→31。随后出现真实任务 17：kind=3、param="1"、finish=0、未领取、本轮未通过、liveness=0，预览奖励为 20 金币和 10 应援棒。该条件提供了一个可核验的普通收获目标；它不保证飞花通行证经验。

客户端 gotoHarvestPlant（main 3536717）对 kind=3 直接调用 getCenterNearMatureSeq（2659087），仅按 isPlantMature 筛选，没有 pId、scene 或 type 过滤；kind=9 才解析 param[1] 并调用 getCenterNearMaturePlantIdSeq 按指定 pId 筛选。这支持用普通成熟竹笋验证 kind=3，但最终完成状态仍以服务端 GetQuestList 为准。

在这一明确目标下，主任务通过 HTTP 仅提交一次 pId=224 的 Plant，响应成功；独立库存回读确认竹笋种子 2→1。此次真实自然生长期为 540 秒，服务端实际成熟时间为 **2026-11-29 17:36:53 +08:00**。没有使用催熟、广告、购买、开袋或其他道具。

真实成熟后，主任务取得真实 Tid，仅提交一次 Harvest，随后独立回读 Lands、SeedList 和 GetQuestList，确认目标地块为空、竹笋种子仍为 1、任务 17 的 finish=1 且尚未领奖。这项服务端任务回读确认，普通收获一颗竹笋可完成本次 kind=3、param="1" 的任务 17。

主任务随后仅提交一次任务 17 领奖请求并成功，独立回读确认金币 30→50、应援棒 31→41，任务推进到 18，错误列表为 `[]`。加上此前任务 16 的金币 20→30、应援棒 21→31，本轮合计获得 **30 金币和 20 应援棒**，剩余 **1 颗竹笋 224**。

外层勋章仍为 9/34，普通乐迷花 212 仍为 2/3；此次竹笋收获及普通任务领奖不能算作第三朵普通乐迷花，也没有构成飞花通行证 progress 增加的证据。本研究子任务仅更新此文档，没有发起任何账户 HTTP 请求。
