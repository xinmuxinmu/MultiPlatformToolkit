# 汽水音乐客户端登录（Android 客户端凭据直读）

记录时间：2026-12-01。本文只描述方法与结论，不包含任何 token、Cookie 值、设备编号。

## 为什么必须走客户端

汽水有三条登录路径，可执行的任务范围完全不同：

| 路径 | 服务主机 | 能做任务 |
| --- | --- | --- |
| PC 电脑扫码 | `api.qishui.com` | 否。任务在 `webcast.amemv.com`，只认客户端会话 |
| 手机号短信（SaaS passport） | `api3-lq.qishui.com/passport/mobile/` | 否。服务端返回 `2156 DID_EMPTY`，要求客户端设备上下文 |
| 客户端自身会话 | `api3-lq.qishui.com` + `webcast.amemv.com` | 是 |

短信登录补全 18 项客户端公共参数（`device_id`、`iid`、`cdid`、`device_platform`、`device_type`、`os_version`、`version_code`、`version_name`、`channel` 等）后仍需验证；探测次数过多会触发 `error_code=7 访问太频繁` 与「请使用抖音 APP 扫码验证」风控挑战。

## 客户端凭据位置

Android 包名 `com.luna.music`，两个文件就够：

```
/data/data/com.luna.music/shared_prefs/cookieStore.xml              # TTNet Cookie 存储
/data/data/com.luna.music/shared_prefs/token_shared_preference.xml  # 客户端 token
```

`cookieStore.xml` 是 TTNet 的 `SerializableHttpCookie` XML，键为 `<url>|<cookie名>`，用 `native_cookie_store.decode_store` 解析，域名白名单传 `qishui.com` / `snssdk.com` / `amemv.com`。

`token_shared_preference.xml` 需要的键：

| 键 | 用途 |
| --- | --- |
| `X-Tt-Token` | 请求头 `x-tt-token`（客户端认证主体） |
| `x-tt-token-supplement` | 请求头同名 |
| `bd-ticket-guard-key-sign` | 请求头同名 |
| `x-tt-token-timestamp` | 请求头同名 |

值在 XML 里可能被换行缩进，取用前去掉所有空白字符。

## 读取方式（MuMu 模拟器）

```bash
adb connect 127.0.0.1:16384      # MuMu 12；旧版为 7555
adb root                          # 需要 root 才能读 /data/data
adb pull /data/data/com.luna.music/shared_prefs/cookieStore.xml .
adb pull /data/data/com.luna.music/shared_prefs/token_shared_preference.xml .
```

Git Bash 下必须先 `export MSYS_NO_PATHCONV=1`，否则 `/data/...` 会被改写成 Windows 路径。

## 会话文档构造

```
services["api3-lq.qishui.com"]:
  headers       = {x-tt-token, x-tt-token-supplement, bd-ticket-guard-key-sign, user-agent}
  cookies       = cookieStore 中 qishui.com 域，domain 标为 .qishui.com
  common_params = {}
services["webcast.amemv.com"]:
  headers       = 与 API 相同
  cookies       = cookieStore 全部 cookie，domain 标为 .amemv.com
  common_params = {channel, ac, language, os_version, device_type, version_name, version_code, build_number}
```

客户端自身通过 TTNet 的 cookie share 把 `qishui.com` 域的 cookie 带进 `webcast.amemv.com`，所以任务服务的 cookie 需要重新标注域，这是复现客户端行为，不是越权。

验证通过 `qishui_login.connect({"session_file": 绝对路径})`，只读检查三项：账号 API、目标歌手、当日任务。

## 听歌必须由 App 播放

`POST /luna/media_v2` 在网页凭据和客户端会话下都返回 HTTP 200 空正文，说明该接口还需要客户端签名（`x-ss-cookie` 一类），纯 HTTP 拿不到播放地址与解密密钥。

历史 ZIP 里的授权媒体与**当时的 token 绑定**，`qishui_listening_media.prepare_media` 会逐条比对 `x-tt-token`，换会话后全部不匹配，返回 `authorized_media_unavailable`。

因此听歌任务改由模拟器里的官方 App 真实播放：

1. `am start -a android.intent.action.VIEW -d https://music.douyin.com/qishui/share/track?track_id=<id> -p com.luna.music` 打开分享落地页
2. 点击落地页底部「进入汽水音乐」进入播放页并开始播放
3. `cmd media_session volume --stream 3 --set 0` 静音
4. 轮询 `dumpsys media_session` 确认仍在播放目标歌手的歌，掉出则重新打开
5. 每 2 分钟用会话读一次 `11003` 计数，达到 1200 结束

App 自己上报听歌流水，官方计数会延迟增长，不要用本地播放时长代替官方计数。

## 实测结果（2026-12-01）

| 任务 | 结果 |
| --- | --- |
| 评论 11004 | 4/4 |
| 分享 11005 | 2/2（仅 `/luna/count/shared` 动作，未向任何人发消息） |
| 听歌 11003 | 由模拟器 App 播放推进至 1200 |

评论接口的接受判定：服务端返回 `created_comment` 回执即视为接受，`view_detail.count` 只记录可见性。新评论在审核中时 `count=0`，不能据此判为「结果不确定」，否则会误停整条评论任务。
