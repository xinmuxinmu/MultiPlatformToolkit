# QQ 音乐农场飞花活动与免费通行证 HTTP 核查

研究日期：2026-11-29（北京时间）。本研究子任务使用现有登录态和官方公开脚本，仅发只读业务 HTTP；未使用电脑控制、本机 QQ 音乐接口，也没有发送领奖、签到、购买、兑换、开袋或任务完成上报。主任务随后执行了一次独立真实领奖，下文区分源码、只读预览和该次真实结果；该写请求不再重放。

## 活动任务列表的确切参数与 HTTP 500

官方 fly_flower_mgr.reqFlyFlowerTasks 构造 cmdName=GetQuestList，data={cateGoryType:2,activityType:1}，affectUserAssetType=NULL，notAllowEmptyData=true。

枚举 QuestCateGoryActivityDaily=2、ActivityType_Fly_Flower=1。没有额外 seasonId、round 或 serverName 参数。QQ 音乐正式环境默认服务是 Api，请求路径为 /game_smanor.Api/GetQuestList；网络封装将业务 data 原样传入底层签名 HTTP。

官方入口先检查活动与功能解锁，再通过 FlyFlowerInfo {aid:1} 读取当前赛季；任务页 onEnable/initActivityTasks 调用上述 reqFlyFlowerTasks。任务响应读取 activityQuestList、seasonId、round。

本次在同守护歌手验证后，按源码各执行一次只读请求：

- FlyFlowerInfo {aid:1} 成功。aid=1、seasonId=7、warOrderIsOpen=true、challengeIsOpen=true；红点 huaQuest=true、huaWarOrder=true，huaLiveness=false、huaChallenge=false。
- GetQuestList {cateGoryType:2,activityType:1} 返回 HTTP 500，安全错误为 source=http, code=500。未重试。

因此旧失败不能归咎于已知的类别、服务名或参数拼写错误；但也无法仅凭 HTTP 500 确定服务端根因。huaQuest=true 不是具体任务或具体奖励的证明，尚未取得该页完整任务列表。

## 不依赖任务列表的通行证只读路径

官方 fly_flower_passport_mgr.getSeasonPassInfoReq 调用 /game_smanor.Api/SeasonPassInfo，data={seasonId:FlyFlowerMgr.instance.seasonId}，affectUserAssetType=NULL，notAllowEmptyData=true。

业务响应字段包括：

- st：本次响应的服务端时间，数字字符串。
- endTs：通行证结束时间；本次与活动 endT 完全一致。
- payState：布尔值，是否已解锁付费轨。
- orderList[]：progressId、progress、progressConf 为整数，rewardState、payRewardState 为布尔值；rewards 是免费左轨预览，payRewards 是付费右轨预览。
- goodsId、progressGoodsId、价格、付费总奖励等展示字段；免费领奖不携带这些字段。

官方 updateLocalData 的判定：finished = progress >= progressConf；leftCanGet = finished && !rewardState；rightCanGet = payState && finished && !payRewardState。

本次只读结果共 50 档，payState=false。仅免费第 1 档达标待领，progress=0、progressConf=0、rewardState=false，免费已领档数为 0。第 1 档预览：

    {"itemType":104,"Bid":0,"itemId":1018,"itemNum":"2","cts":[],"score":""}

所有 50 档的免费预览均没有直接 itemType=100,itemId=212 奖励。

## 1018 的准确分类

只读 Cnf {vPlant:0,vBase:0} 将 propBoxCnfList.id=1018 定义为：

- 中文名：赛季种子袋。
- 描述：随机获得一个当前赛季的传说种子。
- rarity=4。

官方 ItemType.ITEM_TYPE_BOX=104，所以当前免费预览是 2 个随机赛季传说种子袋。同一配置还有 id=1018 的「宝石精华」，但其命名空间是 ITEM_TYPE_ESSENCE=105，不能混淆。它们均不是普通乐迷花种子 ITEM_TYPE_SEED=100,pId=212 的确定来源。

本研究子任务未领取也未打开种子袋。主任务后续单次领奖已令免费档位变为已领，但不能据此宣称两袋进入道具库存，更不表示第三颗普通乐迷花已经取得。

