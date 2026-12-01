"""Add a Xingchi account by owned-browser login or explicit local token import."""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit

from modules.signin.core import _WS, _http_json, find_browser, kill_browser
from modules.ai_checkin import core, xingchi


ORIGIN = "https://api.xingchiapi.com"
LOGIN_URL = ORIGIN + "/login?redirect=/dashboard"
TIMEOUT = 300
POLL_INTERVAL = 1.0
_PROFILE_PREFIX = "xingchi-login-"
_ACTIVE_STAGES = {"launching", "waiting", "verifying"}
_CAPTURE_SCRIPT = """(() => {
  if (location.origin !== 'https://api.xingchiapi.com') return null;
  const auth_token = localStorage.getItem('auth_token') || '';
  const refresh_token = localStorage.getItem('refresh_token') || '';
  if (location.origin !== 'https://api.xingchiapi.com') return null;
  return {origin: location.origin, auth_token, refresh_token};
})()"""


class _LoginError(Exception):
    """Only fixed, credential-free messages are exposed to the user."""


def _same_origin(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and parsed.hostname == "api.xingchiapi.com"
                and parsed.port in (None, 443) and not parsed.username and not parsed.password)
    except (ValueError, TypeError, AttributeError):
        return False


def _page_socket(url: str, port: int) -> bool:
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "ws" and parsed.hostname == "127.0.0.1"
                and parsed.port == port and not parsed.username and not parsed.password
                and not parsed.query and not parsed.fragment
                and re.fullmatch(r"/devtools/page/[A-Za-z0-9-]+", parsed.path) is not None)
    except (ValueError, TypeError, AttributeError):
        return False


def _valid_token(value, *, optional=False) -> bool:
    return (isinstance(value, str) and len(value) <= 32768
            and (bool(value.strip()) or optional)
            and all(32 <= ord(char) <= 126 for char in value))


