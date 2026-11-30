"""Windows launcher integration with a harmless isolated bootstrap script."""
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "nt", "Windows native launcher")
class LauncherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        windows = Path(os.environ.get("WINDIR", "C:/Windows"))
        compiler = next((path for path in (
            windows / "Microsoft.NET/Framework64/v4.0.30319/csc.exe",
            windows / "Microsoft.NET/Framework/v4.0.30319/csc.exe") if path.is_file()), None)
        if compiler is None:
            raise unittest.SkipTest(".NET Framework C# compiler unavailable")
        cls.temporary = tempfile.TemporaryDirectory(prefix="toolkit launcher 测试 " )
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.home = Path(cls.temporary.name)
        (cls.home / "src").mkdir()
        scripts = cls.home / ".venv/Scripts"
        scripts.mkdir(parents=True)
        # Reuse the installed interpreter through a separate venv redirector;
        # neither the real toolkit bootstrap nor any GUI is executed.
        shutil.copy2(ROOT / ".venv/Scripts/python.exe", scripts / "python.exe")
        shutil.copy2(ROOT / ".venv/pyvenv.cfg", cls.home / ".venv/pyvenv.cfg")
        stub = '''import ctypes, json, os, sys
from pathlib import Path
root = Path(__file__).resolve().parents[1]
(root / 'result.json').write_text(json.dumps({
    'has_console': bool(ctypes.windll.kernel32.GetConsoleWindow()),
    'arguments': sys.argv[1:], 'hidden': os.environ.get('APP_LAUNCHER_HIDDEN'),
    'cwd': str(Path.cwd())}, ensure_ascii=False), encoding='utf-8')
print('启动日志 stdout', flush=True)
print('启动日志 stderr', file=sys.stderr, flush=True)
'''
        (cls.home / "src/bootstrap.py").write_text(stub, encoding="utf-8")
        source = (ROOT / "src/launcher/Program.cs").read_text(encoding="utf-8")
        source = source.replace("__PROJECT_ROOT__", str(cls.home).replace('"', '""'))
        target = cls.home / "Program.cs"
        target.write_text(source, encoding="utf-8-sig")
        cls.executable = cls.home / "MultiPlatformToolkit.exe"
        compiled = subprocess.run([str(compiler), "/nologo", "/target:winexe",
                                   "/reference:System.Windows.Forms.dll",
                                   "/out:" + str(cls.executable), str(target)],
                                  capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
        if compiled.returncode:
            raise AssertionError(compiled.stdout.decode(errors="replace")
                                 + compiled.stderr.decode(errors="replace"))

    def run_launcher(self, *arguments):
        environment = os.environ.copy()
        environment["APP_DATA_DIR"] = "isolated data"
        result = subprocess.run([str(self.executable), *arguments], cwd=self.home.parent,
                                env=environment, capture_output=True, timeout=30,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        return json.loads((self.home / "result.json").read_text(encoding="utf-8"))

    def test_direct_launch_has_no_console_and_preserves_windows_arguments(self):
        arguments = ["", "空 格 & % ( )", 'embedded"quote', "C:\\path with spaces\\", "--check"]
        result = self.run_launcher(*arguments)
        self.assertFalse(result["has_console"])
        self.assertEqual(result["hidden"], "1")
        self.assertEqual(result["arguments"], arguments)
        self.assertEqual(Path(result["cwd"]), self.home)
        log = (self.home / "isolated data/logs/launcher.log").read_text(encoding="utf-8")
        self.assertIn("启动日志 stdout", log)
        self.assertIn("启动日志 stderr", log)
        self.assertIn("Bootstrap exit code: 0", log)

    def test_compiled_launcher_uses_gui_subsystem(self):
        data = self.executable.read_bytes()
        pe = struct.unpack_from("<I", data, 0x3c)[0]
        self.assertEqual(struct.unpack_from("<H", data, pe + 24 + 68)[0], 2)


if __name__ == "__main__":
    unittest.main()
