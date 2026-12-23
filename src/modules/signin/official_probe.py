"""Independent, opt-in verification of official OAuth likes and iron-fan credit.

The official CLI owns its credentials. Saved web credentials are used only for
identity, post and task readback; this probe never calls the legacy App client.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
import time

from modules.signin import core


class OfficialProbeError(RuntimeError):
    submission_attempted = False


class OfficialCli:
    def __init__(self, entry=None, node="node", timeout=45):
        self.entry = Path(entry) if entry else (
            Path(__file__).resolve().parents[3] / "data/diagnostics/weibo-cli-probe"
            / "node_modules/@weibo-ai/weibo-cli/dist/index.js")
        self.node = node
        self.timeout = timeout

    def _run(self, *args):
        executable = shutil.which(self.node)
        if not executable or not self.entry.is_file():
            raise OfficialProbeError("未找到已安装的官方 CLI 或 Node.js，请先安装并完成官方授权")
        try:
            process = subprocess.run(
                [executable, str(self.entry), *map(str, args),
                 "--agent", "codex", "--output", "json"],
                shell=False, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=self.timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            # stdout/stderr and exception details can contain private data.
            raise OfficialProbeError(
                f"官方 CLI 未能完成（{type(exc).__name__}），未自动重试") from None
        if process.returncode:
            raise OfficialProbeError(
                f"官方 CLI 返回错误（退出码 {process.returncode}），原始输出已省略")
        try:
            data = json.loads(process.stdout)
        except (ValueError, TypeError):
            raise OfficialProbeError("官方 CLI 返回格式异常，原始输出已省略") from None
        if not isinstance(data, dict):
            raise OfficialProbeError("官方 CLI 未返回 JSON 对象")
        if (data.get("error") or str(data.get("error_code") or "0") != "0"
                or ("ok" in data and str(data["ok"]).lower() not in ("1", "true"))):
            raise OfficialProbeError("官方服务未确认请求成功，原始响应已省略")
        return data

    def status(self, expected_uid, *, require_trial=False):
        data = self._run("doctor")
        if str((data.get("user") or {}).get("id") or "") != str(expected_uid):
            raise OfficialProbeError("官方 CLI 账号与当前微博账号不一致，未提交点赞")
        if data.get("ready") is not True:
            raise OfficialProbeError("官方授权、开发者认证或服务尚未就绪")
        service = data.get("service_status") or {}
        if require_trial:
            if service.get("kind") != "trial_active":
                raise OfficialProbeError("本验证只使用免费体验，未调用正式付费服务")
            try:
                end = datetime.fromisoformat(str(service["trial_end_at"]).replace("Z", "+00:00"))
                valid = end.tzinfo is not None and end > datetime.now(timezone.utc)
            except (KeyError, ValueError, TypeError):
                valid = False
            if not valid:
                raise OfficialProbeError("免费体验已到期或有效期无法确认，未提交点赞")
            catalog = self._run("commands", "list", "--available")
            if catalog.get("service_status") != "trial_active" or not any(
                item.get("group") == "attitudes" and item.get("action") == "create"
                and item.get("access") == "allowed" and item.get("trial_enabled") is True
                for item in catalog.get("commands", []) if isinstance(item, dict)
            ):
                raise OfficialProbeError("官方点赞接口的免费体验权限未确认，未提交点赞")
        return {"uid": str(expected_uid), "service": service.get("kind"),
                "trial_end_at": service.get("trial_end_at")}

    def like(self, mid, expected_uid):
        if not re.fullmatch(r"[0-9]{1,25}", str(mid)):
            raise OfficialProbeError("目标微博 ID 无效，未提交点赞")
        self.status(expected_uid, require_trial=True)
        try:
            return self._run("attitudes", "create", "--id", str(mid), "--attitude", "heart")
        except OfficialProbeError as exc:
            exc.submission_attempted = True
            raise


def probe_current_account(cli, *, submit=False, cfg=None):
    cfg = dict(core.load_config()["weibo"] if cfg is None else cfg)
    cookie = core.norm_cookie(cfg.get("cookie") or "")
    fans = str(cfg.get("fans_fans_uid") or "").strip()
    blogger = str(cfg.get("fans_blogger_uid") or "").strip()
    if not cookie or not fans.isdigit() or not blogger.isdigit():
        raise OfficialProbeError("缺少当前账号或铁粉目标配置，未提交点赞")
    actual_uid, _ = core.current_weibo_user(cookie)
    if str(actual_uid or "") != fans:
        raise OfficialProbeError("实时微博账号与铁粉配置不一致，未提交点赞")
    service = cli.status(fans)
    day = time.strftime("%Y-%m-%d")
    result = {"date": day, "transport": "official_oauth_cli",
              "account_confirmed": True, "service": service,
              "submitted_actions": 0, "request_acknowledged": False,
              "post_liked": None, "task_completed": None,
              "credit_verified": False}
    senior = core.WeiboSenior(cfg, lambda *args: None)
    if senior._fans_blog_complete(cookie):
        return {**result, "state": "already_complete", "task_completed": True}
    if not submit:
        return {**result, "state": "ready_to_test", "task_completed": False}

    cli.status(fans, require_trial=True)
    actions = core.WeiboActions(cookie, lambda *args: None, app_uid=fans)
    candidates = [post for post in actions.fetch_user_posts(blogger, pages=2)
                  if str(post.get("author_id") or "") == blogger
                  and re.fullmatch(r"[0-9]{1,25}", str(post.get("mid") or ""))]
    picked = senior._select_unliked_post(actions, candidates)
    if not picked:
        return {**result, "state": "no_unliked_post", "task_completed": False}
    mid = picked["mid"]
    # Recheck just before writing: no undo/re-like, and no experiment once done.
    if senior._fans_blog_complete(cookie):
        return {**result, "state": "already_complete", "task_completed": True}
    if time.strftime("%Y-%m-%d") != day or actions.is_liked(mid) is not False:
        return {**result, "state": "inconclusive"}
    if str(core.current_weibo_user(cookie)[0] or "") != fans:
        raise OfficialProbeError("提交前当前微博账号已变化，未提交点赞")
    result["mid"] = mid
    try:
        cli.like(mid, fans)
        result["submitted_actions"] = 1
        result["request_acknowledged"] = True
    except OfficialProbeError as exc:
        # A transport failure can follow a successful server write. Read back
        # once through the normal checks, never retry or reveal raw output.
        result["request_error"] = "官方请求未确认，未自动重试"
        result["submitted_actions"] = int(exc.submission_attempted)

    try:
        for attempt in range(3):
            result["post_liked"] = actions.is_liked(mid)
            if result["post_liked"] is True:
                break
            if attempt < 2:
                time.sleep(1)
        result["task_completed"] = senior._fans_blog_complete(cookie, attempts=4)
    except core.SignError:
        return {**result, "state": "inconclusive"}
    if time.strftime("%Y-%m-%d") != day or not result["request_acknowledged"]:
        result["state"] = "inconclusive"
    elif result["post_liked"] is True and result["task_completed"] is True:
        result.update(state="counted", credit_verified=True)
    elif result["task_completed"] is False:
        result["state"] = "not_counted"
    else:
        result["state"] = "inconclusive"
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--submit", action="store_true",
                        help="仅当今日铁粉博文互动未完成时，对明确未赞原创帖提交一次官方点赞")
    parser.add_argument("--cli-entry", type=Path)
    parser.add_argument("--output", type=Path, help="保存不含登录凭据的验证报告")
    args = parser.parse_args(argv)
    try:
        result = probe_current_account(OfficialCli(args.cli_entry), submit=args.submit)
    except (OfficialProbeError, core.SignError) as exc:
        # Core network errors can include response content. Only our own
        # fixed diagnostics may be exposed.
        message = str(exc) if isinstance(exc, OfficialProbeError) else "当前账号或铁粉进度只读核验失败"
        result = {"state": "blocked", "message": message, "credit_verified": False}
    encoded = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 1 if result["state"] == "blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())
