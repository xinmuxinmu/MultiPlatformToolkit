# 高德任务接口研究

核验日期：2026-12-03（北京时间）；第四轮补充：2026-12-22（北京时间）。本文记录接口研究结果，不代表当前六项任务已经实现。后续使用目标是程序内置登录与官方协议，运行时不依赖抓包 ZIP。根据用户选择，本轮坚持纯接口方案，不连接安卓设备或启动模拟器。

**范围调整（2026-12-03）：用户已取消车牌绑定，停止该项后续研究与接入；此前证据仅保留为历史记录。当前继续六项：真实评价领券、关注探店达人、新地点打卡、互助问答、评论过审、地点图片上传。**

## 研究结论

当前已接通的网页登录、写评活动读取和可领取奖励检查，与截图中的完整达人任务中心仍是两套能力，但 **2026-12-22 已证实内置活动 `act_5d63084c` 对应达人任务第一项「写真实评价 领10元打车券」**：官方 `actMaterial.ugc_comment_task.act_name` 精确匹配，真实账号个人进度为 0/8。程序现已把该项官方进度只读同步到达人任务列表（来源「官方写评活动」），但自动写评价和其余五项仍无执行适配。截图中的六项参考文案来自 `src/modules/amap/core.py::REFERENCE_TASKS`；其余五项尚未取得对应官方任务源、规则、目标与个人状态，不能用本地参考文案生成官方任务记录。

已确认待评价地点读取及服务器下发编辑器入口的前端协议、旧金币任务列表的原生 GET 协议、原生评价编辑器初始化，以及足迹组件读取每地点打卡入口的调用链。本次纯接口续查进一步确认了图片 checksum 的文件来源、两组坐标的区别、ZIP 条目和客户端成功分支；新增 classes2 证据找到 `Lw.h`，经 FalconHostHelper、NetworkContext、实际 AosURLProvider 和标准 host 解析器，已闭合标准实现下的完整图片上传 URL。当前认证、运行时服务注册与真实上传回执仍未验证。AJX 读取链已追到 native 方法及 `.js.wlm` 回落，尚未取得目标页面源码。已登录只读探测尚未取得这六项达人任务的有效列表。没有新增自动发布、关注、打卡、回答、图片上传或完成上报行为；车牌相关操作已排除。

## 当前六项任务的接口进度

| 任务 | 已取得证据 | 尚未取得的关键证据 | 进入程序执行前的条件 |
| --- | --- | --- | --- |
| 写真实评价，领打车券 | 已证实对应内置写评活动 `act_5d63084c`（`actMaterial.ugc_comment_task.act_name` 精确匹配），个人进度 0/8 已只读同步，`status=3` 转为「进行中」；官方 H5 有待评 POI 查询、动态 `poiCommentEditSchema` 和返回刷新；APK 与旧 H5 存在实际编辑器初始化调用 | `actMaterial` 无 `fast_id`/`waitcommentList`，活动 H5 依赖 App 桥接，普通浏览器加载失败且无 `/ws/` 请求；本账号有效候选/schema、当前编辑器 HTTP 初始化、发布和内容 ID 回执、任务归因规则 | 真实地点、本人体验及最终内容；发布后读回内容与同一任务的状态 |
| 关注探店达人 | 通用活动支持打开服务端目标 URL；已核查的 follow/relation 命中属于直播、公交或分享关系 | 指定达人列表、关注请求、关注关系读取和任务计数规则 | 从真实任务取得目标，完成关注后核对官方关系和任务状态 |
| 完成新地点打卡 | 已证实两条原生入口；足迹组件以 POST 读取卡片并解析每地点的 `checkinSchema` | 打卡提交/记录读取协议；实际入口实例；“新地点”的定义与任务归因 | 真实到访、真实位置和官方要求的材料；不能用导航或地图标点代替 |
| 参加互助问答 | 官方内容说明确认存在问答业务；已核查的 AI 回答、QA 调试等命中没有对应任务调用链 | 题目列表、问题 ID、回答初始化/发布、可答条件及任务归因 | 真实问题与本人了解的答案；读回回答状态和任务状态 |
| 完成地点评论并过审 | 独立活动的任务抽屉直接消费 `general/info` 的 `roundList[].stepList[]`；桌面有 POI 公开评价读取，均不是本人审核查询 | 此项达人任务的专属入口、单条内容审核查询、审核枚举及计入条件 | 内容 ID、官方审核结果以及同一任务的计入证据；提交成功不等于过审 |
| 地点图片上传 | APK 已确认默认 POST、multipart 文件注册、字段映射、逐文件 MD5/坐标来源和 ZIP 条目；客户端按 `result` 布尔值分支；业务 helper 到标准解析器已闭合，完整静态 URL 为 `https://comment.amap.com/ws/ugc/comment/img_upload_new` | 当前公共认证、实际运行时服务注册、网络后端/参数策略、坐标系、真实服务端回执、审核和任务归因 | 本人有权公开的真实地点照片与对应 POI；取得官方内容回执和任务回读 |

