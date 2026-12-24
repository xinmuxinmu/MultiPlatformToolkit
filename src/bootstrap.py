"""Prepare the Python environment and launch the native desktop without a console."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parent.parent
MIN_PYTHON = (3, 15)
MIN_PYTHON_TEXT = "3.15"
_FALLBACK_OUTPUT = {}
IMPORTS = ("fastapi", "uvicorn", "PySide6.QtWidgets", "playwright.sync_api", "Crypto", "apscheduler",
           "av", "qrcode", "cryptography", "httpx", "PIL", "pillow_heif", "truststore", "certifi",
           "selenium", "schedule", "requests")
_IMPORT_ENVIRONMENT = ("PYTHONPATH", "PYTHONHOME", "PYTHONNOUSERSITE", "PYTHONUSERBASE", "PYTHONSAFEPATH")


def truthy(value):
    return str(value or "").strip().lower() not in ("", "0", "false", "no", "off")


def _child_process_options(environment=None, *, capture_output=False):
    """Keep every bootstrap child hidden when called by the GUI launcher."""
    environment = os.environ if environment is None else environment
    options = {}
    if os.name == "nt" and (truthy(environment.get("APP_LAUNCHER_HIDDEN")) or _FALLBACK_OUTPUT):
        options.update(creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                       stdin=subprocess.DEVNULL)
    if not capture_output:
        options.update(_FALLBACK_OUTPUT)
    return options


def _logs_directory(root, environment):
    data = Path(environment.get("APP_DATA_DIR") or root / "data")
    return (data if data.is_absolute() else root / data) / "logs"


@contextmanager
def _startup_output(root):
    """Give direct pythonw invocations a diagnostic sink as well."""
    missing = [name for name in ("stdout", "stderr") if getattr(sys, name) is None]
    if not missing:
        yield
        return
    logs = _logs_directory(root, os.environ)
    logs.mkdir(parents=True, exist_ok=True)
    with (logs / "launcher.log").open("a", encoding="utf-8", errors="replace", buffering=1) as log:
        originals = {name: getattr(sys, name) for name in missing}
        previous_output = _FALLBACK_OUTPUT.copy()
        try:
            for name in missing:
                setattr(sys, name, log)
                _FALLBACK_OUTPUT[name] = log
            yield
        finally:
            _FALLBACK_OUTPUT.clear()
            _FALLBACK_OUTPUT.update(previous_output)
            for name, original in originals.items():
                setattr(sys, name, original)


def environment_python(root=ROOT):
    return root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _dependency_cache_path(python):
    return python.parent.parent / ".toolkit-cache" / "dependencies.json"


def _dependency_context(python, digest):
    return {"version": 1, "python": str(python.resolve()), "requirements": digest,
            "bootstrap": _path_stamp(__file__),
            "imports": list(IMPORTS), "cwd": str(Path.cwd().resolve()),
            "environment": {name: os.environ.get(name) for name in _IMPORT_ENVIRONMENT}}


def _path_stamp(path):
    try:
        metadata = Path(path).stat()
        return [metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns]
    except FileNotFoundError:
        return None


def _cached_dependencies_ready(python, digest):
    """Reuse a successful import probe only while its files and search paths match."""
    try:
        cache = json.loads(_dependency_cache_path(python).read_text(encoding="utf-8"))
        if cache["context"] != _dependency_context(python, digest):
            return False
        paths = cache["paths"]
        if not isinstance(paths, dict) or not paths or str(python.resolve()) not in paths:
            return False
        return all(_path_stamp(path) == stamp for path, stamp in paths.items())
    except (OSError, ValueError, KeyError, TypeError):
        return False


def dependencies_ready(python, *, requirements_digest=None):
    # Collect the files of transitive imports too, so deleting or replacing a
    # dependency invalidates the cache even if requirements.txt is unchanged.
    if requirements_digest is not None:
        try:
            # Create this before measuring import search directories: writing a
            # cache directly into the venv root would invalidate its own stamp.
            _dependency_cache_path(python).parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    probe = """import importlib, json, os, sys
from pathlib import Path
[importlib.import_module(name) for name in IMPORT_NAMES]
paths = {str(Path(path or os.getcwd()).resolve()) for path in sys.path}
paths.update(str(Path(module.__file__).resolve()) for module in tuple(sys.modules.values())
             if getattr(module, '__file__', None))
paths.update(str(Path(path).resolve()) for path in
             (sys.executable, getattr(sys, '_base_executable', sys.executable),
              str(Path(sys.prefix) / 'pyvenv.cfg')))
paths.update(str(Path(path).parent) for path in tuple(paths) if Path(path).is_file())
def stamp(path):
    try:
        metadata = Path(path).stat()
        return [metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns]
    except FileNotFoundError:
        return None
