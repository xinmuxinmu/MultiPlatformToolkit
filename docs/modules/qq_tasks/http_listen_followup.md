# 听歌统计 HTTP 后续核对

日期：2026-11-29，Asia/Shanghai。前半记录公开 HTTP 源码核对阶段；文末另列随后执行的一次真实音频实验及任务回读。全过程没有调用浏览器、桌面、本机 QQ 或播放设备。下文不包含账号凭据或媒体鉴权 URL。

## 主要发现

当前 `/n/ryqq/player` 和 `/n/ryqq_v2/player` 仍使用独立的 `cgi_music_webreport.fcg` 统计序列化器，但其 `Fversion` 固定为 **1**，不再调用旧 `getPlayerType()`。同一个序列化器同时服务 HTMLAudio 与 QMA 后端，不读取 UA、设备签名、原生 SDK 凭证或播放 session。

这提供了可准确复现的新请求形状。源码没有明确命名 Fversion=1 的服务端语义，也没有声明任意自定义解码器受支持，不能由此声称已验证自定义播放器或勋章信用。

旧播放器 s=0 是尚未初始化后端时的变量初值；H5 初始化赋值 3、Flash 赋值 4。没有发现 Unknown/custom 枚举或省略 Fversion 分支，不能将 0 猜作自定义标记。

## 当前官方资源与 SHA256

从入口的实际 script 引用继续解析 runtime chunk map；以下已由公开 HTTP 读取并核对字节。入口附带的 max_age 缓存参数在表中省略。

| 官方资源 | 字节数 | SHA256 |
| --- | ---: | --- |
| `https://y.qq.com/ryqq/js/runtime~Page.450498ce16dea405e231.js` | 5383 | `952072a7de6f64d80f18c18b579a2d4a8b31b3a3c630da898b17784126532b7d` |
| `https://y.qq.com/ryqq/js/player.chunk.aa4fbcb97a6730c250d4.js` | 65013 | `77a41c25ff52c089004ae11aa53a27882fc4c1212312c6e6f69c756d19ac0b98` |
| `https://y.qq.com/ryqq/js/runtime~Page.5f12cdd15cb5432acf53.js` | 5480 | `78297b87503601d147a69db019bffa23f1dfcc590cf14dad88a14c183a321a8a` |
| `https://y.qq.com/ryqq/js/player.chunk.5f77f581e6c2238815ce.js` | 83975 | `6c56e95f0bea303f3c6244bcf5c324d760e4c875d70fab26e989bc7b28ecbb58` |
| `https://y.qq.com/lib/commercial/h5/qma/qma.js` | 313731 | `0861bbff2ff23839f3ea944b2bb50e644ece960b565d652b5238ff28af9f175a` |
| `https://y.qq.com/component/m/qmfe-imusictj-report/iife/index.js` | 36627 | `34ff5a4d6ddd458b6ae5bd21a8af90a9fff4c5f7e6b7b4259c572276ca9e46e6` |

## 新版听歌统计 schema

当前 v2 player chunk UTF-8 解码后约字符偏移 35539–36900 是报告构造器，约 54914 以 limitNum=1 实例化。端点：`GET https://stat6.y.qq.com/pc/fcgi-bin/cgi_music_webreport.fcg`，官方通过 Image 请求发送。

| 参数 | 官方新源码的实际来源 |
| --- | --- |
| Count | 本批记录数；当前网页每批 1 |
| Fqq | 真实当前登录账号，getUin |
| Fguid | 现有 pgv_pvid；缺失时官方生成数字 GUID 并写同名 cookie |
| Ffromtag1 | 10050 |
| Ffromtag2 | 当前记录真实 song.id |
| Fsong_id | 同一 song.id，小于 1 时序列化为 0 |
| Fplay_time | 调用方 Math.floor(真实当前播放位置秒) |
| Fstart_time | 构建记录时 Math.floor(Date.now()/1000) |
| Ftype | song.mid 非空且 song.type 严格等于数字 0 时为 3，否则 1 |
| Fversion | 此序列化器固定常量 1 |
| Fid1 | 正常记录 err 固定为 0 |

**Fstart_time 易被误读：新版在换曲、报告上一曲时取当前 Unix 秒，没有像旧源码那样保留曲首时间。** 不应凭字段名称自行前移。

多记录有 values.join(values.join(',')) 形式，单记录不受影响；不要暗中改变多记录协议。当前设计应只评估 Count=1。报告中没有 UA、平台、设备、签名、SDK session、勋章 ID、任务 ID、媒体鉴权 URL 或播放完成证明。

## 发送时机及位置语义