表中的执行条件是本工具的接入验收要求；尚未取得的字数、图片数、审核时长、奖励或目标次数均保持未知。找到入口或字符串不等于调用成功。

## 已确认的协议与实测

### 1. 待评价地点列表

逻辑请求：`POST https://m5.amap.com/ws/aos/commentscene/waitcomment/promotion/v1/list`。官方源码位置为 `718-f4a05ff4345e59f20386.js` 的 `waitCommentList(t)`，UTF-8 解码后 0 起算字符偏移 `12259`。

逻辑参数为 `uid`、原生容器 `tid`、`pageNum`（默认 1）、`pageSize`（默认 30）、固定 `source=comment_on_milk_tea`、`fastId`，以及有来源时才传的 `aTagIdList`、`user_loc`、`adcode`、`waitCommentV2Source`。`uid` 和 `tid` 的 `sign:1` 是官方适配器的字段标记，不是可复用的签名值。不能拿 UID 或网页 sessionid 冒充原生 TID。

活动页面从 `act.atag` 和 `act.fast_id` 取得配置。地点卡片使用服务器返回的 `poiId`、`poiCommentEditSchema`、`poiDetailSchema` 等字段；非支付宝分支会在编辑器入口设置 `act_id` 与 `roundid`。这里的 `roundid` 来自页面 **scene 配置**，不能直接等同为任务当前轮次 ID，也不能自行硬拼编辑器 schema。

官方旧版通用 `aosJsonp` 使用固定 `https://wb.amap.com/channel.php`，外层 HTTP GET 携带 `aoscommon`、`callback`、`urlname`、完整逻辑参数数组和 `method=post`。新版 loader 的另一处 JSONP 实现位于支付宝容器适配器，不能据此声称普通网页适配器支持所有原生接口。原生请求还涉及 AOS bridge 与 `withWUA:1`；已验证网页会话不能自动证明具备这些能力。

只读实验：

| 实验 | 已验证结果 | 结论 |
| --- | --- | --- |
| 匿名查询一次 | HTTP 200；严格 JSON 解析得到业务 `code:3`；无有效 data | 业务失败，不是成功的空列表 |
| 13:42:12 已登录查询 | 官网与独立 UGC 身份已核验；HTTP 200；JSONDecodeError | 未取得有效待评列表 |
| 13:53:33 格式诊断 | HTTP 200；`text/html`；178 字节；callback 匹配；**外层 JSON** 解析失败 | 尚未进入内层 content；不能把格式异常转换为成功，也不能据此断定一定缺 TID |
| 14:52:48 语法与业务诊断 | 官网与独立 UGC 身份已核验；HTTP 200；`text/html`；178 字节；callback 匹配；这次严格 JSON 解析成功，业务 `code:3`、无 data；当前活动未下发 `fast_id` | 仍是读取失败；未证明响应原因是 TID、活动配置或其他容器条件；没有新增解析宽容规则 |

上述实验均未传位置或编造原生 TID，未保存原始个人响应。没有使用 `eval` 或正则改写响应为可执行对象。生产解析器保持保守失败，不因研究结果放宽成功条件。

两次响应同为 178 字节不能证明内容相同；此前未保存原文，不能把后一次成功解析当作已解释前一次格式异常。最新结果进一步说明 HTTP 200、网页登录和 UGC 登录通过，都不能代替此接口本身的业务成功。该次诊断脚本固定官方目标，结果仅保存为 `waitcomment_syntax_probe_20261203.json`，没有保存原文、身份或位置。

### 2. 旧会员／金币任务列表

仍可公开访问的官方旧金币页面 `https://wap.amap.com/goldcoin/task.html` 使用：

```text
GET https://sns.amap.com/ws/va/users/user-task-list
logical params: [{ts: Date.now(), sign: 1}]
```

证据为 `https://wap.amap.com/goldcoin/js/task-977f2194fa.js?2016118`，3429 字节，SHA-256：`1b8b40f1d8066eeaccfa8dbf62f05a8d00808b025f08a80554b9ca456c9fc901`。该页面通过原生 `aosrequest` 发 GET；JS 不显式添加 UID、设备 ID 或身份头，原生补充行为未验证。

旧会员 bundle 也有同一路径，但旧字符串使用 HTTP，参数额外带 `is_detail:0`。本轮没有向 HTTP 地址发送任何凭据。金币页面明确提供 HTTPS，因此只对它进行一次受限验证。

**14:11:58 只读实测：**官网身份校验通过；仅将原作用域适用的 Cookie 发往固定 HTTPS wb 代理；原样使用金币页面的 GET 逻辑参数，没有添加 UID、设备、位置或签名。响应 HTTP 200、71 字节、callback 匹配且外层可严格解析，但没有取得可验证的业务成功码或可用任务 data。`list_query_succeeded=false`，没有证明它属于新版七任务，也没有证明该原生列表可通过网页会话访问。没有为获取更多字段重放该请求。

同一旧页面还列出 `/ws/va/task/ui/task-list`、`index-task-list` 和 `task-detail`，依赖原生 `div`、真实 `adcode`，详情还需已核验 `task_id`；本轮未猜参数或调用这些路由。

### 3. 官方客户端静态请求线索