class XingchiLoginSession:
    def __init__(self):
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._generation = 0
        self._proc = None
        self._state = {"stage": "idle", "msg": ""}

    def snapshot(self) -> dict:
        with self._lock:
            # Expose a terminal result only once this worker finishes cleanup
            # and a new login can actually start.
            if (self._state["stage"] not in _ACTIVE_STAGES
                    and self._thread is not None and self._thread.is_alive()):
                return {"stage": "verifying", "msg": "正在结束登录操作，请稍候…"}
            return {"stage": self._state["stage"], "msg": self._state["msg"]}

    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._generation += 1
            generation = self._generation
            self._cancel = threading.Event()
            self._state = {"stage": "launching", "msg": "正在打开星驰官方登录窗口…"}
            self._thread = threading.Thread(target=self._run, args=(generation, self._cancel),
                                            name="xingchi-web-login", daemon=True)
            try:
                self._thread.start()
            except Exception:
                self._state = {"stage": "error", "msg": "登录窗口启动失败，请重试"}
                return False
            return True

    def start_import(self, auth_token: str, refresh_token: str = "") -> bool:
        """Verify explicitly supplied web credentials without opening a browser."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            if (not _valid_token(auth_token)
                    or not _valid_token(refresh_token, optional=True)):
                self._state = {"stage": "error", "msg": "网页登录令牌格式无效，请只填写令牌值"}
                return False
            token, refresh = auth_token.strip(), refresh_token.strip()
            if token.lower() == "bearer":
                token = ""
            elif token.lower().startswith("bearer "):
                token = token[7:].strip()
            if not _valid_token(token):
                self._state = {"stage": "error", "msg": "请填写网页 auth_token 后再导入账号"}
                return False
            self._generation += 1
            generation = self._generation
            self._cancel = threading.Event()
            self._state = {"stage": "verifying", "msg": "正在核实导入的星驰登录状态…"}
            self._thread = threading.Thread(
                target=self._run_import, args=(generation, self._cancel, token, refresh),
                name="xingchi-token-import", daemon=True)
            try:
                self._thread.start()
            except Exception:
                self._state = {"stage": "error", "msg": "账号导入启动失败，请重试"}
                return False
            return True

    def cancel(self) -> dict:
        with self._lock:
            if self._state["stage"] in _ACTIVE_STAGES:
                self._cancel.set()
                self._state = {"stage": "cancelled", "msg": "已取消登录，正在结束登录操作"}
            return self.snapshot()

    def shutdown(self) -> None:
        self.cancel()
        with self._lock:
            proc, worker = self._proc, self._thread
        self._stop_browser(proc)
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=4)

    def _set(self, generation: int, event: threading.Event, stage: str, message: str) -> bool:
        with self._lock:
            if generation != self._generation or event.is_set():
                return False
            self._state = {"stage": stage, "msg": message}
            return True

    @staticmethod
    def _launch(profile: Path):
        browser = find_browser()
        if not browser:
            raise _LoginError("未找到 Chrome 或 Edge，请先安装浏览器")
        return subprocess.Popen([
            browser, f"--user-data-dir={profile}", "--remote-debugging-port=0",
            "--remote-debugging-address=127.0.0.1", "--no-first-run",
            "--no-default-browser-check", "--new-window", LOGIN_URL,
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    @staticmethod
    def _read_port(profile: Path, proc, event: threading.Event, deadline: float) -> int | None:
        launch_deadline = min(deadline, time.monotonic() + 30)
        while time.monotonic() < launch_deadline:
            if event.is_set():
                return None
            if proc.poll() is not None:
                raise _LoginError("登录窗口已关闭，请重新打开")
            try:
                active_port = profile / "DevToolsActivePort"
                if active_port.stat().st_size > 1024:
                    raise _LoginError("登录窗口调试信息无效，请重试")
                lines = active_port.read_text(encoding="utf-8").splitlines()
                if (len(lines) >= 2 and lines[0].isdigit()
                        and re.fullmatch(r"/devtools/browser/[A-Za-z0-9-]+", lines[1])):
                    port = int(lines[0])
                    if 1 <= port <= 65535:
                        return port
            except (OSError, UnicodeError):
                pass
            event.wait(0.2)
        if time.monotonic() >= deadline:
            return None
        raise _LoginError("登录窗口未能启动，请重试")

    @staticmethod
    def _capture(port: int) -> tuple[str, str] | None:
        targets = _http_json(f"http://127.0.0.1:{port}/json/list", timeout=2)
        if not isinstance(targets, list):
            return None
        for target in targets:
            if (not isinstance(target, dict) or target.get("type") != "page"
                    or not _same_origin(target.get("url", ""))
                    or not _page_socket(target.get("webSocketDebuggerUrl", ""), port)):
                continue
            ws = None
            try:
                ws = _WS(target["webSocketDebuggerUrl"], timeout=3)
                response = ws.call("Runtime.evaluate", {"expression": _CAPTURE_SCRIPT,
                                  "returnByValue": True}, msg_id=1, timeout=3)
                value = response.get("result", {}).get("result", {}).get("value")
                if not isinstance(value, dict) or value.get("origin") != ORIGIN:
                    continue
                token, refresh = value.get("auth_token"), value.get("refresh_token", "")
                if not _valid_token(token) or not _valid_token(refresh, optional=True):
                    continue
                # OAuth can navigate or replace a page while CDP returns a result.
                current = _http_json(f"http://127.0.0.1:{port}/json/list", timeout=2)
                if not isinstance(current, list) or not any(
                    isinstance(item, dict) and item.get("id") == target.get("id")
                    and _same_origin(item.get("url", "")) for item in current
                ):
                    continue
                return token.strip(), refresh.strip()
            except Exception:
                # Navigation and closing an OAuth popup are normal while waiting.
                continue
            finally:
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
        return None

    @staticmethod
    def _verify(token: str) -> dict | None:
        try:
            profile = xingchi._request("/auth/me", token)
        except xingchi._ApiError as error:
            if error.status in (401, 403):
                return None
            raise _LoginError("登录状态校验失败，请检查网络后重试") from None
        if not isinstance(profile, dict):
            return None
        identifier = profile.get("id")
        if identifier is None:
            identifier = profile.get("user_id")
        valid_id = (type(identifier) is int and identifier > 0) or (
            isinstance(identifier, str) and bool(identifier.strip()) and len(identifier) <= 128
            and all(ord(char) >= 32 and ord(char) != 127 for char in identifier))
        return profile if valid_id else None

    @staticmethod
    def _save(token: str, refresh: str, profile: dict) -> dict:
        from modules.ai_checkin import xingchi_accounts
        return xingchi_accounts.upsert(profile, token, refresh)

    @staticmethod
    def _stop_browser(proc) -> bool:
        if proc is None:
            return True
        try:
            if proc.poll() is None:
                kill_browser(proc)
            proc.wait(timeout=3)
            return proc.poll() is not None
        except Exception:
            try:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=2)
                return proc.poll() is not None
            except Exception:
                return False

    @classmethod
    def _cleanup(cls, proc, profile: Path | None) -> None:
        stopped = cls._stop_browser(proc)
        if profile is None:
            return
        if not stopped:
            return
        # Only delete this session's direct child directory after browser shutdown.
        base = core.BASE_DIR.resolve()
        resolved = profile.resolve()
        if resolved.parent != base or not resolved.name.startswith(_PROFILE_PREFIX):
            return
        for _ in range(10):
            try:
                shutil.rmtree(resolved)
                return
            except FileNotFoundError:
                return
            except OSError:
                time.sleep(0.2)

    def _run_import(self, generation: int, event: threading.Event, token: str, refresh: str) -> None:
        deadline = time.monotonic() + TIMEOUT
        try:
            if event.is_set():
                return
            profile_data = self._verify(token)
            if time.monotonic() >= deadline:
                self._set(generation, event, "expired", "账号导入已超时，请重试")
                return
            if profile_data is None:
                raise _LoginError("导入的网页登录态无效或已过期，请在常用浏览器重新登录后再导入")
            # Import shares the browser-login save/cancel guard but never owns
            # or reads a browser, profile, clipboard, or CAPTCHA response.
            with self._lock:
                if generation != self._generation or event.is_set():
                    return
                self._save(token, refresh, profile_data)
                self._state = {"stage": "success",
                               "msg": "星驰账号导入成功，已添加或更新此账号；可以继续添加其他账号"}
        except _LoginError as error:
            self._set(generation, event, "error", str(error))
        except Exception:
            self._set(generation, event, "error", "星驰账号导入失败，请检查网络或本机数据目录后重试")
        finally:
            with self._lock:
                if generation == self._generation and event.is_set():
                    self._state = {"stage": "cancelled", "msg": "已取消星驰账号导入"}

    def _run(self, generation: int, event: threading.Event) -> None:
        deadline = time.monotonic() + TIMEOUT
        proc = profile = None
        try:
            if event.is_set():
                return
            core.BASE_DIR.mkdir(parents=True, exist_ok=True)
            profile = Path(tempfile.mkdtemp(prefix=_PROFILE_PREFIX, dir=core.BASE_DIR))
            if event.is_set():
                return
            proc = self._launch(profile)
            with self._lock:
                self._proc = proc
            port = self._read_port(profile, proc, event, deadline)
            if port is None:
                self._set(generation, event, "expired", "登录已超时，请重新打开登录窗口")
                return
            self._set(generation, event, "waiting",
                      "请在星驰窗口中使用邮箱密码或 Linux.do 登录；验证码也在该窗口完成")
            attempted = None
            while time.monotonic() < deadline and not event.is_set():
                if proc.poll() is not None:
                    raise _LoginError("登录窗口已关闭，请重新打开")
                try:
                    credentials = self._capture(port)
                except Exception:
                    credentials = None
                if credentials and credentials != attempted:
                    attempted = credentials
                    if not self._set(generation, event, "verifying", "正在核实星驰登录状态…"):
                        return
                    profile_data = self._verify(credentials[0])
                    if time.monotonic() >= deadline:
                        break
                    if profile_data is not None:
                        # Cancellation and persistence are serialized. No network
                        # request runs under this lock, so cancelling stays responsive.
                        with self._lock:
                            if generation != self._generation or event.is_set():
                                return
                            self._save(*credentials, profile_data)
                            self._state = {"stage": "success",
                                           "msg": "星驰登录成功，已添加或更新此账号；可以继续添加其他账号"}
                        return
                    self._set(generation, event, "waiting", "登录态尚未生效，请在窗口中完成登录")
                event.wait(POLL_INTERVAL)
            self._set(generation, event, "expired", "登录已超时，请重新打开登录窗口")
        except _LoginError as error:
            self._set(generation, event, "error", str(error))
        except Exception:
            self._set(generation, event, "error", "星驰登录未完成，请重新打开登录窗口重试")
        finally:
            self._cleanup(proc, profile)
            with self._lock:
                if generation == self._generation:
                    self._proc = None
                    if event.is_set():
                        self._state = {"stage": "cancelled", "msg": "已取消星驰登录"}


LOGIN = XingchiLoginSession()