- 约 63297 的 handleChangePlay 在切歌/强制重播前，将上一曲与 Math.floor(state.currentTime) 加入报告，再开始新曲。当前 limitNum=1 导致立即发送。
- 正常 ended 约 74103 进入 handleNextPlay，再到相同入口；不是每隔几秒循环声称完成。
- state.currentTime 来自后端 timeupdate：HTMLAudio 读 audio.currentTime，QMA 读事件 currentTime，缺省读 QMA.currentTime。
- 未发现 pause 单独增加本类记录；HTTP 200/像素图只证明传输，不证明有效听歌或勋章记账。
- 约 72446 的 initPlayer 为 IE 建 HTMLAudio，其他环境加载 QMA。两者复用固定 Fversion=1；该值没有 navigator/UA/设备/getPlayerType 分支。代码无法证明它究竟是协议版本、站点版本还是业务分类；只能准确称为当前官方序列化器常量。

## QMA 2.0.8 的另一遥测链路

公开 qma.js 自报版本 2.0.8，通过 HTTP Range 取流、worker 解码，再使用 AudioContext/AudioWorklet 或 HTMLAudio 调度；不是已公开的纯 HTTP 听歌记账服务。

另一个端点是 `POST https://stat6.y.qq.com/sdk/fcgi-bin/sdk.fcg`，外层 common/items，`_key=qqmusic_audio_web_sdk`、旧式 cmd=22。新版汇总携带真实 fetch/decode/render、sample/clock/capability、playbackReportId、pageSessionId、channel 和 SDK/schema/policy 版本等诊断。common 可含真实 OS/应用/网络信息；QQ 音乐客户端环境还调用 getDeviceInfo/getGuid。部分诊断含媒体 URL。

它与以上 listen GET 分离，未发现直接映射勋章完成的代码。不能用 ffmpeg 行为冒充 QMA 的 AudioWorklet 渲染、SDK 版本/session 或原生设备指标，不应为听歌实验发送这类遥测。旧 H5 fcg_h5_listen 仍是播放发起/来源遥测，未找到新增全曲进度/结束接口。

## 由源码推导的有界实验方案

1. HTTP 读取任务初始进度、真实歌曲元数据与已授权音频流。
2. 计算解码到 PCM，按真实样本数/采样率取得位置，按单调时间控制消费。不 seek，不用下载字节数或 sleep 单独代替播放位置。无播放设备时只称静默媒体帧消费，不声称人已听到。
3. 完整流无错误自然结束后，才具备事实基础评估一条新版真实位置报告。Fversion=1 的依据仅是新官方序列化器常量，不代表已证明服务端支持任意自定义播放器；不改为旧 H5=3 或 native 签名。
4. 若主任务决定执行，最多单曲单条且不自动重发；仅保存安全时间/样本/状态摘要，不输出认证 URL。
5. 独立回读任务进度。只有服务器任务进度真实增加才证明信用；无推进就停止，不刷报告或更改身份/fromtag制造结果。

以上为实验前的协议结论；后续执行结果单列于文末，不能由请求形状推出任务信用。

## 实际乐迷勋章 star_detail 页的听歌调用链

补充核对实际歌手勋章页面的公开脚本，而非仅依赖旧的通用 detail 页：

| 官方资源 | 字节数 | SHA256 |
| --- | ---: | --- |
| `https://y.qq.com/n3/medal_collection/pages/medal_collection_v3/star_detail.723eafafb400ec2d225d.bundle.js?max_age=6048000` | 1120921 | `0e98d05e6c1115616328a8e27b69ae941031052dd6dada9998c295bc4d5655ec` |

以下偏移均为该脚本 UTF-8 解码后的近似字符位置，标识符中的任务类型用可读名称表示。约 1083998 的 LISTEN_SONG 分发仅触发事件并传入 `songList: zn.current`，第三个参数是空回调。这里没有 `Ta(task)` 条件检查，也没有 `Oa(type, MedalID)` 条件报告。

约 574971 的 `listenSongTask` 控制器读取传入的 songList，先将 `personalProfile` 的参数设为 `{singerMid: this.singerMid, tabId: "song"}`；500 ms 后向 `playSonglist` 传入：

```javascript
{
  song: songList.map(row => ({ songid: row.id })),
  action: "backplay",
  hideLoading: 1
}
```

这是官方页面对客户端的分发说明，不是本项目的调用方案，本轮未执行这些原生调用。该分支没有传递 source/fromtag、MedalID、任务 ID、进度报告或完成回调。由此未发现此前遗漏的、点听歌任务后即可独立调用的 HTTP 条件完成步骤；真正记账仍须由播放统计及服务器任务状态验证。

