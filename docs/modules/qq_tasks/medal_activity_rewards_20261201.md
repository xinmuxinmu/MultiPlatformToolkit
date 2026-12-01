# 乐迷勋章周边领取实测（2026-12-01）

本轮在网页凭据下实测了「乐迷抽抽乐」「家族周荣誉值奖励」「荣誉榜抢红包」三类动作，
三项都已按「读状态 → 写一次 → 回读确认」的节奏接进每日任务。广告依赖类任务
结论未变，仍为不可纯 HTTP 完成（见文末）。

## 1. 页面与入口（都能用网页凭据直接打开）

| 功能 | H5 入口 |
| --- | --- |
| 勋章详情（任务/免费领礼物/排行） | `https://i2.y.qq.com/n3/medal_collection/pages/medal_collection_v3/star_detail.html?medal_id=&singer_id=` |
| 家族（周荣誉值/领奖/PK） | `.../medal_collection_v3/family_index.html?family_id=&medal_id=` |
| 乐迷抽抽乐 | `https://i2.y.qq.com/n3/client/pages/medal_collection_new/lottery.html?medal_id=` |
| 赛季宝箱（需绿钻/超会） | `.../medal_collection_new/treasure_box.html?medal_id=` |
| 欧气盲盒 | `https://y.qq.com/m/client/medal_blind_box/index.html?singer_id=&medal_id=` |
| 限时活动 | `.../medal_collection_v3/limited_time_activity.html?activity_id=&medal_id=` |

注意：`/m/client/medal_task/index.html`、`/n3/client/pages/medal_task/` 都是 404，
任务清单只在 `star_detail.html` 里渲染。活动页缺 `activity_id` 会跳错误页。

**UA 版本会直接决定 H5 是否放行**。项目里原来的 `QQMusic/11.5.1.8` 会让盲盒页弹出
「版本过低，该功能需要 12.7 以上版本」；换 `QQMusic/13.9.0.6` 后正常加载。抓包时用高版本 UA。

## 2. 乐迷抽抽乐（已接入，实测抽完 14 个球）

```
MedalLotteryMachineSrv.GetLotteryTicket  {MedalID}
  → NormalTicket{PlayID, Cnt} / SuperTicket{PlayID, Cnt}
MedalLotteryMachineSrv.GenerateBillNo    {MedalID}          → BillNo = "mlm_<uin>_<digits>"
MedalLotteryMachineSrv.DrawLottery       {MedalID, PlayID, BillNo}
  → LeftTicketNum, PrizeList[{Desc, PicURL}]
```

- 每次抽奖必须在 `DrawLottery` 回包里核对 `LeftTicketNum == 上次 - 1`，对不上立即停。
- 结束后再读一次 `GetLotteryTicket`，总量必须等于「开始 - 本次抽数」才算确认。
- **两个奖池分开处理**：`NormalTicket`（幸运奖池）和 `SuperTicket`（超会奖池）各有自己的
  `PlayID`，抽超会球时把 `PlayID` 换成 `SuperTicket.PlayID` 即可，`DrawLottery` 不另带奖池字段。
  实测用超会 PlayID 但无球时返回 `100210`，说明奖池识别正确。
- 累计抽奖进度攒满会赠送超会奖池球（本次 14 抽后 `SuperTicket.Cnt` 0→1），
  所以单次执行要把两个池都抽空；每池各自核对剩余，不跨池混算。

## 3. 家族周荣誉值奖励（已接入）

```
MedalFamilyTaskSrv.GetFamilyDailyLevelRewards  {FamilyID, MedalID}
  → WeekHonorValue, CurLevel, ClaimChance, IsTodayChanceTaken,
    LevelRewards[{Level, HonorNeed, Desc, Status, RewardID}]
MedalFamilyTaskSrv.ClaimFamilyDailyLevelRewards {FamilyID, MedalID, RewardID, Level}
```

