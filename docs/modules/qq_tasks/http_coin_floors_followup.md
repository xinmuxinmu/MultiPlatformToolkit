# 金币中心另一套楼层：免费入口发现

研究日期：2026-11-29，Asia/Shanghai。所有账户查询只用保存的现有登录态，通过 HTTPS RPC 完成；没有浏览器、桌面或客户端桥接操作。

## 与普通积分中心的区别

正式积分中心脚本 index.ba5f670626dedb993e2e.bundle.js（SHA256 6cd00cc1e57d63612f5451ab82b2d3853b34eed9edd09543e0655042aa426862）模块 179、191 使用另一套金币楼层配置。模块 4 导出的页面常量 Zt0DV0 被实际调用方作为 kk 传入：

    {"module":"music.activeCenter.ActiveCenterZoneSvr","method":"GetFloors","param":{"release":1,"withDuiba":true,"kk":"Zt0DV0"}}

该参数来自正式调用方，不是遍历或猜测。只捕获 webpack 模块函数并分析文本，没有执行页面入口。与 [普通积分中心盘点](http_points_free_followup.md) 的 withDuiba:false / 6 楼层结果是两个配置，不能合并计为新增任务或领奖。

## 本次只读结果

RPC 与业务状态均为 0，共 15 楼层。金币玩法楼层 FloorType=30100 包含 19 个 PlayAct=7000 入口，均为跳转型 PlayType=skip，没有在楼层内声明免费领取状态。整个配置没有 ActTask 节点；“定时领金币”虽存在于通用脚本，但当前楼层没有提供该任务 ID，未构造任务请求。

| 入口 | 初步边界 / 后续记录 |
| --- | --- |
| 免费领礼物、免费领数专 | 前者裸页，后者仅公开 ADTAG=LJJGW；没有 pageid。见 [活动复核](http_coin_activities_followup.md) |
| 天天抽奖 | 根据真实 lotteryRemain 区分免费次数与广告；见活动复核 |
| 听歌挑战赛 | 开始挑战明确消耗金币，未报名 |
| 摇钱树 | 独立小游戏，见 [摇钱树研究](http_moneytree_free_followup.md) |
| 砸金蛋 | 独立小游戏普通签到与免费开局分开核查，见 [金蛋研究](http_golden_egg_free_followup.md) |
| 红包雨、幸运大转盘、抽百倍金币 | 入口名称不能证明免费机会，未调用抽奖/消费 |
| 打工锦鲤测试、领外卖券、金币福利站、迎财神 | 未把页面入口当成已完成任务 |
| 集卡赢好礼 | 独立集卡活动，不等同普通歌词卡池 |
| 听歌得金币、听书领金币 | 不因名称免费而伪造收听进度 |
| 宠物消消乐、合成大挑战、公益养花 | 配置为客户端协议跳转；未操作客户端 |

另一个新任务模块取自当前配置而非猜测：

    {"module":"music.activeCenter.ActTaskNewSvr","method":"GetTaskModules","param":{"actID":"Z1NRf2o","taskModuleIDs":["2eHHxM"]}}

独立读回模块名“手Q等级加速”，只有任务 2qlKN6，Type=31，目标 1800 秒，Progress=0、State=0。它不是已完成待领，未接受、上报或领取。

## 记录边界

仅记录公开活动 ID、路径、任务状态及数字摘要。账号资料、Cookie、会话、奖励凭证和带账号参数的完整 URL 不保存。发现更多入口不意味着已增加任何奖励；具体收益必须以单次合法动作和独立账户回读为准。
