# QQ Music HTTP listening, advertising, and share evidence

Research date: 2026-11-29 (Asia/Shanghai).
This is the earlier discovery record. The current star_detail entry, modern player
serializer and later measured single-track experiment are documented in
`http_listen_followup.md`; advertising and sharing corrections are in
`http_ad_followup.md` and `http_share_followup.md`. Older detail-page handlers and
player constants below must not override those current findings.
Scope: HTTP and static official JavaScript only. No account-write experiment, client launch, browser, UI automation, or audio output performed by this researcher.
No cookie, user account ID, task token, vkey, or authenticated media URL is included.

## Official public sources

- Web player: https://y.gtimg.cn/music/portal/js/common/module/webplayer_0c489f1.js?max_age=31536000
- H5 player: https://y.qq.com/component/m/qmplayer/qmplayer.music.js?max_age=604800
- Medal detail: https://y.qq.com/n3/medal_collection/pages/medal_collection_v3/detail.667105db514726392256.bundle.js?max_age=6048000
- Advertising SDK: https://y.qq.com/tmead/h5/unisdk/h5unisdk-1.4.js
- Singer list: https://y.gtimg.cn/music/portal/js/v4/singer_d9d6bb1.js?max_age=31536000

These are minified sources. Character offsets below refer to the UTF-8 decoded local copies recorded at the end of this note.

## 1. Singer song list (account read verified)

Service: musichall.song_list_server / GetSingerSongList
Parameters:

    {"singerMid":"002QQzkl3o3nx1","order":1,"begin":0,"num":6}

Observed code 0. Response has singerMid, totalNum, songList; each row has songInfo.
Verified free candidates (pay.pay_play == 0):

| Name | ID | Mid | Duration seconds |
| --- | --- | --- | --- |
| 霜雪千年 | 108151067 | 003cfHwA2qNieC | 246 |
| 世末歌者 | 108409838 | 0017SY4b0kXX4V | 329 |
| 蠢货 | 201668266 | 002R5Tpd1uHDSM | 210 |

蠢货 is a solo 封茗囧菌 recording. Other top results may require paid playback; do not infer availability from list position.

## 2. Real audio access (HTTP read verified)

Official webplayer service: vkey.GetVkeyServer / CgiGetVkey

    {
      "guid":"<cookie pgv_pvid or official generated numeric GUID>",
      "songmid":["002R5Tpd1uHDSM"],
      "songtype":[0],
      "uin":"<current account>",
      "loginflag":1,
      "platform":"20"
    }

Official web comm is {uin, format:"json", ct:24, cv:0}. Existing project _medal_call comm also succeeded.
Observed code 0, nonempty sip and midurlinfo[0].purl, expiration 80400.
Join sip[0] and purl to obtain stream URL; use HTTPS. Never log the resolved URL.
Real Range GET bytes=0-4095 returned HTTP 206, Content-Type audio/mp4,
Content-Range bytes 0-4095/2564352, 4096 actual response bytes, host aqqmusic.tc.qq.com.
This proves authorized audio access only. No full listening run or play-stat report was performed.

## 3. Official web duration statistics (schema verified, medal credit UNVERIFIED)

Endpoint: https://stat.y.qq.com/pc/fcgi-bin/cgi_music_webreport.fcg
Method in official source: GET image/stat beacon.
Webplayer source offset 24610 and following:

    Count=<number of records>
    Fqq=<current logged-in account>
    Fguid=<pgv_pvid / _getGuid()>
    Ffromtag1=<comma joined source values>
    Ffromtag2=<comma joined parent values>
    Fsong_id=<comma joined numeric song IDs>
    Fplay_time=<comma joined actual integer play positions, seconds>
    Fstart_time=<comma joined Unix start timestamps, seconds>
    Ftype=<comma joined type values>
    Fversion=<g_webPlayer.getPlayerType()>
    Fid1=<comma joined error values>

Semantics:
- Fplay_time reads g_webPlayer.getCurPostion(). For safari/chrome/iPad/iPhone, source divides position by 1000 before parseInt.
- Fstart_time is captured as parseInt(new Date().getTime()/1000, 10) when adding a track.
- Normal Fid1 is 0.
- If a track has toptype: fromtag1=track.toptype, fromtag2=track.parentid.
- Otherwise: fromtag1=10050, fromtag2=track.songid.
- HTML5 audio player type is 3; use Fversion only for the actual implementation being represented.
- Literal type expression is: r.songmid && "qqmusic" == !!r.mtype ? a.type=3 : a.type=1.
  Due to string-versus-boolean equality, do not silently repair this expression or assume type=3.
