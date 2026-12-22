"""Native-client API; GET state never opens or refreshes a browser."""
from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse

from . import core

router = APIRouter(prefix="/douyin-fans", tags=["抖音圈子粉丝任务"])


@router.get("/api/state", summary="读取本地设置、截图参考任务与最近网页快照")
def state(shared_accounts: bool = False):
    return core.state(include_shared_accounts=shared_accounts)


@router.post("/api/config", summary="保存官方圈子链接与共享账号选择")
def config(body: dict = Body(...)):
    try:
        return {"ok": True, "config": core.save_config(body)}
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@router.post("/api/qishui-execution", summary="开启或关闭汽水任务执行，关闭会停止当前连接的播放")
def qishui_execution(body: dict = Body(...)):
    if set(body) != {"enabled"} or type(body.get("enabled")) is not bool:
        return JSONResponse({"ok": False, "error": "执行开关只接受 enabled 布尔值。"}, status_code=400)
    try:
        return core.set_qishui_execution_enabled(body["enabled"])
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@router.get("/api/qishui-login/status", summary="只读查看本机汽水登录态连接及最近验证状态")
def qishui_login_status():
    from . import qishui_login
    return qishui_login.status()


@router.get("/api/qishui-accounts", summary="读取汽水本机保存账号的安全摘要")
def qishui_accounts_list():
    from . import qishui_accounts
    config = core.load_config()
    return {"ok": True, **qishui_accounts.list_accounts(core.HOME,
                                                        config.get("qishui_session_file", ""))}


@router.post("/api/qishui-accounts/select", summary="切换当前汽水账号并关闭任务执行")
def qishui_accounts_select(body: dict = Body(...)):
    if set(body) != {"id"} or not isinstance(body.get("id"), str):
        return JSONResponse({"ok": False, "error": "账号切换只接受账号 ID。"}, status_code=400)
    from . import qishui_accounts
    try:
        return {"ok": True, **qishui_accounts.select_account(body["id"])}
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@router.post("/api/qishui-accounts/rename", summary="修改本机汽水账号标签")
def qishui_accounts_rename(body: dict = Body(...)):
    if set(body) != {"id", "name"}:
        return JSONResponse({"ok": False, "error": "重命名需要账号 ID 和新标签。"}, status_code=400)
    from . import qishui_accounts
    try:
        return {"ok": True, **qishui_accounts.rename_account(body["id"], body["name"])}
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@router.post("/api/qishui-accounts/delete", summary="删除本机汽水账号记录")
def qishui_accounts_delete(body: dict = Body(...)):
    if set(body) != {"id"} or not isinstance(body.get("id"), str):
        return JSONResponse({"ok": False, "error": "删除账号只接受账号 ID。"}, status_code=400)
    from . import qishui_accounts
    try:
        return {"ok": True, **qishui_accounts.delete_account(body["id"])}
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@router.post("/api/qishui-login/connect", summary="连接本人的汽水会话文件或抓包并只读在线验证")
def qishui_login_connect(body: dict = Body(...)):
    from . import qishui_login
    return qishui_login.connect(body)


@router.post("/api/qishui-login/verify", summary="只读核验当前汽水 API 登录态、目标歌手及今日任务")
def qishui_login_verify(body: dict = Body(...)):
    if body:
        return JSONResponse({"ok": False, "error": "检查当前连接无需其他参数。"}, status_code=400)
    from . import qishui_login
    return qishui_login.verify()


@router.post("/api/qishui-login/disconnect", summary="断开本机汽水连接并关闭执行开关")
def qishui_login_disconnect(body: dict = Body(...)):
    if body:
        return JSONResponse({"ok": False, "error": "断开当前连接无需其他参数。"}, status_code=400)
    from . import qishui_login
    return qishui_login.disconnect()


@router.post("/api/qishui-login/qr/start", summary="获取汽水 PC 电脑扫码登录二维码，不启动客户端")
def qishui_qr_start(body: dict = Body(...)):
    from . import qishui_qr_login
    return qishui_qr_login.start(body)


@router.post("/api/qishui-login/qr/poll", summary="查询 PC 电脑扫码确认并核验保存本次汽水 PC 会话")
def qishui_qr_poll(body: dict = Body(...)):
    from . import qishui_qr_login
    return qishui_qr_login.poll(body)


@router.post("/api/qishui-login/qr/cancel", summary="取消本次 PC 电脑扫码尝试并丢弃临时登录材料")
def qishui_qr_cancel(body: dict = Body(...)):
    from . import qishui_qr_login
    return qishui_qr_login.cancel(body)


@router.post("/api/qishui-login/sms/send", summary="为本人汽水音乐账号请求短信验证码，不执行粉丝任务")
def qishui_sms_send(request: Request, body: dict = Body(...)):
    if request.query_params:
        return JSONResponse({"ok": False, "error": "短信登录参数仅接受 JSON 请求正文。"}, status_code=400)
    from . import qishui_sms_login
    return qishui_sms_login.send(body)


@router.post("/api/qishui-login/sms/confirm", summary="验证本人短信验证码并核验本次汽水会话，不执行粉丝任务")
def qishui_sms_confirm(request: Request, body: dict = Body(...)):
    if request.query_params:
        return JSONResponse({"ok": False, "error": "短信登录参数仅接受 JSON 请求正文。"}, status_code=400)
    from . import qishui_sms_login
    return qishui_sms_login.confirm(body)