print(json.dumps({path: stamp(path) for path in sorted(paths)}))
""".replace("IMPORT_NAMES", repr(IMPORTS))
    result = subprocess.run([str(python), "-X", "utf8", "-c", probe], capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=40,
                            **_child_process_options(capture_output=True))
    if result.returncode != 0:
        try:
            _dependency_cache_path(python).unlink(missing_ok=True)
        except OSError:
            pass
        return False
    if requirements_digest is not None:
        try:
            paths = json.loads(getattr(result, "stdout", "").strip().splitlines()[-1])
            cache = {"context": _dependency_context(python, requirements_digest), "paths": paths}
            target = _dependency_cache_path(python)
            temporary = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
            try:
                temporary.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
        except (OSError, ValueError, IndexError, TypeError, AttributeError):
            # A read-only environment can still launch after a successful probe.
            pass
    return True


def interpreter_usable(python):
    try:
        probe = f"import sys;sys.exit(0 if sys.version_info >= {MIN_PYTHON!r} else 1)"
        result = subprocess.run([str(python), "-c", probe],
                                capture_output=True, timeout=15, **_child_process_options(capture_output=True))
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _current_interpreter_matches(python):
    """Trust the already-running interpreter when it is the selected venv Python."""
    if sys.version_info < MIN_PYTHON:
        return False
    try:
        current = os.path.normcase(os.path.realpath(sys.executable))
        target = os.path.normcase(os.path.realpath(str(python)))
        return current == target
    except (OSError, TypeError, ValueError):
        return False


def prepare_environment(root=ROOT, *, force_check=False):
    environment, python = root / ".venv", environment_python(root)
    if not python.is_file() or not (_current_interpreter_matches(python) or interpreter_usable(python)):
        print("正在创建 / 修复 Python 虚拟环境…", flush=True)
        base = getattr(sys, "_base_executable", None) or sys.executable
        result = subprocess.run([base, "-m", "venv", "--clear", str(environment)], cwd=root,
                                **_child_process_options())
        if result.returncode or not python.is_file() or not interpreter_usable(python):
            raise RuntimeError(f"虚拟环境创建失败。请确认安装了完整的 Python {MIN_PYTHON_TEXT}+（包含 venv/pip），并查看上方错误。")
    requirements = root / "requirements.txt"
    digest = hashlib.sha256(requirements.read_bytes()).hexdigest()
    marker = environment / "toolkit-requirements.sha256"
    try:
        installed = marker.read_text(encoding="ascii").strip()
    except OSError:
        installed = ""
    ready = installed == digest and (
        (not force_check and _cached_dependencies_ready(python, digest))
        or dependencies_ready(python, requirements_digest=digest))
    if not ready:
        print("首次使用、依赖清单更新或环境缺少依赖，正在安装 Python 组件…", flush=True)
        result = subprocess.run([str(python), "-m", "pip", "install", "-r", str(requirements)], cwd=root,
                                **_child_process_options())
        if result.returncode:
            raise RuntimeError(f"依赖安装失败（退出码 {result.returncode}）。请检查上方网络/安装错误后重试；本次不会启动不完整的程序。")
        if not dependencies_ready(python, requirements_digest=digest):
            raise RuntimeError("依赖安装命令已结束，但组件仍无法导入。请在 .venv 中运行 src/main.py --check 查看详细错误。")
        temporary = marker.with_suffix(".tmp")
        temporary.write_text(digest, encoding="ascii")
        os.replace(temporary, marker)
    return python


def foreground_mode(arguments, environment=None):
    environment = os.environ if environment is None else environment
    return os.name != "nt" or any(flag in arguments for flag in ("--verbose", "--headless", "--check", "--help", "-h")) or truthy(environment.get("APP_VERBOSE")) or truthy(environment.get("NO_BROWSER"))


def wait_for_startup(process, status_path, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            status = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            status = {}
        if status.get("state") in ("shown", "ready", "activated"):
            return True, status.get("message") or "桌面已启动"
        if status.get("state") == "error":
            return False, status.get("message") or "桌面启动失败"
        code = process.poll()
        if code is not None:
            return False, f"程序在显示窗口前退出（退出码 {code}）。"
        time.sleep(.1)
    return False, "等待窗口就绪超时。程序可能仍在启动，请查看日志；再次启动会尝试唤起同一个窗口。"


def launch(python, arguments, root=ROOT):
    environment = os.environ.copy()
    environment["PYTHONUTF8"], environment["PYTHONIOENCODING"] = "1", "utf-8"
    if foreground_mode(arguments, environment):
        if "--verbose" in arguments or truthy(environment.get("APP_VERBOSE")):
            environment["APP_VERBOSE"], environment["APP_QUIET"] = "1", "0"
        else:
            environment["APP_QUIET"] = "0"
        return subprocess.call([str(python), "-X", "utf8", str(root / "src" / "main.py"), *arguments],
                               cwd=root, env=environment, **_child_process_options(environment))
    pythonw = python.with_name("pythonw.exe")
    if not pythonw.is_file():
        raise RuntimeError(f"找不到原生无控制台解释器：{pythonw}。请修复 Python 安装，或使用 启动.bat --verbose 诊断。")
    logs = _logs_directory(root, environment)
    logs.mkdir(parents=True, exist_ok=True)
    status_path = logs / ("startup-" + uuid.uuid4().hex + ".json")
    environment["APP_STARTUP_STATUS"] = str(status_path)
    environment["APP_QUIET"] = "1"
    log_path = logs / "app.log"
    try:
        with log_path.open("ab") as log:
            process = subprocess.Popen([str(pythonw), "-X", "utf8", str(root / "src" / "main.py"), *arguments],
                cwd=root, env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            ready, message = wait_for_startup(process, status_path)
        if not ready:
            print(message, flush=True)
            print(f"诊断日志：{log_path}\n也可运行：启动.bat --verbose", flush=True)
            return 1
        return 0
    finally:
        status_path.unlink(missing_ok=True)


def main(argv=None):
    with _startup_output(ROOT):
        for stream in (sys.stdout, sys.stderr):
            if stream and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        if sys.version_info < MIN_PYTHON:
            print(f"需要 Python {MIN_PYTHON_TEXT} 或更新版本。", flush=True)
            return 1
        try:
            arguments = list(sys.argv[1:] if argv is None else argv)
            return launch(prepare_environment(force_check="--check" in arguments), arguments)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"启动未完成：{exc}", flush=True)
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