## 免费领奖最小协议及付费分离

官方 getSeasonPassRewardsReq 只调用 /game_smanor.Api/SeasonPassRewards，data={seasonId:FlyFlowerMgr.instance.seasonId}，affectUserAssetType=CHANGE，notAllowEmptyData=true，retryTimes=0。

这是当前赛季批量领取，没有逐档 id、tid、价格、支付订单、兑换或开袋参数。客户端成功分支读取业务 data.rewards 并调用 mySelf.addRewards，再把已达标档位的免费状态更新为已领；付费轨是否更新由 isUnlocked 控制。ErrActivityNoPassReward 表示没有可领奖励。

付费解锁是独立 unlockSeasonPassReq：先生成订单，再发 SeasonPassRecharge，参数包括 payType=PAY_TYPE_Active、goodsId、orderId、price、payExt、goodsCnt 等。购买通行证进度也是 SeasonPassRecharge 的另一付费类型。免费 helper 不调用这些方法，且只接受 payState=false。

SeasonPassRewards.rewards 是源码确认的成功响应字段。初版实现保守要求返回奖励行与完整预览中已观察到的标准结构一致并精确匹配；结构不符仍做独立只读回读，标记 changed=true，不重发。首次真实响应没有保留，不能从后来的状态还原其结构；当前验证门槛保留作实验性保守门槛，不能据此认为正式奖励必然仍是 104/1018。

## 主任务单次真实结果与奖励展开线索

主任务已且只已发送一次 SeasonPassRewards。helper 抛出 changed=true，独立安全回读确认：

- 守护歌手与活动仍匹配。
- 免费第 1 档 rewardState 已从 false 变为 true；付费仍锁定，进度和配置未变。
- PropList 的 1018 数量仍为 0→0；库存未满足原验证条件。
- 写响应奖励解析未通过，未取得可保留的 HTTP/API 数字错误码。原响应只存在于已退出进程的局部变量，未落盘，无法补采；绝不重放写请求来恢复它。
- 外层勋章 9/34，普通乐迷花任务仍 2/3。

主任务随后单独只读 SeedList，并与当日 11:16:21 旧基线按 pId/num 聚合比较：pId=212 乐迷花 1→0（已知此前真实种收可解释），pId=224 竹笋 0→2，当前种子总数 2。这是当日基线与当前的差异，并非领奖紧前基线；本研究子任务没有更近的 SeedList 读取，不能补造即时 pre=0 证据。

公开源码追加证据：

- mySelf.addRewards（main 0-based 字符位置 1642851）只把 ITEM_TYPE_SEED=100 交给 addSeed、ITEM_TYPE_ITEM=101 交给 addProp，并处理若干资产/装扮类型；没有 ITEM_TYPE_BOX=104 分支。未找到该函数把展示种子袋加入道具库存的逻辑。
- SeasonPassRewards 成功分支只消费 t.rewards；通行证 UI 的 onClickGetReward（约 1108168）只展示同一 t.data.rewards 并更新 UI，没有额外 PropUse、开箱或种子袋领取 HTTP。
- Cnf 的 pId=224 是「竹笋」，type=4（官方品质文案为传说），baseT=540、scene=0、beginTime=1793635200。该开始时间与当前 seasonId=7 的活动 begT 一致。1018 的公开配置只有名称、描述、稀有度和图标，没有可核对的随机成员表。

这些证据与“服务器在领取时把两份 1018 展示奖励直接展开为两颗 224 种子”的解释相符，且没有发额外开袋请求；但首响应已丢失，也缺少领奖紧前的种子基线，不能把该解释写成已完整验证的响应协议或因果结论。未发现需要为此再发开袋/使用道具请求的前端调用链，未进行这些写操作。

生产自动入口已关闭此实验领奖 helper。保留可选 flag 与独立排障 helper，不把本次返回误报为“2 袋到账”，不把 224 当成普通乐迷花 212。

## 独立回读与实现边界

新增 src/modules/qq_tasks/farm_rewards.py，入口 claim_free_season_pass(farm, singer, *, clock=time.time)。只使用传入的 farm.request，不自行建立登录态或访问本机接口。预检请求：