来源为 2026-12-03 官方下载配置给出的正式包 **17.03.0**，并非所有发布渠道“最新版”的断言。只分段读取指定公开资源，没有安装 App 或访问设备私有数据。`classes6.dex` SHA-256：`b7fd595d07976a280ed0461819138c2434312298debd2112ac883e311bccd212`。

| 请求类 | 路径 | DEX string_data 字节偏移 | code_item 字节偏移 |
| --- | --- | --- | --- |
| `com.autonavi.minimap.comment.param.CommentCreateRequest` | `ws/ugc/comment/create` | 7740456 | 3919780 |
| `com.autonavi.map.search.photo.net.comment.param.ImgUploadRequest` | `ws/ugc/comment/img_upload_new` | 7740502 | 2718928 |
| `com.autonavi.minimap.comment.param.WalkCreateRequest` | `ws/ugc/comment/walk/create/` | 7740533 | 3919948 |

上述路径均引用 `aos_ugc_comment_url` 配置键。继续分析请求 holder 后，已取得下列**静态参数映射**；仍未向这些写接口发送探测。

| 请求 | 构造代码证实的内容 | 仍不能推断的内容 |
| --- | --- | --- |
| `ImgUploadRequest` | 继承 `AosMultipartRequest`；`D → poi_id`、`E:File → picture`、`F → checksum`、`G → poi_x`、`H → poi_y`；已补实 checksum 为待 ZIP 文件的逐项 MD5/图片坐标数组、顶层坐标来自页面入参，以及标准实现下的完整 URL | 坐标系及页面入参最初业务来源、完整当前认证/请求上下文、实际运行注册与参数策略、上传后的业务回执和任务归因 |
| `WalkCreateRequest` | 继承 `AosPostRequest`；`H → tid`、`I → channel`、`J → data` | data 内部结构、channel 合法值、账号/设备依赖；不能按 walk 名称解释为新地点打卡 |
| `CommentCreateRequest` | 继承 `AosMultipartRequest`；holder 中出现 `tid/poi_id/star/content/picture/push_token` 参数键；`D:ArrayList → JSONArray.toString → checksum` | 这些正文相关键在已见 holder 中被填常量 null，不能据键名声称已得到可用的发评论契约 |

三个回调泛型均指向 `AosResponseCallback<AosByteResponse>`。网络父类定义在其他 DEX；本轮继续跨 classes4/5 核对了 POST 枚举映射及一个 multipart 后端分支，详见第 8 节。请求层的原始参数、调用方和响应解析偏移见本地 `daren_discovery_20261203.md` 第 7 节；完整公共认证仍未补齐。

图片上传的真实调用方 `PublishPhotoPresenter` 构造本地 `Photo.zip` 与带 `md5/x/y` 键的逐项 JSON 数组，再填入请求字段。本次核对确认，MD5 散列的是加入 ZIP 的同一个准备后 File；图片准备包括缩放、旋转和 JPEG 缓存，不能把整个 ZIP 或未经准备链确认的原图 MD5 替代。ZIP 普通文件 entry 使用根层文件名，没有本地绝对路径或额外 checksum 文件。这是客户端内部上传组包，与用户此前提供的抓包 ZIP 无关；没有用个人文件生成请求。

图片项的 `x/y` 来自 `ImageInfo.d/e`，**只有二者都为空时**才尝试最新位置；原值支路可写字符串，回落支路可写 double。已见上游为相册数据库经投影处理的坐标及相机结果的最新位置，尚未证明直接 EXIF 读取或坐标系。顶层 `poi_x/poi_y` 则来自页面 `POI_X/POI_Y`，不能与图片坐标混用。准备链的常量 960、153600 是客户端处理线索，未证明为服务端硬限。

图片响应解析器 `PhotoService$InnerCommentServiceCallback.onSuccess` 的 `code_item=2717968`，读取 `result`（bool，指令偏移 2718064）、`code`（int，2718082）、`img_count`（int，2718136）、`img`（数组，2718154）及逐项 `img_url`（2718234）。真实消费者 `Lqg0;.LoadData(Object)` 在 `5374974/5374978` 读取并判断 result；成功支路最终返回 `PHOTO_UPLOAD_SUC=true` 和 `PHOTO_UPLOAD_COUNT=img_count`，并非这条消费者使用 `code==1` 判成功。code 153 有特殊 UI 分支，含义尚未解释。这些是**客户端期望结构和分支**，没有服务端成功样本；上传回执与内容审核、达人任务计入仍是不同状态。详细字段、指令与有限范围见 `upload_fields_20261203.md`。

旧 `comment-success` 脚本中的“审核通过后”只是文案；`review_list/listbycommentid` 只有地址字典，实际 `user_foot` 请求展示推荐/足迹地点，未发现审核或任务状态读取。因此没有把旧成功页当作审核查询协议。

另有 `UserCenterNew`、`UserCenter`、足迹与独立打卡原生 schema，但个人中心受云配置路由影响。内置旧默认 H5 配置不能证明当前任务中心的最终实现。

### 4. 车辆同步候选（历史记录，已停止）

