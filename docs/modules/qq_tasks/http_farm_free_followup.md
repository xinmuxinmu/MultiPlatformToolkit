# QQ 音乐农场免费来源后续核查

研究日期：2026-11-29（北京时间）。本子任务只使用现有登录态与纯 HTTP，没有电脑控制、本机 QQ 接口、广告、购买、兑换、补签、开箱或条件完成上报。账号实测由主任务单独执行；本子任务没有发账号写请求。

## 第三颗免费乐迷花

原有真实种收已令外层任务达到 2/3。先前确认每日免费种子已领；本次再次只读 SeedList，普通乐迷花 pId=212 没有库存条目。

追加来源检查：

- PropList {}：当前只拥有 id=19、num=1。官方配置将 19 定义为「金闪瓶」，使已有植物进化出黄金，不会生成种子。没有 1007/1008 种子袋。
- Cnf {vPlant:0,vBase:0}：1007 是优良种子袋，1008 是稀有种子袋，1011 是优良道具箱。1011 的说明为「随机获得1个优良品质的道具。」本次未开箱。配置中未发现其他直接 itemType=100、itemId=212 奖励条目。
- 官方 mail_net 将 MailList 与 ClaimAttachment 分开。本次只调用 /game_mailbox_api.GameMailboxApi/MailList，参数 Page=1、PageSize=50、MergeCallbackRewards=false，避免合并待处理回调奖励；返回 Total=0、UnreadCount=0。没有领附件、标已读或删除。
- Activity {aid:-1} 返回飞花活动 aid=1、seasonId=7。官方 fly_flower_mgr 对应只读参数是 GetQuestList {cateGoryType:2,activityType:1}；进一步读取时请求失败，未重复，未取得活动任务内容。因此不能把“活动开放”解释为存在免费乐迷花奖励。先前类别 1、3 检查也未找到直接乐迷花奖励，但不覆盖本次未取得的活动任务。
- SignInPage 的累计档位为 3、7、15、26 天，当时均 canClaim=false。累计奖励没有直接普通乐迷花；整月 dayList 也没有 itemType=100、itemId=212 的直接奖励。随机种子袋不构成确定的普通乐迷花来源。

尚未找到可以确定补齐当天第三颗普通乐迷花的新免费来源。没有重放每日 FreeBuy，也没有把剩余的广告/丰收券商品当成免费领取。

## 基础签到源码与真实结果

只读 SignInPage 确认当时为 2026-11-29，todaySigned=false、signedCount=0；当日唯一行 day=29、isSigned=false、canMakeup=false。基础预览为 itemType=104、itemId=1011、itemNum=1，即一个优良道具箱。adMultiplier=2 表示后续可选广告倍增。

官方 sign_in_mgr 行为：

1. HttpSignInPage({}) 取得状态；OpenSignInPop 只在今日未签且存在当日未签行时继续。
2. GetSignInReward 固定调用 HttpSignIn({})，后者从 t.data.signedCount 更新次数，上层读取 e.data.rewardArr。
3. 即使 adMultiplier 大于 1，也先取得基础奖励，再打开广告倍增弹窗。补签为另一个 SignInMakeup 方法；累计奖为 ClaimSignInProgress，不属于基础签到。
4. GameNetUtil.getFullReqUrl 在 QQ 音乐生产环境将未指定 serverName 的 SignIn 解析为 /game_smanor.Api/SignIn。
5. GameNetUtil 到 NetBase 将业务 data 原样传给 requestWithSign；未发现 GameTid 自动向该空对象注入流水。
6. 官方 QQ SDK 的 signRequest 将 _baseRequest 得到的原始 JSON 包成 code=0、data=原始JSON；NetBase 继续取 data，rspArgs 仅校验 rewardArr 存在，没有重命名奖励或计数字段。

主任务随后只执行了一次独立基础签到探针。请求通过签前检查，但写请求阶段返回未完整确认，helper 抛出 changed=true。主任务没有重发，并独立读取到 todaySigned 仍为 false、signedCount 仍为 0、今日行仍未签；勋章保持 9/34，种花保持 2/3。因此本次不能宣称基础签到 HTTP 已接通，也不能把源码里的免费路径当成实测成功。

旧异常处理未保留具体安全错误类别/数字码，该次响应无法从后来的页面状态还原。当前源码未发现 rewardArr/signedCount 包装层不匹配，但实际失败原因尚未确定。不能通过重放同一写请求补采旧响应。

## 当前代码状态

farm_actions.py 中保留 claim_free_daily_sign_in 作为待排障的独立探针，已从 run_free_farm 自动种收流程移除。自动种收不会因未签到或种子不足而调用 SignIn。need=0 仍不创建会话或读取账号；当前 core 不会为已完成种花任务触发农场，独立每日签到入口未接入，也未修改 core/config。

独立探针仅允许 SignInPage {} 与 SignIn {}，拒绝附加参数、补签、累计奖；签前核对实际守护歌手、北京时间年月日、serverTs、todayEndTs、今日唯一行及状态一致性。仅在响应基础奖励与预览一致、次数增加一且同日独立回读已签时才返回成功。写入后任何未知结果都 changed=true、不重试；安全部分状态为 unconfirmed，不报告奖励已领取。

FarmError 现在保留安全 error_source 与数字 error_code：HTTP 状态、API 数字错误、transport 或 verification。签到异常会保留这些已经安全化的原因，不输出服务器原文、URL、Cookie、会话或账号标识。

离线测试包含基础签到探针的预检/奖励/回读、已签不写、未知写不重试、安全错误保留，以及自动种收绝不调用未证实签到。离线夹具成功不能替代账号实测结果。

## 固定官方资源

- 入口：https://game.y.qq.com/tmegames/plantgrow_qm/index.html
- src/settings.c0570.js：SHA256 4a650133170d5671e51781cfad8203b3fab3451f85909aad2697ea7b436fd9a2。
- assets/main/index.68654.js：4,168,201 字符，SHA256 4f042dc222eb184b41f6fc5a1df3897889c7b2a622fa0781d3487dc68dcb9626。
- assets/bundle_common/index.86cec.js：3,358,473 字符，SHA256 191f77801838be22bb1e8bf0a17fdf2d841b4a44262b4f5ae9fa72fc6d76e6df。
- https://game.y.qq.com/tmegames/common/tmegame-ext-gift-qm-v9.6.7-7f065c4a-release.js：597,080 字符，SHA256 6f9f0ea44ad529707ed3149d34812e1769dfd9b428354262aac86d5601bc1011。

源码通过 HTTP 在内存中解析，没有将完整资源或账号响应落盘。