@router.post("/api/qishui-login/sms/cancel", summary="取消本次汽水短信登录并丢弃临时登录材料")
def qishui_sms_cancel(request: Request, body: dict = Body(...)):
    if request.query_params:
        return JSONResponse({"ok": False, "error": "短信登录参数仅接受 JSON 请求正文。"}, status_code=400)
    from . import qishui_sms_login
    return qishui_sms_login.cancel(body)


@router.post("/api/qishui-login/client/scan", summary="只读检测已连接的 Android 设备与汽水客户端，不读取任何凭据")
def qishui_client_scan(body: dict = Body(default={})):
    from . import qishui_client_login
    if body:
        return {"ok": False, "stage": "error", "reason": "invalid_request",
                "message": "设备扫描不接受参数。", "devices": []}
    return qishui_client_login.scan()


@router.post("/api/qishui-login/client/import", summary="读取已登录汽水客户端的本人凭据，核验后保存为任务会话")
def qishui_client_import(request: Request, body: dict = Body(...)):
    if request.query_params:
        return JSONResponse({"ok": False, "error": "客户端导入参数仅接受 JSON 请求正文。"}, status_code=400)
    from . import qishui_client_login
    return qishui_client_login.import_session(body)


def _start(action, task_id="", *, payload=None):
    try:
        if payload is not None:
            return core.start(action, task_id, payload=payload)
        return core.start(action, task_id)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@router.post("/api/login", summary="打开专用浏览器供本人登录抖音")
def login():
    return _start("login")


@router.post("/api/open", summary="打开已保存的官方圈子页面，不点击任务")
def open_circle():
    return _start("open")


@router.post("/api/refresh", summary="按已保存来源读取官方圈子或汽水任务状态")
def refresh():
    return _start("refresh")


@router.post("/api/import-capture", summary="只在本地分析汽水抓包 ZIP，不重放请求")
def import_capture():
    return _start("import-capture")


@router.post("/api/qishui-comment", summary="将明确指定的汽水评论提交一次并独立复查任务计数")
def qishui_comment(body: dict = Body(...)):
    return _start("qishui-comment", payload=body)


@router.post("/api/qishui-run", summary="按明确显示的默认评论、接收人和歌曲执行未完成免费任务")
def qishui_run(body: dict = Body(...)):
    return _start("qishui-run", payload=body)


@router.post("/api/qishui-run/stop", summary="立即阻止预设后续步骤并请求停止当前静音播放")
def qishui_run_stop(body: dict = Body(...)):
    if body:
        return JSONResponse({"ok": False, "error": "停止当前任务无需其他参数。"}, status_code=400)
    try:
        return core.stop_qishui_run()
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@router.post("/api/qishui-comment/recheck", summary="只读复查既有评论记录，绝不重新提交评论")
def qishui_comment_recheck(body: dict = Body(...)):
    return _start("qishui-comment-recheck", payload=body)


@router.post("/api/qishui-share/prepare", summary="只读准备实时歌曲和可明确选择的分享会话，不发送")
def qishui_share_prepare():
    return _start("qishui-share-prepare")


@router.post("/api/qishui-share", summary="向明确选择且重新核对的会话发送一次歌曲卡片并复查任务")
def qishui_share(body: dict = Body(...)):
    return _start("qishui-share", payload=body)


@router.post("/api/qishui-share/recheck", summary="只读复查已有分享请求的任务计数，不重新发送")
def qishui_share_recheck(body: dict = Body(...)):
    return _start("qishui-share-recheck", payload=body)


@router.post("/api/qishui-share-action", summary="记录一次明确选曲的分享动作并独立复查任务，不向会话发送内容")
def qishui_share_action(body: dict = Body(...)):
    return _start("qishui-share-action", payload=body)


@router.post("/api/qishui-share-action/recheck", summary="只读复查已有分享动作的官方任务计数，不重新提交动作")
def qishui_share_action_recheck(body: dict = Body(...)):
    return _start("qishui-share-action-recheck", payload=body)


@router.post("/api/resolve", summary="只读解析官方小程序分享链接，不登录或执行任务")
def resolve():
    return _start("resolve")


@router.post("/api/qishui-listen", summary="实际静音播放明确所选歌曲，按设备实测时长上报并独立复查")
def qishui_listen(body: dict = Body(...)):
    return _start("qishui-listen", payload=body)


@router.post("/api/qishui-listen/recheck", summary="只读复查已有听歌记录，不重播或补报")
def qishui_listen_recheck(body: dict = Body(...)):
    return _start("qishui-listen-recheck", payload=body)


@router.post("/api/qishui-listen/stop", summary="立即停止此请求的静音播放，不受普通任务队列繁忙限制")
def qishui_listen_stop(body: dict = Body(...)):
    try:
        return core.stop_qishui_listening(body)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@router.post("/api/checkin", summary="只尝试明确免费的圈子签到并刷新复查")
def checkin():
    return _start("checkin")


@router.post("/api/open-task", summary="打开圈子官方入口，由本人处理所选免费任务")
def open_task(body: dict = Body(...)):
    return _start("open-task", str(body.get("task_id") or ""))