`com.autonavi.minimap.ivs.param.VehicleSyncRequest` 继承 `AosPostRequest`，引用配置键 `aos_sns_url` 与路径 `ws/shield/ivs/vehicle/sync`。`IvsRequestHolder.sendVehicleSync` 的实际构造代码确认请求字段 `H → tparam`；`SyncVehiclesImpl` 从 `getLocalAllVehicles` 读取车辆，构建 `VehiclesGroup/VehiclesToJson`，经 `JSON.toJSONString` 写入 H 后发送。

可复核坐标：该类 `class_def_offset=1565276`；静态初始化 `code_offset=4072804`；holder `code_offset=4072644`，读取 `tparam`/H 并添加参数的指令在 `4072728/4072734/4072738`；调用链方法 `code_offset=3685864`。这些偏移均是解压后同一 `classes6.dex` 的字节偏移。

`VehiclesToJson` 包含 `plateNum`、`syncTime`、提醒开关及其他车辆模型字段；模型字段不等于添加车牌的全部必填项，不能据此预收发动机号等资料。`natives.carOwner` 的 add/get/update 等桥接声明尚缺实现。小程序 `userCarOauth.bind` 属车辆授权线索，也不能直接解释为个人账号绑定任务。

这是比路线 `plate` 更相关的候选，但只证明本地车辆同步，尚未证明新增绑定流程或任务计入。没有展开未经当前云配置验证的 host，也没有向该接口提交数据。

### 5. 桌面官网与公开开放平台

本轮检查桌面官网入口引用的 43 个公开脚本，总计 3,256,408 字节，构建路径 `amap-pc-ssr/production/15493aa7`。发现 `/api/getPoiComment` 等展示读取，未在这些入口资产中证实七项业务写协议；范围有限，不能推论整个平台没有相关接口。

官方开放平台的 POI 搜索、详情、路线与 URI 跳转可用作准备能力。必须排除以下混淆：

- 路线 `plate` 只影响当次路线的限行避让，不等于账号绑定车牌。
- URI `marker` 表示地图标点，不是个人到访打卡。
- `create_image` 是分享海报，`saveImageToAlbum` 是保存到本地相册，都不是向地点发布图片。
- 活动钱包里的 `question_submit` 不能按变量名当成互助问答。
- APK 的 `followAndReward` 属直播能力注册，`/ws/urs/share/add-relation?` 属分享关系线索，均未证实为探店达人关注接口；SocialCheckIn 地图 DTO 也不是打卡提交协议。
- 通用 `taskReport` 依赖真实原生和活动上下文，不是七项任务的通用完成开关；本轮未调用。

### 6. 评价编辑器、任务来源与审核边界

当前独立活动的任务抽屉不是另一份达人列表。`p_index-index-7391150192e4ec14394f.js` 在字符偏移 `46077` 读取 `actData.common.roundList`，`63311` 将它传给任务组件；首页请求仍是 `GET https://sns.amap.com/ws/activity/promotion/general/info`（定义在 `718-...js` 字符 `11454`），`act_id`、`models`、`scene` 来自页面参数。组件读取 `stepId/task_id/status/finishedNum/totalNeedNum/jumpUrl`。这里没有内容 ID 到某条任务的归因明细，也未证实它就是截图中的完整达人中心。

同一组件在字符 `36846/37004` 将状态 `1/2` 显示为“已完成”。这只是该组件的任务 UI 状态，未给出单条评论的审核枚举、时间或原因，不能据此解释为某条内容已过审。返回活动页刷新服务端进度是已知机制；本地计数和埋点不构成完成证据。

原生编辑器初始化已从字符串推进到实际调用：`classes6.dex` 的 `LifeIntentDispatcherImpl.dispatch(Intent)`，`code_item=5277156`，在 URI host 为 `poi`、首路径段为 `comment` 的分支读取 `business/poiname/poiid/from`，构建含 `needPushAnimation:false`、`score:0`、`poiInfo` 的 `jsData`，于指令 `5278156–5278210` 设置并打开 `amap_bundle_comment/src/pages/Edit.page.js`。这是客户端页面初始化，尚不是 HTTP init，也未证实该分支接收当前活动动态下发的 schema。

旧 H5 的 `openNativeCommentEditor` 也有真实 `commentsWrite`/AJX 初始化和消费 `comment.id/score/type` 的回调，但旧页面没有审核查询。不能以旧桥接对象或成功页替代当前发布协议及审核结果。

桌面官网 `31-6806-5d82f611d87797f3.js`（SHA-256 `ecd2867339343de90b49bd351662a46b82fdf2c5b4379665f42b523a9e85dcfd`）有真实 `GET /api/getPoiComment` 调用，唯一可见参数是 `id`，消费 `data.rec_count/review_list` 展示 POI 公开评价。本轮未调用此接口；它没有本人作者筛选、待审/拒绝状态或任务 ID。公开列表出现内容不能证明任务认可，未出现也不能推断审核拒绝。

详细调用位置、字段和证据范围见 `review_protocol_20261203.md`。仍需补齐“有效候选/schema → 当前 HTTP 初始化与发布 → 内容 ID → 本人审核 → 同一任务归因”的链路。