- Records flush on subsequent song/playlist operations or unload; threshold is 5 records.
- No medal ID, medal-specific source, or task token appears in this report.

A future experiment must derive statistics from real media consumption and actual elapsed time/position, then read medal state back. Downloading a file or waiting alone does not establish a player position. Success of a statistics request does not establish medal credit.

## 4. H5 report is startup/source telemetry, not duration

Endpoint: https://stat6.y.qq.com/pc/fcgi-bin/fcg_h5_listen.fcg
qmplayer source offset 2810 and following:

    {
      "optime": "Date.now()",
      "qq": "userGetUin()",
      "mid": "song.mid",
      "int1": "song.type || 0",
      "from": "options.report",
      "g_tk": "getACSRFToken()"
    }

int1 is song type, NOT duration. The call is made when initiating playback.
The source's __endedHandler and __timeupdateHandler do not report full-song listening.
Do not use this endpoint as evidence that a track was heard in full.

## 5. Medal listen entry delegates to the client

Medal detail source offset 407066:

    listenSongTask(params):
      n = params.songList
      client.open("ui", "personalProfile", {singerMid: options.singerMid, tabId: "song"})
      after 500 ms:
        client.open("media", "playSonglist", {
          song: n.map(row => ({songid:row.id})),
          action:"backplay", hideLoading:1
        })

No medal-specific play source is passed here.
Generic handlePostTask only condition-reports when task.NeedReportCondition is nonzero.
Current listen_song task is reported as 0/6 and NeedReportCondition=0 in the parent research context.
This code gives no basis to directly claim listen completion via generic condition report.

## 6. Reward ads require actual SDK watch callback

Medal detail source offset 392962: setupAdEventListener handles COMPLETE_WATCH and passes event.token (or empty string) to handleWatchComplete.
handleWatchComplete resolves current task TaskType/Type and original ExtInfoStr, then calls reportTask(type, extInfo, token).
Source offset 418760: reportTask builds:

    {TaskType:type, MedalID:options.medalId, ExtInfoStr:extInfo,
     ...(token ? {Token:token} : {}), ...(custom ? {CustomExt:custom} : {})}

It then adds GroupKey/GroupKeyType via buildCommonParams and sends the official task condition request.
EXTRA_REWARD uses its corresponding callback token.

Advertising SDK source offset 8350: protocol loads window.UniSDKJSB and uses bridge.callHandler(action, data, callback), registerHandler, and unisdkscheme://__BRIDGE_LOADED__.
reqRewardAd/showRewardAd delegate to that protocol; no fetch/XMLHttpRequest adapter was found in this SDK.
The medal watchAdTask supplies posId and optional channel_type plus TaskID to reqRewardAd, then showRewardAd.
No verified HTTP-only origin for COMPLETE_WATCH token was found. Never fabricate it.

## 7. Shares depend on actual share callback

Medal detail source offset 407547:
- Selects songList[0].id or taskInfo.Ext.songID.
- Calls client.open("media", "playSonglist", {song:[{songid}], action:"play"}).
- Then calls client.open("other", "callShareSong", {songId}).
- Reports task only when callback n.code === 0.
Medal/page sharing uses callShareWeb and inspects the callback target.
No HTTP-only actual sharing action was verified; no share/post/message was performed.

## Local public source integrity

- webplayer: C:\Users\xinmu\AppData\Local\Temp\qq_http_js_common_module_webplayer.js; SHA256 a5f83a7764f797189d736f6422a9aac064f730a8b1ff8e26652e012758126373
- qmplayer: C:\Users\xinmu\AppData\Local\Temp\qq_http_qmplayer.js; SHA256 8ae1f99d01d87575d99275e548103d51b95019432b5bb5cdff4f04113531d012
- detail: C:\Users\xinmu\AppData\Local\Temp\qq_detail_listen.js; SHA256 da4d37baf60f0a7baa2e7eca0e5363949dd1d66612feaf2ffe11d34574e7b6a3
- unisdk: C:\Users\xinmu\AppData\Local\Temp\qq_http_ad_unisdk.js; SHA256 745a9f3c8d7b1dd8481153cc84d66c923cb1887718ec0b7497af8be07227fcbb
- singer: C:\Users\xinmu\AppData\Local\Temp\qq_http_js_v4_singer.js; SHA256 fdcf896c8c7d172109ffa121107846877e9502a92a66d2e71989bd273266d790


## 8. Current task coverage check