1. 同守护歌手检查。
2. Activity {aid:-1} 取得完整活动列表；要求唯一 aid=1、正 seasonId、当前时段开放，响应 tn 与当前时间相差不超过 300 秒。官方的按活动刷新还支持 {aid:1}；本次研究只读观察到 {pls,tn}，飞花行包含 aid,seasonId,begT,endT,seasonCdnKey。
3. FlyFlowerInfo {aid:1} 交叉验证 aid、seasonId，要求 warOrderIsOpen=true。
4. SeasonPassInfo {seasonId} 校验 st 新鲜、endTs 等于该活动 endT、完整无重复档位和奖励预览、明确的布尔状态。只有 payState=false 且全部待领免费奖励均为已核对 104/1018 才继续。
5. PropList {} 读取领取前库存；业务响应是 {items,tid}，道具行是 {id,num,lock,boxContent}。仅使用 items[].id/num，不保存或输出 tid；目标袋要求未锁定且 boxContent=[]。本次研究读取时 1018 库存为 0。
6. 再次核对守护歌手，最多发送一次 SeasonPassRewards {seasonId}。

无论写响应成功、结构不符、API/HTTP 错误或传输异常，随后分别做一次同歌手检查、FlyFlowerInfo、SeasonPassInfo、PropList 回读；某项失败不会阻止其余只读查询。实验 helper 保留原保守门槛：只有返回奖励精确匹配预览、所有原待领档的 rewardState 变为 true、其他档位与进度/预览不变、付费仍锁定，以及 1018 库存精确增加预览数量，才返回 state=claimed,verified=true；该门槛尚不适合可能的服务端奖励展开，故未恢复自动入口。

响应未知或任一核验不足时抛出 SeasonPassError（继承 FarmError），changed=true，并附 season_pass/readback 安全摘要。摘要只含状态、数量、固定阶段名及安全错误来源/数字码，不包含 Cookie、账号标识、会话、账户完整响应或道具 tid。不得根据异常重放同一写请求。

未知结果后新增诊断只保存 response_shape：固定字段存在性、JSON 类型、奖励数及可安全解析的公开奖励 type/id/num；未识别字段只记数量，不保存键名、消息或原始值。还增加领取前和领取后各一次 SeedList，只按 pId 聚合数量，输出差异，不保存 bId、cts、score 或完整种子行；该诊断不放宽原成功条件。它们无法补回已经丢失的首次响应，也不能用来重放首次领奖。

离线测试 tests/test_qq_farm_rewards.py 共 23 项，覆盖精确最小请求、完整预览、付费/广告/兑换/开袋隔离、活动/时效/赛季绑定、单次写、未知写后继续只读、数量精确核对及日志脱敏。模拟“返回 100/224 且种子 +2”仍抛 changed=true，只保留安全线索，不替代未知首次响应。离线通过不能替代真实协议验证。

## 官方资源与可复查位置

公开入口：https://game.y.qq.com/tmegames/plantgrow_qm/index.html。源码仅通过 HTTP 在内存解析，未保存完整远程资源或完整账号响应。

- assets/main/index.68654.js：4,168,201 字符；SHA256 4f042dc222eb184b41f6fc5a1df3897889c7b2a622fa0781d3487dc68dcb9626。以下是此固定资源的 0-based 字符位置：
  - fly_flower_mgr 模块：1030081；reqFlyFlowerInfo 请求约 1042028；reqFlyFlowerTasks 约 1042776。
  - fly_flower_passport_mgr 模块：1063254；getSeasonPassInfoReq：1067237；getSeasonPassRewardsReq：1068699；付费 unlockSeasonPassReq：1070433；updateLocalData：1076459。
  - game_net_util 模块：1414595；prop_mgr.reqPropList 的 cmdName：3156501。
- assets/bundle_common/index.86cec.js：3,358,473 字符；SHA256 191f77801838be22bb1e8bf0a17fdf2d841b4a44262b4f5ae9fa72fc6d76e6df。

本次没有重放先前结果未知的 SignIn，没有再次领取已用的 FreeBuy，也没有尝试通过随机开袋补齐普通乐迷花。