### 7. 打卡入口与足迹组件读取

`classes5.dex` 已找到两条真实页面跳转，而非仅命中 URI 字符串：

| 调用方 | 实际入口 | 载入 URI / startScheme 指令字节偏移 |
| --- | --- | --- |
| `DynamicGpsTextureService.onVMapLayerClick` | `amapuri://footprint/MarkPointEntry` | `5895152 / 5895182` |
| `MoreWidgetPresenter$1.onItemClick` | `amapuri://geoecho/checkIn?from=moremenu` | `5489950 / 5489974` |

足迹组件的网络层也已取得调用证据：`classes4.dex` 的 `DWBasePresenter.a`（`code_offset=5892004`）创建 `AosPostRequest`，由 `URLBuilderHelper` 组合配置键 `aos_url` 与路径 `ws/share/table/card`，最后在指令 `5892682` 调用 `IDwNetworkService.post`。参数可见 `userLat/userLon/userAdiu/widgetName`，但还合并业务 Map，不能据此声称参数已完整，也没有填入真实值或发送请求。

`FootprintCheckinWidgetPresenter.c` 在指令 `6532920` 返回 `FootprintCheckinWidgetProvider`，确认该子类的业务身份。响应解析读取 `data` 下的 `cardStyle/cardInfo`，并在卡片解析器继续读取 `poiList`；逐地点读取 `schema`（`6532298`）与 `checkinSchema`（`6532316`）。这是服务器下发的卡片/打卡入口字段，尚未取得真实响应中的入口实例；卡片数据读取不是打卡提交或历史记录。通用网络回调 `onSuccess` 只校验/解析组件响应，也不是打卡完成回执。

已知 `amap_bundle_footprint/src/pages/MarkPoint.page.js` 等页面资源引用，但本地只有 `bundles.oajx` 的头部和部分 baseline 材料，没有可读完整页面脚本。当前缺口仍是实际打卡提交、记录读取、有效/新地点判定与任务归因，不能从页面名补造协议。

关注达人与互助问答在已查 classes4/5/6/7 及相关公开脚本中尚无可接入的业务契约。直播 follow、公交关注、分享关系、AI 回答和 QA 调试均已排除；这一有限结论不外推为整个 APK 不存在相关接口。范围、哈希、精确偏移和 AJX 缺口见 `social_tasks_20261203.md`。

### 8. 图片上传的公共网络层

`classes4.dex` 中 `AosMultipartRequest.<init>` 在指令 `5784842` 写常量 `1`，于 `5784844` 调用 `setMethod`；`AosPostRequest.<init>` 对应指令为 `5785506/5785508`。这次没有只按类名解释方法：`AosRequest.getMethodValue`（`code_offset=3896220`）、`classes5.dex` 的 `HttpRequest.getMethodValue`（`5590636`）均将 `1` 映射为 `POST`；Hurl 分支还经 `Util.f(I)`（`4294200`）映射，最终在指令 `5579792` 调用 `HttpURLConnection.setRequestMethod`。据此可以补实所用请求类的默认 POST 语义；尚未验证具体业务实例是否被后续改写，也没有真实发送。

文件对象和对应的表单字段名会从 `AosMultipartRequest` 传入通用 `MultipartRequest` 的文件 part 列表，这一衔接已经证实。但普通 `addReqParam` 不等于 multipart 文本 part：默认策略委托基类 `URIBuilder` 处理参数，其他策略分支才另行添加 multipart 字符串项。完整报文仍需核对业务策略，不能把已知字段一律放入 multipart 正文。

`AosMultipartRequest` 到通用 `MultipartRequest` 的继承关系已核实。在已追踪的 Hurl 后端分支，`HurlNetworkImpl → HurlRequestParams → MultipartEntity.writeTo`（`code_offset=5582176`）写入 `Content-Disposition` 的 name/filename，并通过 `FileInputStream` 读取文件；MIME 从文件名推断，失败回落为 `application/octet-stream`，boundary 由固定前缀加随机十六进制后缀构成。尚未验证实际上传的运行时 channel/后端选择，因此这些细节仅作为该分支证据，不视为图片路由必然采用的完整报文。

host 已从接口声明推进到实际标准解析器：`ConfigerHelper` 将 `aos_ugc_comment_url` 对应到 `aos.comment`，调用 `IHttpService.getHost`；classes5 的实际 `HttpService.getHost`（`code_item=4993384`）在 `4993400` 转发给 `DomainStorage.b`。`DomainStorage.c` 构造 production/testing/pre 数组，填充顺序由 `3091538` 的原始寄存器 v4/v0/v3 证明；`3091246/3091248/3091256` 实际选第 0 项字符串写入 map。因此该标准解析器对 `aos.comment` 返回 **`https://comment.amap.com/`**，并非只找到一个相邻域名。