- **必须带 `Level`**：只传 `{FamilyID, MedalID, RewardID}` 会返回 `code=0` 但领错档；
  带 Level 后重复领会返回 `24093 本周你已领取过相同礼盒哦，下周再来吧`。
- `Status`：`0` 荣誉值未达标、`1` 可领取、`2` 已领取、`3` 已达档但本周次数用完。
- `ClaimChance=0` / `IsTodayChanceTaken=true` 表示今天次数已用完；界面会把下一档显示成
  灰色「领奖」。
- 「从后往前领」= 按 Level 从大到小挑可领的最高档，一次执行把可领的都领掉。
- `FamilyID` 形如 `974436_100007501`，取自家族页分享链接的 `family_id=` 参数；
  `GetFamilyHomepageHeader` / `GetFamilyDetail` 只传 MedalID 都返回 `10000`，
  无法由勋章 ID 反查家族，所以做成配置项。

## 4. 荣誉榜抢红包（已接入）

```
MedalHallRedPackSrv.GetRedPackEntryStatus {MedalID} → LeftGrabCnt, PackNum, Status
MedalHallRedPackSrv.GetRedPackList {MedalID, PageSize, Direction, IsFirst, LastPos}
  Direction=1/2 都能返回列表；Direction=0 返回 10000
  → RedPackList[{ID, Nick, Status, Pos}] + SingerPackList
MedalHallRedPackSrv.GrabRedPack {MedalID, RedPackID, RetryCnt}
  → Result(1 无 / 2 抢到 / 3 过期), FanValue, LeftGrabCnt, Gifts
```

- `RedPackStatus`：`1` 已发完、`2` 可抢、`3` 已抢、`4` 过期；只抢 `Status=2`。
- 抢到后 `LeftGrabCnt` 递减，减到 0 停；`Result=1` 也停，不连环重试。
- 实测当日 `LeftGrabCnt=0`（次数由服务端按活跃度发放），列表里仍有大量 `Status=2`
  的红包，所以「有红包但抢不了」是次数限制，不是接口失效。

## 5. 仍未攻下的部分

| 任务 | 结论 |
| --- | --- |
| 看视频得乐迷值（watch_ads / watch_ads_new / watch_ads_spbox / watch_ads_blind_box） | `CgiReportCondition` 返回 `20555`，需广告平台回执 |
| 免费领礼物 `watch_ad_pick_one_reward`（0/4，每日 0/13/21 点补库存） | 4 个子任务全是激励视频/下载浏览，同上 |
| 限时惊喜任务 `extra_download_active_user/new_user` | 需下载并激活对应 App，无网页凭证 |
| 欧气盲盒阶梯（`GetLadderTaskInfo From=3`） | 条件类型就是 `watch_ads_blind_box_singer`，同上 |
| 完整收听歌曲 `listen_song` | `10014`；网页 `fcg_h5_listen` 不计勋章，App 端流水是 `imusic_tj` |
| 盖楼任务记账 | 结算成功但任务仍 0/1，`CgiReportCondition` 返回 `10014` |

广告链在 [http_ad_native_20261130.md](http_ad_native_20261130.md)、
[http_ad_position_mapping_20261130.md](http_ad_position_mapping_20261130.md) 里已经静态追到
`verify_str` 由 MAD 适配器在播放过程中签发，HTTP 匿名加载只拿到空广告列表；本轮
`h5unisdk-1.5.js` 也确认 H5 侧只有 `reqRewardAd / showRewardAd / cacheRewardAd / releaseAd`
四个 bridge 方法，没有任何可自行构造的「看完了」上报接口。所以这条线要真机 + 真实广告，
纯 HTTP 无解，不再重复尝试。

## 6. 配置项变化

`music.json` 新增：

- `lottery_enable`（默认 true）：用已有抽奖球抽奖，不购买
- `family_enable`（默认 true）：家族周奖励
- `family_id`（默认空）：家族页链接里的 `family_id`
- `redpack_enable`（默认 true）：荣誉榜抢红包