Read-only GetTaskList for medal 974436 returned 34 tasks, 9 completed on 2026-11-29.
After excluding completed, advertising, listening, sharing, purchases, farm and flip-card tasks,
only three rows remain: mini_game_singer/qm_merge_arena (merge challenge),
mini_game/qm_tonglou (tower challenge), and ai_sing_singer (singing support, 0/3).
All three have NeedReportCondition=0. No additional unfinished browse, rank-praise,
free-companion, or card-draw task is present. Current core already covers real HTTP
visits plus declared reports, rank praise, opt-in card draws, free companion,
validated flip games and free farm actions. The three extra page_browsed blind-box
promotions were real browse tasks and are now completed.

The AI singing gate's assertion that a client is necessarily required is broader
than current evidence: an official HTTP generation backend exists. The later
read-only profile query in section 9 verified that the account has no usable
personal model and zero general free generations; no generation was attempted.

## 9. AI singing HTTP investigation (not yet a verified executable free action)

Additional official sources:

- https://y.qq.com/n3/venus/pages/ai_timbre/event_detail.html
- https://y.qq.com/n3/venus/pages/ai_timbre/event_detail.627c45760961ee8d8110.bundle.js?max_age=6048000
- https://y.qq.com/n3/venus/pages/ai_timbre_pay/index.html
- https://y.qq.com/n3/venus/pages/ai_timbre_pay/index.fe6dd08b5d16fe9b748d.bundle.js?max_age=6048000

### Verified activity read

Service music.venus.VenusMusicTimbrePlazaSvr / HandleGetOperatorIdolThemeDetail:

    {"singerID":"974419","from":"xunzhang","includeTempSong":true}

Observed code 0, 9 songs in first page, hasMore=1. All first-page songs have
limitedFreeTypeMask=0 and timbreType different from 20000. Their generation
product versions carry prices. Availability alone does not establish free generation.
Example metadata: 霜雪千年, 东京不太热, 世末歌者, 芳华慢 and 爱的魔法.
No generation was submitted.

### Reuse existing QQ login

The official pay bundle exchanges the existing QQ Music Cookie:

    POST https://tj.y.qq.com/matrix/qmusic-union-login
    Content-Type: application/json
    {"type":1,"uin":"<current account>"}

Observed code=0 with nonempty data.SessionId and data.UserID. Values were not
printed or persisted. The source caches the session for one hour and then sends
X-Session-Id to Matrix. The user does not need another QR login for this exchange.
The exchange did not produce music, spend assets, post or report task completion.

### Model and free balance preconditions (account read verified)

Official profile request:

    POST https://tj.y.qq.com/matrix/transmit
    X-Session-Id: <actual exchanged session>
    Cookie: <existing QQ Music Cookie>
    {
      "transmitType":2,
      "Meta":{"hData":{
        "method":"POST", "route":"l5://192002625:188959",
        "url":"/api/ai_song/venus/profile/get_profile"
      }},
      "body_raw":{},
      "tpp_flag":false
    }

The ordinary pay-page getter calls its profile wrapper with no arguments. Its
JavaScript object has undefined bClear fields, which JSON.stringify omits; the
resulting body_raw is therefore `{}`. Use that exact read-only shape rather than
adding guessed optional flags.

The earlier request with four explicitly false bClear fields timed out, including
one bounded repeat at 18.078 seconds. A later request with the source-exact empty
body succeeded immediately. These observations do not prove that the false flags
caused the timeout, but the empty-body transport and authentication are verified.
All these requests used HTTP only, with redirects disabled and sanitized output.

Read-only observations on 2026-11-29:

| Route | Result | Elapsed |
| --- | --- | --- |
| `POST https://tj.y.qq.com/matrix/qmusic-union-login` | HTTP 200, code=0, nonempty session and Venus user identity | 0.235 s; later repeat 0.204 s |
| `POST https://tj.y.qq.com/matrix/transmit`, inner profile route, four explicit false fields | socket read TimeoutError; no response body or status obtained | 18.078 s |
| `POST https://tj.y.qq.com/matrix/transmit`, inner `/api/ai_song/venus/profile/get_profile`, body_raw={} | HTTP 200, outer code=0, parsed inner code=0 | 0.359 s |

Verified profile fields: `timbreModStatus=0` (NotExist), no modTaskID, and
`makeRights.generalRemainCnt=0`. The saved QQ login is valid and requires no new
QR login. Current blockers are an absent personal timbre model and zero general
free-generation balance. A song-specific free offer, if one exists, would not
itself supply a personal model. No voice upload, model training, song generation,
asset deduction, purchase, publication, or medal-completion report was performed.

A speculative direct venus.y.qq.com/api/ai_song/venus/profile/get_profile path
previously returned HTTP 404; it is not a working fallback and was not retried.