此前仅在 primary/classes4/5/6/7/9 中未找到 `Lw`，是原受限材料的历史结论。本轮只新增读取已知官方 APK 的 classes2 entry（网络 3,836,282 字节，长度/CRC/Range 校验通过），找到 `Lw.h`（`code_item=6263292`）：`6263308` 调 FalconHostHelper.a，`6263316/6263322` 依次 append host 和路径。FalconHostHelper 在 `4042146/4042160` 检查并补尾斜杠；NetworkContext.b 经实际 AosURLProvider.getAosUrlByKey（`3636124`）调用 ConfigerHelper。结合上段标准 host 实现，可静态确定完整 URL 为 **`https://comment.amap.com/ws/ugc/comment/img_upload_new`**。

该结论限定标准 context/provider/HttpService 实现，不代表当前账号认证、实际运行时服务注册、网络后端/报文策略、上传成功或内容归因已验证。本次未追取/复刻设备签名，未向 comment 后端发送请求。旧网络层范围见 `upload_network_20261203.md`；host 数组顺序与返回值见 `host_protocol_20261203.md`，业务初始化精确寄存器见 `upload_url_initializer_20261203.md`；本轮补齐的五方法调用链、源哈希和可复现脚本见 `upload_url_resolved_20261203.md`。

### 9. AJX 目标页面的源码边界

对已有 classes6 定向解码 15 个 AJX 类，确认 `AjxFileInfo.getFileDataByPath`（`code_item=2351180`）经 URI/bundle 处理后在 `2351298` 调 `AjxBizFileInfo.GetBytesByPath`。后者（`2349812`）先在 `2349828` 调 nativeGetBytesByPath；只在 byte[] 为 null 且原路径以 `.js` 结尾时，于 `2349858/2349864` **追加** `.wlm`，`2349872` 重试。对应形式是 `.js.wlm`，不是替换扩展名。实际 native 方法 code_offset=0，没有 Java 指令体。

当前仍只有 `bundles.oajx` 的 131,072 字节头部及部分 baseline 材料；magic `ion` 与头部布局未形成可靠格式规范或成功解析器，不认定为 Amazon Ion，也不凭不可读字节断言加密。已查加载器没有给出新的可证明 HTTP 页面地址。评价 Edit.page.js、打卡 MarkPoint.page.js 的可读业务实现仍缺失，不能从包内路径或回落后缀构造提交协议。详细读取条件、哈希与范围见 `ajx_source_protocol_20261203.md`。

### 10. 当前任务源、关注与问答的公开源补查

第三轮检查既有 67 份 HTML/JS（5,148,244 字节），进行 28 条公开查询，并沿两条有来源的官方页面链路读取 6 份静态文件。仍未取得当前完整达人任务源、指定关注目标或互助问答的可接入契约。这个结论只覆盖已查来源，不表示整个平台不存在相关业务。

新增旧“我的贡献”页面的真实原生 GET 是 `/ws/feedback/v2/contribute/list`，参数为 pageNum、成功筛选 validStatus:1；它消费 feedbackId，并打开 feedback/trackDetail。因此是地点反馈贡献记录，不能替代当前任务、本人评论审核或互助问答。其旧配置为 HTTP sns host，没有调用或擅自升级业务 API。官方内容发布说明页仅有通用空 publicActId 容器配置，也未发现目标任务调用。本次没有继续猜任务 ID、枚举路由或重复失败业务探针。来源链、哈希和检查范围见 `daren_sources_round3_20261203.md`。

### 11. 旧每日签到的读写链与当前登录边界

定向核查既有旧会员 H5 后，确认 `userLevel` 的 util 实际定义了 `/ws/checkin/add/` 和 `/ws/checkin/records/`，均通过原生 `aosrequest` 发送逻辑 POST，参数包含 `[{tid,sign:1}]`。页面从 `getClientVer → getExtraUrl` 的原生回调取得 `data.tid`，传入记录读取和签到处理；`sign:1` 是桥接参数标记，不能作为最终签名使用。

已见 Android/iOS/Windows Phone 桥接均依赖原生容器，未发现这些签到函数的浏览器 HTTP 回退。因此，现有网页登录会话尚不能直接用于自动签到，也不能以 UID 或网页 sessionid 代替 tid。本次没有调用签到业务，没有新增签到执行器；该历史业务也不能替代当前六项达人任务。详细偏移、源哈希和检查范围见 `legacy_daily_sign_protocol_20261203.md`。

### 12. 重新提供原包后的完整导出复核

用户重新提供的 `gddt.zip` 为 7,806,176 字节，SHA-256 为 `3eef2946b8aaf9c3946f19b4771d7e78191305b69689a5b985d6f4b80ff625e4`。本轮分别核查请求和响应，不依赖旧 `capture.py` 的候选计数。141 个 ZIP 条目中有 70 个真实导出、70 个 macOS 元数据项和 1 个目录；真实导出中有 69 个 HTTP 响应（68 个 200、1 个 304），37 个正文可严格解析为 JSON。

可读请求 URL、图片 Referer 和明文 WGO 日志内的页面地址均指向既有 `2026UgcActivity/index.html`，没有取得六项达人任务各自实际 jumpUrl。旧分析未解析的记录 36 是图片请求的 null 响应占位；记录 51 是活动页 304，正文仅换行。记录 66 的 637 项配置 value/version 均为空，无法恢复其实际配置内容；可能涉及增量更新或设备已有缓存，不能据空值认定任务不存在。37 个 JSON 的对象、数组与内嵌 JSON 检查未发现 roundList、stepList、jumpUrl、checkinSchema 等任务字段。

