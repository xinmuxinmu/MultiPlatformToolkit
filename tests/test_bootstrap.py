"""Startup subprocess coverage; no installers, clients or visible windows run."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import bootstrap


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.environment = {"APP_LAUNCHER_HIDDEN": "1"}
        platform = SimpleNamespace(name="nt", environ=self.environment, replace=os.replace, path=os.path)
        self.platform = platform
        patcher = patch.object(bootstrap, "os", platform)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.python = self.root / ".venv" / "Scripts" / "python.exe"
        self.python.parent.mkdir(parents=True)
        self.python.touch()
        (self.root / "requirements.txt").write_text("offline-test-package==1.0\n", encoding="utf-8")
        self.addCleanup(bootstrap._FALLBACK_OUTPUT.clear)

    def assert_hidden(self, kwargs):
        self.assertEqual(kwargs["creationflags"], getattr(bootstrap.subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(kwargs["stdin"], bootstrap.subprocess.DEVNULL)

    def cache_environment(self):
        digest = hashlib.sha256((self.root / "requirements.txt").read_bytes()).hexdigest()
        (self.python.parent.parent / "toolkit-requirements.sha256").write_text(digest, encoding="ascii")
        self.dependency = self.python.parent.parent / "Lib/site-packages/example/__init__.py"
        self.dependency.parent.mkdir(parents=True, exist_ok=True)
        self.dependency.write_text("VALUE = 1", encoding="utf-8")
        paths = {str(path.resolve()): bootstrap._path_stamp(path)
                 for path in (self.python, self.dependency, self.dependency.parent.parent)}
        with patch.object(bootstrap.subprocess, "run", return_value=SimpleNamespace(
                returncode=0, stdout=json.dumps(paths))):
            self.assertTrue(bootstrap.dependencies_ready(self.python, requirements_digest=digest))
        self.assertTrue(bootstrap._cached_dependencies_ready(self.python, digest))
        return digest

    def test_interpreter_probe_stays_hidden_and_captures_its_output(self):
        with patch.object(bootstrap.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertTrue(bootstrap.interpreter_usable(self.python))
        self.assert_hidden(run.call_args.kwargs)
        self.assertTrue(run.call_args.kwargs["capture_output"])

    def test_dependency_probe_stays_hidden_and_captures_its_output(self):
        with patch.object(bootstrap.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertTrue(bootstrap.dependencies_ready(self.python))
        self.assert_hidden(run.call_args.kwargs)
        self.assertTrue(run.call_args.kwargs["capture_output"])
        self.assertNotIn("stdout", run.call_args.kwargs)
        self.assertNotIn("stderr", run.call_args.kwargs)

    def test_interpreter_failure_is_false_without_spawning_another_command(self):
        with patch.object(bootstrap.subprocess, "run", side_effect=OSError("offline executable missing")) as run:
            self.assertFalse(bootstrap.interpreter_usable(self.python))
        self.assertEqual(run.call_count, 1)

    def test_venv_repair_and_pip_inherit_launcher_pipes_without_a_console(self):
        with (patch.object(bootstrap, "interpreter_usable", side_effect=[False, True]),
              patch.object(bootstrap, "dependencies_ready", return_value=True),
              patch.object(bootstrap.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run,
              redirect_stdout(io.StringIO())):
            self.assertEqual(bootstrap.prepare_environment(self.root), self.python)
        self.assertEqual(len(run.call_args_list), 2)
        self.assertIn("venv", run.call_args_list[0].args[0])
        self.assertIn("--clear", run.call_args_list[0].args[0])
        self.assertIn("pip", run.call_args_list[1].args[0])
        for call in run.call_args_list:
            self.assert_hidden(call.kwargs)
            self.assertNotIn("stdout", call.kwargs)
            self.assertNotIn("stderr", call.kwargs)
            self.assertNotIn("capture_output", call.kwargs)
        marker = self.python.parent.parent / "toolkit-requirements.sha256"
        self.assertEqual(marker.read_text(encoding="ascii"),
                         hashlib.sha256((self.root / "requirements.txt").read_bytes()).hexdigest())

    def test_pip_failure_has_no_marker_and_does_not_start_the_desktop(self):
        with (patch.object(bootstrap, "interpreter_usable", return_value=True),
              patch.object(bootstrap.subprocess, "run", return_value=SimpleNamespace(returncode=7)) as run,
              redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, "退出码 7")):
            bootstrap.prepare_environment(self.root)
        self.assert_hidden(run.call_args.kwargs)
        self.assertFalse((self.python.parent.parent / "toolkit-requirements.sha256").exists())

    def test_up_to_date_environment_does_not_run_installation(self):
        marker = self.python.parent.parent / "toolkit-requirements.sha256"
        marker.write_text(hashlib.sha256((self.root / "requirements.txt").read_bytes()).hexdigest(), encoding="ascii")
        with (patch.object(bootstrap, "interpreter_usable", return_value=True),
              patch.object(bootstrap, "dependencies_ready", return_value=True),
              patch.object(bootstrap.subprocess, "run") as run):
            self.assertEqual(bootstrap.prepare_environment(self.root), self.python)
        run.assert_not_called()

    def test_unchanged_environment_reuses_successful_import_probe(self):
        self.cache_environment()
        with (patch.object(bootstrap, "interpreter_usable", return_value=True),
              patch.object(bootstrap, "dependencies_ready") as probe,
              patch.object(bootstrap.subprocess, "run") as run):
            self.assertEqual(bootstrap.prepare_environment(self.root), self.python)
        probe.assert_not_called()
        run.assert_not_called()

    def test_current_venv_interpreter_skips_redundant_version_child_process(self):
        digest = hashlib.sha256((self.root / "requirements.txt").read_bytes()).hexdigest()
        marker = self.python.parent.parent / "toolkit-requirements.sha256"
        marker.write_text(digest, encoding="ascii")
        with (patch.object(bootstrap.sys, "executable", str(self.python)),
              patch.object(bootstrap.sys, "version_info", (3, 15, 3)),
              patch.object(bootstrap, "interpreter_usable") as probe,
              patch.object(bootstrap, "dependencies_ready", return_value=True),
              patch.object(bootstrap.subprocess, "run") as run):
            self.assertEqual(bootstrap.prepare_environment(self.root), self.python)
        probe.assert_not_called()
        run.assert_not_called()

    def test_different_or_unsupported_interpreter_keeps_version_probe(self):
        with (patch.object(bootstrap.sys, "executable", "C:/Python/python.exe"),
              patch.object(bootstrap.sys, "version_info", (3, 15, 3))):
            self.assertFalse(bootstrap._current_interpreter_matches(self.python))
        with (patch.object(bootstrap.sys, "executable", str(self.python)),
              patch.object(bootstrap.sys, "version_info", (3, 12, 0))):
            self.assertFalse(bootstrap._current_interpreter_matches(self.python))

    def test_interpreter_probe_requires_python_315(self):
        with patch.object(bootstrap.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertTrue(bootstrap.interpreter_usable(self.python))
        self.assertIn("(3, 15)", run.call_args.args[0][2])

    def test_python_312_is_rejected_by_main(self):
        output = io.StringIO()
        with patch.object(bootstrap.sys, "version_info", (3, 12, 0)), redirect_stdout(output):
            self.assertEqual(bootstrap.main([]), 1)
        self.assertIn("Python 3.15", output.getvalue())

    def test_dependency_removal_runs_probe_and_repairs_missing_packages(self):
        self.cache_environment()
        self.dependency.unlink()
        with (patch.object(bootstrap, "interpreter_usable", return_value=True),
              patch.object(bootstrap, "dependencies_ready", side_effect=[False, True]) as probe,
              patch.object(bootstrap.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run,
              redirect_stdout(io.StringIO())):
            self.assertEqual(bootstrap.prepare_environment(self.root), self.python)
        self.assertEqual(probe.call_count, 2)
        self.assertIn("pip", run.call_args.args[0])

    def test_changed_dependency_or_interpreter_invalidates_cached_imports(self):
        digest = self.cache_environment()
        self.dependency.write_text("VALUE = 200", encoding="utf-8")
        self.assertFalse(bootstrap._cached_dependencies_ready(self.python, digest))
        digest = self.cache_environment()
        self.python.write_bytes(b"replacement interpreter")
        self.assertFalse(bootstrap._cached_dependencies_ready(self.python, digest))

    def test_changed_requirements_reinstall_despite_cached_imports(self):
        self.cache_environment()
        (self.root / "requirements.txt").write_text("offline-test-package==2.0", encoding="utf-8")
        with (patch.object(bootstrap, "interpreter_usable", return_value=True),
              patch.object(bootstrap, "dependencies_ready", return_value=True) as probe,
              patch.object(bootstrap.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run,
              redirect_stdout(io.StringIO())):
            self.assertEqual(bootstrap.prepare_environment(self.root), self.python)
        self.assertIn("pip", run.call_args.args[0])
        probe.assert_called_once()

    def test_import_environment_change_invalidates_cached_probe(self):
        digest = self.cache_environment()
        self.environment["PYTHONPATH"] = "another-module-directory"
        self.assertFalse(bootstrap._cached_dependencies_ready(self.python, digest))

    def test_new_site_package_invalidates_cached_probe(self):
        digest = self.cache_environment()
        site_packages = self.dependency.parent.parent
        (site_packages / "new_package.py").touch()
        # Force a distinct stamp even on filesystems with coarse timestamps.
        previous = site_packages.stat()
        os.utime(site_packages, ns=(previous.st_atime_ns, previous.st_mtime_ns + 1000000000))
        self.assertFalse(bootstrap._cached_dependencies_ready(self.python, digest))

    def test_corrupt_cache_falls_back_to_full_import_probe(self):
        self.cache_environment()
        bootstrap._dependency_cache_path(self.python).write_text("{broken json", encoding="utf-8")
        with (patch.object(bootstrap, "interpreter_usable", return_value=True),
              patch.object(bootstrap, "dependencies_ready", return_value=True) as probe,
              patch.object(bootstrap.subprocess, "run") as run):
            self.assertEqual(bootstrap.prepare_environment(self.root), self.python)
        probe.assert_called_once()
        run.assert_not_called()

    def test_force_check_bypasses_valid_cache(self):
        self.cache_environment()
        with (patch.object(bootstrap, "interpreter_usable", return_value=True),
              patch.object(bootstrap, "dependencies_ready", return_value=True) as probe):
            self.assertEqual(bootstrap.prepare_environment(self.root, force_check=True), self.python)
        probe.assert_called_once()

    def test_failed_probe_discards_previous_successful_cache(self):
        self.cache_environment()
        with patch.object(bootstrap.subprocess, "run", return_value=SimpleNamespace(returncode=1)):
            self.assertFalse(bootstrap.dependencies_ready(self.python))
        self.assertFalse(bootstrap._dependency_cache_path(self.python).exists())

    def test_check_argument_forces_environment_diagnostic(self):
        with (patch.object(bootstrap.sys, "version_info", (3, 15, 3)),
              patch.object(bootstrap, "prepare_environment", return_value=self.python) as prepare,
              patch.object(bootstrap, "launch", return_value=0) as launch):
            self.assertEqual(bootstrap.main(["--check"]), 0)
        prepare.assert_called_once_with(force_check=True)
        launch.assert_called_once_with(self.python, ["--check"])

    def test_hidden_verbose_diagnostic_keeps_no_window_and_returns_child_exit_code(self):
        with patch.object(bootstrap.subprocess, "call", return_value=9) as call:
            self.assertEqual(bootstrap.launch(self.python, ["--verbose"], self.root), 9)
        self.assert_hidden(call.call_args.kwargs)
        self.assertEqual(call.call_args.kwargs["env"]["APP_VERBOSE"], "1")
        self.assertEqual(call.call_args.kwargs["env"]["APP_QUIET"], "0")
        self.assertNotIn("stdout", call.call_args.kwargs)
        self.assertNotIn("stderr", call.call_args.kwargs)

    def test_normal_bat_verbose_remains_an_inherited_console(self):
        self.environment.clear()
        with patch.object(bootstrap.subprocess, "call", return_value=0) as call:
            self.assertEqual(bootstrap.launch(self.python, ["--verbose"], self.root), 0)
        self.assertNotIn("creationflags", call.call_args.kwargs)
        self.assertNotIn("stdin", call.call_args.kwargs)
        self.assertNotIn("stdout", call.call_args.kwargs)
        self.assertNotIn("stderr", call.call_args.kwargs)

    def test_normal_bat_environment_probes_do_not_force_hidden_flags(self):
        self.environment.clear()
        with patch.object(bootstrap.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            bootstrap.interpreter_usable(self.python)
            bootstrap.dependencies_ready(self.python)
        for call in run.call_args_list:
            self.assertNotIn("creationflags", call.kwargs)
            self.assertNotIn("stdin", call.kwargs)

    def test_normal_gui_uses_pythonw_app_log_and_status_protocol(self):
        self.python.with_name("pythonw.exe").touch()
        with (patch.object(bootstrap.subprocess, "Popen") as popen,
              patch.object(bootstrap, "wait_for_startup", return_value=(True, "ready")) as wait):
            self.assertEqual(bootstrap.launch(self.python, [], self.root), 0)
        command = popen.call_args.args[0]
        kwargs = popen.call_args.kwargs
        self.assertEqual(command[0], str(self.python.with_name("pythonw.exe")))
        self.assert_hidden(kwargs)
        self.assertEqual(kwargs["stderr"], bootstrap.subprocess.STDOUT)
        self.assertEqual(Path(kwargs["stdout"].name), self.root / "data" / "logs" / "app.log")
        self.assertEqual(kwargs["env"]["APP_QUIET"], "1")
        self.assertEqual(kwargs["env"]["APP_LAUNCHER_HIDDEN"], "1")
        self.assertFalse(Path(kwargs["env"]["APP_STARTUP_STATUS"]).exists())
        wait.assert_called_once()

    def test_gui_startup_failure_returns_nonzero_and_logs_app_log_location(self):
        self.python.with_name("pythonw.exe").touch()
        output = io.StringIO()
        with (patch.object(bootstrap.subprocess, "Popen"),
              patch.object(bootstrap, "wait_for_startup", return_value=(False, "offline startup failure")),
              redirect_stdout(output)):
            self.assertEqual(bootstrap.launch(self.python, [], self.root), 1)
        self.assertIn("offline startup failure", output.getvalue())
        self.assertIn("app.log", output.getvalue())

    def test_close_after_window_shown_is_success_even_if_process_already_exited(self):
        status_path = self.root / "startup.json"
        status_path.write_text(json.dumps({"state": "shown", "message": "窗口已显示"}), encoding="utf-8")
        process = SimpleNamespace(poll=Mock(return_value=0))
        self.assertEqual(bootstrap.wait_for_startup(process, status_path, timeout=0.1), (True, "窗口已显示"))

    def test_process_exit_before_window_is_shown_remains_a_startup_failure(self):
        process = SimpleNamespace(poll=Mock(return_value=0))
        ready, message = bootstrap.wait_for_startup(process, self.root / "missing.json", timeout=0.1)
        self.assertFalse(ready)
        self.assertIn("退出码 0", message)

    def test_main_without_stdout_or_stderr_records_failure_and_restores_streams(self):
        with (patch.object(bootstrap, "ROOT", self.root),
              patch.object(bootstrap.sys, "version_info", (3, 15, 3)),
              patch.object(bootstrap.sys, "stdout", None),
              patch.object(bootstrap.sys, "stderr", None),
              patch.object(bootstrap, "prepare_environment", side_effect=RuntimeError("offline setup failure"))):
            self.assertEqual(bootstrap.main([]), 1)
            self.assertIsNone(bootstrap.sys.stdout)
            self.assertIsNone(bootstrap.sys.stderr)
        output = (self.root / "data" / "logs" / "launcher.log").read_text(encoding="utf-8")
        self.assertIn("offline setup failure", output)
        self.assertEqual(bootstrap._FALLBACK_OUTPUT, {})

    def test_pythonw_fallback_output_is_forwarded_to_installers_not_capture_probes(self):
        self.environment.clear()
        with (patch.object(bootstrap.sys, "stdout", None), patch.object(bootstrap.sys, "stderr", None),
              bootstrap._startup_output(self.root)):
            self.assert_hidden(bootstrap._child_process_options())
            self.assertIs(bootstrap._child_process_options()["stdout"], bootstrap.sys.stdout)
            self.assertIs(bootstrap._child_process_options()["stderr"], bootstrap.sys.stderr)
            self.assertNotIn("stdout", bootstrap._child_process_options(capture_output=True))
            self.assertNotIn("stderr", bootstrap._child_process_options(capture_output=True))
            with patch.object(bootstrap.subprocess, "call", return_value=0) as call:
                bootstrap.launch(self.python, ["--check"], self.root)
            self.assertIs(call.call_args.kwargs["stdout"], bootstrap.sys.stdout)
            self.assertIs(call.call_args.kwargs["stderr"], bootstrap.sys.stderr)

    def test_missing_stderr_does_not_replace_an_existing_stdout(self):
        stdout = io.StringIO()
        with (patch.object(bootstrap.sys, "stdout", stdout),
              patch.object(bootstrap.sys, "stderr", None), bootstrap._startup_output(self.root)):
            self.assertIs(bootstrap.sys.stdout, stdout)
            self.assertNotIn("stdout", bootstrap._child_process_options())
            self.assertIs(bootstrap._child_process_options()["stderr"], bootstrap.sys.stderr)

    def test_relative_data_directory_stays_relative_to_project(self):
        self.environment["APP_DATA_DIR"] = "custom-data"
        with (patch.object(bootstrap.sys, "stdout", None), patch.object(bootstrap.sys, "stderr", None),
              bootstrap._startup_output(self.root)):
            print("offline relative output", flush=True)
        self.assertIn("offline relative output",
                      (self.root / "custom-data" / "logs" / "launcher.log").read_text(encoding="utf-8"))

    def test_non_windows_ignores_windows_launcher_flag(self):
        self.platform.name = "posix"
        self.assertEqual(bootstrap._child_process_options(), {})
        self.assertTrue(bootstrap.foreground_mode([]))


if __name__ == "__main__":
    unittest.main()