分享分支行为不同：其成功回调会检查 `Ta(task)` 并调用 `Oa(type, MedalID)`，并非一律依据 NeedReportCondition 字段决定是否调用。不能把分享成功回调的报告逻辑推广到空回调的 LISTEN_SONG 分支。

### 歌单来源更正与只读验证

实际页面约 1028xxx 的批量请求同时读取歌曲、勋章任务和阶梯状态，随后使用 `response.songlistRet.List || []` 更新 `zn.current`。约 225338 的服务定义确认歌曲来源为：

```text
module: music.UnifiedHomepage.UnifiedHomepageSrv
method: GetSongList
params: { SingerMid, TabID: "song_sing", Order: 1, PageSize: 20 }
```

因此应以 UnifiedHomepage 的 GetSongList 作为实际点击听歌任务所用的歌单来源，不能再把较旧的 GetSingerSongList 结果等同于该列表。批量调用中的其余两项是勋章任务与阶梯状态读取；没有在此处发现独立听歌完成请求。

2026-11-29 使用项目现有登录态、仅通过 HTTP 调用上述 GetSongList，SingerMid 为当前研究歌手 `002QQzkl3o3nx1`：返回 `code=0`，`List` 为 20 首。此前筛选的免费候选歌曲 ID `108151067`、`108409838`、`201668266` 均在实际页面歌单中。只保留接口状态、列表条数和候选命中结果，没有记录或输出 Cookie、账号标识或媒体鉴权 URL。该读取不证明听歌任务有任何进度增加，本补充没有发送听歌、统计或任务完成报告。

## 单曲真实 HTTP 音频实验与回读

2026-11-29 14:07（Asia/Shanghai）完成一次有界实验。使用现有登录态，没有重新登录；`http_audio.py` 保持为实验模块，未接入自动任务执行路径。账号网络交互全部为 HTTPS，ffmpeg 仅从管道读取媒体字节进行计算，不接收账号凭据或媒体 URL，也不调用系统音频设备或 QQ 本机接口。

| 阶段 | 实际结果 |
| --- | --- |
| 初始任务 | 34 项中完成 9 项；听歌 `0/6` |
| 实际任务歌单 | `UnifiedHomepage.GetSongList` 返回 20 首，其中 13 首满足明确免费、歌手匹配及元数据校验 |
| 选择 | 歌曲 ID `214065601`（谁），元数据 109 秒 |
| 完整媒体获取 | 官方 CDN HTTPS 200；1,296,730 字节，与 Content-Length 一致；CDN 不接收账号 Cookie |
| 严格解码 | ffmpeg `-xerror`、仅 pipe 协议；自然结束；48,000 Hz 单声道，5,280,149 个实际采样 |
| 实际消费 | 110.003104 秒音频，单调时钟耗时 110.484 秒；每块按自身时长消费，阻塞后不加速追赶 |
| 单条统计 | 按上文现行序列化器发送 1 次，真实位置取整为 110 秒；HTTP 200，`task_verified=False` |
| 独立回读 | 发送后立即、约 15 秒、约 60 秒均为听歌 `0/6`，总完成 `9/34` |

结论限于：完整免费音频获取、真实时间静默媒体处理和一条统计传输已跑通，**本次观察窗口内没有证实勋章听歌信用**。HTTP 200 不代表奖励有效，也不能从短期无变化断言以后绝不会异步入账。没有重发统计、追加 SDK 诊断、修改来源/设备身份，或发送勋章条件完成报告。

完整性防护包括必需且匹配的 Content-Length、16 MB 限制、全部跳转拒绝、ffmpeg 解码错误转失败、采样与元数据时长范围校验、完整 EOF 以及一次性统计尝试标记。下载总限时 45 秒在每次读取前检查；一次阻塞读取的取消/限时响应仍可能延迟至 10 秒 socket 超时，不承诺瞬时取消。解码阶段另有独立取消/截止监视。

已验证的边界：`-xerror` 能拒绝可检测截断，但若源实体本身在合法容器碎片边界结束，ffmpeg 可能正常退出；Content-Length 只能验证收到的 HTTP 实体，不能单独证明源内容绝对全长。实际消费位置始终来自已解码采样，不把元数据时长直接当作播放位置。

离线验证共 196 项：184 项通过、12 项旧浏览器测试跳过。新增音频模块 19 项测试覆盖实际任务歌单、明确免费筛选、CDN 凭证隔离、内容长度、解码重采样、截断拒绝、真实节奏与取消、统计字段及不确定请求不重试。