13 条 h5_log 请求可进行严格 Base64 解码，但所得内容仍是未恢复语义的二进制；没有取得额外可用任务入口。该缺口和设备缓存缺失意味着不能宣称原包绝对没有其他地址，更不能把旧摘要候选数 0 当作完整排除证明。本轮仅离线核对，没有重放历史身份或签名、发送业务请求，亦没有把完整达人任务源改标为已接通。

请求来源和字段位置见 `capture_request_audit_20261203.md`；响应偏移、编码判断与边界见 `capture_responses_reaudit_20261203.md`。全部导出的脱敏逐项记录为 `capture_response_audit_20261203.json`，标准库离线复现脚本为 `inspect_capture_responses_20261203.py`。本次原包仍仅用于开发研究，正常运行不依赖 ZIP。

### 13. 写评活动与达人任务第一项的对应关系（2026-12-22）

- 官方 `general/info` 顶层 `actName` 为「【写评活动专用】1019打车阶梯活动」，而 `actMaterial.ugc_comment_task.act_name` 为「写真实评价 领10元打车券」，与桌面参考任务第一项完全一致。旧文案“独立 UGC 活动不计入高德达人任务”已纠正。
- `actMaterial.ugc_comment_task.act.jump_url` / `actJumpUrl` 指向 `2026UgcActivity/index.html?actId=act_5d63084c&actType=act_detail&scene=sc_1791889293633_ujqudy&asac=...`（经 `amapuri://webview/amaponline?url=...` 包装）。响应中没有 `fast_id` 或 `waitcommentList`，`nextActivityUrl` 为空字符串。
- 用真实登录会话在普通浏览器打开该 H5，只显示「页面加载失败，请稍后重试」，未发出任何 `/ws/` 请求；写评任务依赖高德 App 桥接。
- 2026-12-22 真实刷新返回 `isLogin=true`、`userActStatus=1`，第一条步骤 `stepName=子任务1`、`task_id=2109962742777491456`、`finishedNum=0`、`totalNeedNum=8`、`status=3`。
- 程序只在活动 fresh、已登录、任务数据可用且 `task_name` 精确匹配时，把 `review_coupon` 同步为官方进度 0/8（来源 `official_activity`、`can_execute=false`）；其余五项保持未同步；过期则不沿用历史进度。
- 公开仓库 `coolamoo/amoo-bridge-research` 仅记录无障碍界面操作；定向检查官方 APK `classes3/8.dex` 未命中问答/互助接口；`classes5/6.dex` 找到 `amapuri://feedback_ajx/feedbackHome`（`amap_bundle_basemap_feedback/FeedbackHomePage.page.js`）入口线索，但未取得 AJX 源码或 HTTP 契约。公开低代码 H5 `VE79Metq` 仅有活动内容与深链，无任务进度接口。
- 本轮 `bonus_records` 只读调用返回业务失败（脱敏文案「官方奖励记录查询未成功，未确认领取结果。」），原因未确定；未发送领奖请求。脱敏说明见 `daren_round4_20261222.md`。

## 后续接口接入顺序

1. **继续取得完整达人任务源。** 第一项已用 `act_5d63084c` 的 `act_name` 完成只读进度同步，但完整任务中心、其余五项任务 ID、规则与 jumpUrl 仍未知；旧金币列表不能顶替。
2. **补通评价的只读链路。** 当前最新待评探针已严格解析为业务失败；只有新的官方调用或配置证据时才继续核查容器要求，避免原样重试。写评活动 H5 依赖原生桥接，需要先取得 `fast_id` 或可用的官方待评列表协议；缺证据时保持读取失败。
3. **逐项形成契约。** 每项至少包含读取/初始化、实际操作、官方回执、进度回读；评论和图片还要审查/归因查询。字段来自官方源，不猜设备身份或消费端签名。
4. **再接入程序。** 用固定官方目标和既有加密会话；仅在成功和账号归属可验证时开放对应执行适配，运行不依赖 ZIP。
5. **区分状态。** 准备好、已提交、待审核、官方任务完成分别记录；不能本地递增官方完成次数。

当前生产端已修复“检查并领奖”入口，并为定时自动化的只读阶段失败接入有界重试；可使用的部分能力是写评活动的账号校验、进度检查，满足官方领取条件时的领奖和结果回读，以及达人任务第一项只读进度同步。2026-12-22 已用保存会话刷新真实账号，官方进度 0/8，自动写评价与其余五项仍未实现。高德模块 177 项测试和程序 `--check` 通过；实际奖励到账仍未验证。脱敏实测见 `automation_live_20261203.json` 与 `daren_round4_20261222.md`。

## 可追溯证据

研究文件位于仓库的 `data/amap/research/`（本地研究材料，不包含会话凭据或原始个人响应）：