Model states: NotExist=0, Running=1, Succ=2, Fail=3. The event detail make button
checks timbreModStatus and model task information; without a usable model/modTaskID,
it sends the user to personal voice recording/model creation. Do not upload a
substitute voice or train a model without the user's actual authorized recording.

The pay bundle's exact checkNeedPay first returns false when:

    userProfile.makeRights.generalRemainCnt > 0

Otherwise free generation requires applicable limitedFreeMask bits or
timbreType=20000, or an already-made variant treated separately by the source.
AssetsType_FreeCount=3; vouchers are separate (2), not unlimited free use.
The ticket route is ai_song/venus/profile/get_ticket_count with:

    {"userID":"<Venus user ID>","ticket_usage_type":"<source selected usage type>","eventID":"<optional event ID>"}

No request was sent with guessed usage type or guessed user ID.

### Generation request from official source (NOT sent)

Route ai_song/venus/make_song/gen_new_song via the same Matrix transmit wrapper:

    {
      songMID: song.accInfo.songMid,
      type: <source mapping from selected supported typeMask/product>,
      qMusicUin: <actual QQ Music account>,
      traceid: song.accInfo.traceid,
      couponType: <only for intentional actual positive-type coupon use>,
      needWaitTimbre: <actual model state>,
      makeSongFrom: 5,
      makeType: 0,
      extra: {
        ai_song: JSON.stringify({
          from:"xunzhang", adtag:"xunzhang", searchid:<actual optional value>,
          userID:<actual Venus ID>, songMid:<actual song mid>, scope:"ai_timbre",
          rec_traceid:<actual optional recommendation trace>, isHitZeroshot:<actual mode>
        }),
        activityid:<actual optional activity>
      },
      publishStatus:<explicit choice>, modTaskID:<actual model task>,
      isAiTimbre:<actual mode>, hc_tag:<actual chorus mode>, singer_first:<actual option>,
      userAdaptTone:0,
      entryReport:{adtag:"xunzhang",searchid:<actual optional value>}
    }

makeSongFrom=5 is EmMakeSongFromXunZhang; makeType=0 is
ReferenceAudioCategoryOfficial. Public=1; Private=2. The source defaults to Public.
An automatic free implementation must explicitly choose Private, avoid overwriting
existing works, avoid coupon/credit/cash purchases, and verify actual generation.
Whether Private generation credits the medal is still UNVERIFIED. The UI navigates
using returned taskID; no verified direct medal report shortcut was found.
No generation, asset deduction, publish or condition report was sent.

## 10. CPU-only silent media consumption feasibility

A computation-only pipeline could technically consume the authorized HTTP audio
without a browser, QQ client, OS playback API or speaker output:

1. Open the verified official stream, never logging its vkey URL.
2. Demux and decode real audio packets into in-process PCM frames.
3. Validate media timestamps; derive position from actual sample counts and rates.
4. Pace consumption against monotonic elapsed time with bounded prebuffering/cancellation.
5. Finish only on actual decoder end-of-stream, handling truncation and errors.

This is real media-frame processing, unlike inferring position from byte counts
or sleep alone. PyAV documents demux/decode and AudioFrame sample timestamps/rates:
https://pyav.basswood.io/docs/stable/api/container.html
https://pyav.basswood.io/docs/stable/api/audio.html
The current virtualenv has numpy but no av, soundfile, miniaudio or pydub. No decoder
was installed and no full decoding run was performed in this investigation.

Boundary: this establishes technical silent media processing, NOT verified QQ
medal listening credit. Official web statistics report their own player's position;
Fversion=3 identifies the HTML5 branch, not an arbitrary Python decoder. No compatible
custom-player identity, medal source tag or compatible signed record was verified.
The task entry delegates to native playSonglist with NeedReportCondition=0.
A future experiment would need an appropriate report identity, real media consumption
and task-list credit readback. Do not fabricate identity, duration, SDK proof or signature.
No listening completion/statistics report was sent here.

## Minimal safe reproducible HTTP read

This reuses saved login, reads activity metadata and prints no sensitive fields:

~~~python
import sys
sys.path.insert(0, "src")
from modules.qq_tasks import core
client = core.MusicClient(core.load_music()["cookie"])
code, data = client._medal_call(
    "music.venus.VenusMusicTimbrePlazaSvr", "HandleGetOperatorIdolThemeDetail",
    {"singerID": "974419", "from": "xunzhang", "includeTempSong": True},
)
print("code", code)
if code == 0 and isinstance(data, dict):
    for row in data.get("songList") or []:
        info = row.get("accInfo") or {}
        print(info.get("songName"), "limitedFreeTypeMask", info.get("limitedFreeTypeMask"))
~~~