- `daren_round4_20261222.md`：第四轮核对，确认 `act_5d63084c` 对应第一项达人任务、普通浏览器无法打开依赖 App 桥接的写评 H5、APK classes3/8 问答检索边界及 `feedback_ajx` 入口线索。
- `ugc_tasks_20261203.md`：评价候选参数、编辑器与刷新机制、只读结果及误判排除。
- `public_tasks_20261203.md`：官方公开准备接口、关注/打卡/车牌的证据边界。
- `daren_discovery_20261203.md`：官方 APK 资源来源、旧任务列表精确协议与原生证据。
- `review_protocol_20261203.md`：独立活动任务抽屉来源、原生/旧 H5 评价初始化、POI 公开评价与本人审核的边界。
- `social_tasks_20261203.md`：关注/问答/打卡的有限检查范围，打卡跳转、足迹卡片调用及 `checkinSchema` 解析。
- `upload_network_20261203.md`：POST 枚举映射、multipart 的 Hurl 后端分支，以及 host 的运行时配置链；未形成已验证上传请求。
- `upload_fields_20261203.md`：逐文件 MD5、图片与 POI 坐标来源、JPEG 缓存、ZIP entry 及真实 result 成功消费者。
- `host_protocol_20261203.md`、`upload_url_initializer_20261203.md`：标准生产 host 的数组/返回值、业务初始化证据，以及本轮补齐 URL 前的历史检查范围。
- `upload_url_resolved_20261203.md`：新增 classes2 中的 Lw.h，经过 FalconHostHelper/NetworkContext/实际 provider 闭合标准完整上传 URL；保留当前认证和实际回执缺口。
- `apk-public-upload-url-resolution-contracts.json`：classes2/4/6 固定源哈希及五个精确方法；`inspect_public_upload_url.py` 可本地复现，`apk-public-classes2-source.json` 记录唯一新增下载的范围与完整性。
- `ajx_source_protocol_20261203.md`：目标页字节读取链、`.js.wlm` 回落及 native/包材料边界。
- `daren_sources_round3_20261203.md`：当前任务源、关注与问答的第三轮公开来源补查，旧贡献列表的明确排除。
- `legacy_daily_sign_protocol_20261203.md`：旧每日签到的真实读写链、原生 tid 来源，以及当前网页会话不可直接接入的边界。
- `automation_live_20261203.json`：本轮真实账号与已部署接口的脱敏验证，官方 0/8、领奖请求数为 0 和每日 09:30 设置；不代表实际奖励到账。
- `capture_request_audit_20261203.md`、`capture_responses_reaudit_20261203.md`：原包重传后的全部真实请求/响应复核，区分可读活动入口、304/空配置、未解释日志与完整达人任务读取。
- `capture_response_audit_20261203.json`、`inspect_capture_responses_20261203.py`：70 个导出的脱敏偏移、哈希、编码与 JSON 结构记录及离线复现；没有会话凭据或原正文。
- `apk-public-host-resolution-contracts.json`、`apk-public-ajx-loader-contracts.json`：源哈希、指定方法及真实指令；复现脚本为 `inspect_public_host_source.py`、`inspect_public_ajx_source.py`，均不运行 APK 代码或业务网络。
- `waitcomment_probe_20261203.json`、`waitcomment_format_probe_20261203.json`、`waitcomment_syntax_probe_20261203.json`、`legacy_tasklist_probe_20261203.json`：脱敏实测。
- `apk-public-classes6-route-references.json`：请求类、指令与 DEX 坐标；`desktop_web/assets_manifest.json`：官网脚本来源与哈希。
- `apk-public-classes6-request-contracts.json`、`apk-public-classes6-request-callsites.json`、`apk-public-classes6-upload-response-contract.json`：请求类、参数构造、上传回调的精确静态证据。

主要官方来源：

- [2026UgcActivity 页面](https://c3-activity.amap.com/app/amap-h5/2026UgcActivity/index.html)；静态版本 `0.0.34`。
- [待评接口定义所在脚本](https://g.alicdn.com/amap-h5/2026UgcActivity/0.0.34/js/718-f4a05ff4345e59f20386.js)，SHA-256 `cdd34bb18b2d77daf4d4e654486ff512ae9ae08016fbb8fa211cf7a7cc5c1be9`。
- [官方 Android 下载配置](https://mapdownload.autonavi.com/apps/apps/amap-official/amap-official/mobile_and.json)。
- [旧会员页面](https://wap.amap.com/member/index.html)；[旧金币任务脚本](https://wap.amap.com/goldcoin/js/task-977f2194fa.js?2016118)。
- [地点搜索](https://lbs.amap.com/api/webservice/guide/api-advanced/search)；[路径规划 2.0](https://lbs.amap.com/api/webservice/guide/api/newroute)；[URI 标点](https://lbs.amap.com/api/uri-api/guide/mobile-web/point)；[官方 MCP 概述](https://lbs.amap.com/api/mcp-server/summary)。
- [内容发布服务补充说明](https://cache.gaode.com/activity/lowcode/h5/VywDhTPe/index.html)：内容发布与真实性核验说明；不能替代七任务的具体活动规则或审核通过条件。
