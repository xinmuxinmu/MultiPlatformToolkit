"""Spark imports and browser entry points run without opening a real browser."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SparkStartupTests(unittest.TestCase):
    def run_isolated(self, body, *, before_import=""):
        with tempfile.TemporaryDirectory(prefix="toolkit-spark-test-") as temporary:
            environment = os.environ.copy()
            for key in ("DOUYIN_CHAT_DATA_DIR", "SPARK_HOME", "AI_CHECKIN_HOME", "WB_AUTHS_DIR",
                        "DOUBAO_CHECKIN_HOME", "QODER_SESSION_FILE", "WEIBO_CHAT_HOME",
                        "WEIBO_CHAT_OUT", "WEIBO_CHAT_STATE", "WEIBO_CHAT_PROFILE",
                        "TAOBAO_CHAT_HOME", "TAOBAO_CHAT_OUT", "TAOBAO_CHAT_PROFILE",
                        "BILI_CHAT_HOME", "BILI_CHAT_OUT", "BILI_CHAT_STATE",
                        "BILI_CHAT_PROFILE", "STARSKY_HOME"):
                environment.pop(key, None)
            environment.update(APP_DATA_DIR=temporary, APP_DISABLE_SCHEDULES="1", PYTHONUTF8="1")
            code = ("import sys; sys.path.insert(0, 'src')\nimport app.paths\n"
                    "sys.path.insert(0, 'src/modules/spark')\n"
                    + textwrap.dedent(before_import)
                    + "\nimport spark_main as service\n"
                    "from spark_backend import browser_manager as browsers, runtime, scheduler\n"
                    + textwrap.dedent(body))
            result = subprocess.run([sys.executable, "-X", "utf8", "-c", code],
                                    cwd=ROOT, env=environment, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_service_routes_load_without_selenium_or_browser_automation(self):
        self.run_isolated("""
            import app.server
            assert not any(name == 'selenium' or name.startswith('selenium.') for name in sys.modules)
            assert 'spark_backend.douyin_core' not in sys.modules
            assert 'spark_backend.douyin_sticker' not in sys.modules
            paths = {route.path for route in service.app.routes}
            assert {'/Api/Init', '/Api/Account/BrowserLogin', '/Api/login',
                    '/Api/login/Init/GetLoginPng', '/Api/LoginPhone'} <= paths
            assert any(getattr(route, 'path', None) == '/spark' and route.app is service.app
                       for route in app.server.app.routes)
            assert not runtime.init and runtime.driver is None
            assert runtime.browser_account_id is None
            assert not scheduler._scheduler_started
        """, before_import="""
            import importlib.abc
            class NoBrowserImports(importlib.abc.MetaPathFinder):
                def find_spec(self, fullname, path=None, target=None):
                    if fullname == 'selenium' or fullname.startswith('selenium.') or fullname in (
                            'spark_backend.douyin_core', 'spark_backend.douyin_sticker'):
                        raise AssertionError('Browser import during startup: ' + fullname)
            sys.meta_path.insert(0, NoBrowserImports())
        """)

    def test_account_migration_and_task_restoration_still_run_at_import(self):
        self.run_isolated("""
            import json
            assert runtime.active_account_id == 'test-account'
            assert scheduler.scheduled_tasks['test-task']['account_id'] == 'test-account'
            saved = json.loads(tasks.read_text(encoding='utf-8'))
            assert saved[0]['account_id'] == 'test-account'
            assert not scheduler._scheduler_started
            assert 'selenium.webdriver' not in sys.modules
            service.account_store.apply_active_account()
            assert list(scheduler.scheduled_tasks) == ['test-task']
        """, before_import="""
            import json
            from pathlib import Path
            import app.paths as paths
            index = paths.DOUYIN_CHAT_HOME / 'accounts/index.json'
            index.parent.mkdir(parents=True, exist_ok=True)
            index.write_text(json.dumps({'active': 'test-account', 'accounts': {
                'test-account': {'id': 'test-account', 'name': 'Local test', 'uid': 'test-account'}}}),
                encoding='utf-8')
            tasks = paths.SPARK_HOME / 'data/tasks.json'
            tasks.parent.mkdir(parents=True, exist_ok=True)
            tasks.write_text(json.dumps([{'task_id': 'test-task', 'account_id': 'default',
                'name': 'Local friend', 'time': '23:59', 'msg': 'offline test'}]), encoding='utf-8')
        """)

    def test_status_and_uninitialized_browser_requests_keep_their_responses(self):
        self.run_isolated("""
            assert service.GetInit(authorization=None, force=False) == {'code': 200, 'data': 'No'}
            assert service.GetLogin(authorization=None) == {'code': 200, 'data': 'No'}
            assert service.PngLogin(authorization=None)['code'] == 400
            assert service.GetLoginPng(authorization=None)['code'] == 400
            assert service.LoginPhone('86', 'test', authorization=None)['code'] == 400
            assert service.LoginPhoneInput('test', authorization=None)['code'] == 400
            assert 'selenium.webdriver' not in sys.modules
            assert 'spark_backend.douyin_core' not in sys.modules
        """)

    def test_lazy_browser_options_keep_headless_and_visible_login_settings(self):
        self.run_isolated("""
            from unittest.mock import patch
            assert 'selenium.webdriver' not in sys.modules
            with (patch.dict(browsers.config, {'browser_name': 'chrome', 'show_browser': False,
                    'browser_path': 'C:/offline-test/chrome.exe'}),
                    patch.object(browsers, '_installed_major', return_value=140)):
                hidden = browsers.build_browser_options('test-account')
                visible = browsers.build_browser_options('test-account', force_visible=True)
            assert 'selenium.webdriver' in sys.modules
            assert '--headless=new' in hidden.arguments
            assert '--window-size=1400,900' in hidden.arguments
            assert any(argument.startswith('--user-data-dir=') for argument in hidden.arguments)
            assert any('Chrome/140.' in argument for argument in hidden.arguments)
            assert hidden.binary_location == 'C:/offline-test/chrome.exe'
            assert '--headless=new' not in visible.arguments
            assert '--start-maximized' in visible.arguments
            assert runtime.driver is None
        """)

    def test_lazy_driver_creation_keeps_shared_and_new_browser_branches(self):
        self.run_isolated("""
            from selenium import webdriver
            from unittest.mock import patch, Mock
            for browser_name in ('edge', 'chrome'):
                for shared in (False, True):
                    constructor = 'Edge' if browser_name == 'edge' else 'Chrome'
                    options = Mock()
                    with (patch.dict(browsers.config, {'browser_name': browser_name}),
                            patch.object(browsers, 'ensure_localhost_bypass_proxy'),
                            patch.object(browsers, 'drop_mismatched_drivers'),
                            patch.object(browsers, 'shared_browser_alive', return_value=shared),
                            patch.object(browsers, 'build_browser_options', return_value=options) as build,
                            patch.object(webdriver, constructor) as create):
                        driver = browsers.create_webdriver('test-account', force_visible=True)
                        assert driver is create.return_value
                        used_options = create.call_args.kwargs['options']
                        if shared:
                            assert used_options.debugger_address == f'127.0.0.1:{browsers.CDP_PORT}'
                            build.assert_not_called()
                        else:
                            assert used_options is options
                            build.assert_called_once_with('test-account', True)
        """)

    def test_driver_errors_and_session_initialization_keep_behavior(self):
        self.run_isolated("""
            from selenium.common.exceptions import SessionNotCreatedException, WebDriverException
            from spark_backend import douyin_core
            from unittest.mock import patch, Mock, PropertyMock
            for error, code in ((SessionNotCreatedException('offline'), 400),
                                (WebDriverException('offline'), 500), (RuntimeError('offline'), 500)):
                with patch.object(service, 'create_webdriver', side_effect=error):
                    driver, response = service._create_account_driver('test-account')
                    assert driver is None and response['code'] == code
            driver = Mock()
            with (patch.object(service, '_create_account_driver', return_value=(driver, None)),
                    patch.object(douyin_core, 'Douyin') as douyin,
                    patch.object(service, 'load_friends', return_value=[]),
                    patch.object(service, '_douyin_logged_in', return_value=True),
                    patch.object(service, 'start_scheduler') as start,
                    patch.object(service, 'restore_tasks') as restore,
                    patch.object(service, '_fill_missing_sec_uids'),
                    patch.object(service, '_save_current_cookies_to_account')):
                response = service._start_browser_session('test-account')
                assert response['code'] == 200 and response['initialized']
                assert runtime.driver is driver and runtime.douyin is douyin.return_value
                assert runtime.browser_account_id == 'test-account'
                douyin.assert_called_once_with(driver)
                start.assert_called_once_with()
                restore.assert_called_once_with()
            driver.quit.side_effect = RuntimeError('already closed')
            service._quit_browser()
            assert runtime.browser_account_id is None and runtime.driver is None
            runtime.browser_account_id = 'stale-account'
            with patch.object(service, '_create_account_driver', return_value=(None, {'code': 500})):
                response = service._start_browser_session('new-account')
                assert response['code'] == 500 and runtime.browser_account_id is None
            with (patch.object(service, '_create_account_driver', return_value=(driver, None)),
                    patch.object(douyin_core, 'Douyin', side_effect=RuntimeError('offline'))):
                response = service._start_browser_session('new-account')
                assert response['code'] == 500 and runtime.browser_account_id is None
                assert runtime.driver is None and runtime.douyin is None
            driver = Mock()
            type(driver).current_url = PropertyMock(side_effect=RuntimeError('disconnected'))
            runtime.driver, runtime.douyin = driver, Mock()
            runtime.init = True
            runtime.browser_account_id = 'dead-account'
            assert browsers.check_driver()['code'] == 400
            assert runtime.browser_account_id is None and runtime.driver is None
        """)

    def test_visible_login_binds_account_and_failure_clears_ownership(self):
        self.run_isolated("""
            from spark_backend import douyin_core
            from unittest.mock import patch, Mock
            runtime.active_account_id = 'login-account'
            account = {'id': 'login-account', 'name': 'Offline account'}
            for fail_navigation in (False, True):
                driver = Mock()
                with (patch.object(service.account_store, 'get_account', return_value=account),
                        patch.object(service, '_create_account_driver', return_value=(driver, None)),
                        patch.object(douyin_core, 'Douyin') as douyin,
                        patch.object(service, 'load_friends', return_value=[]),
                        patch.object(service, 'unload_tasks'),
                        patch.object(service, 'restore_tasks'),
                        patch.object(service.group_store, 'load_groups'),
                        patch.object(service, 'start_scheduler'),
                        patch.object(service, '_douyin_logged_in', return_value=False)):
                    if fail_navigation:
                        douyin.return_value.goto_login_page.side_effect = RuntimeError('offline')
                    response = service.account_browser_login(
                        {'account_id': 'login-account'}, authorization=None)
                    if fail_navigation:
                        assert response['code'] == 500, response
                        assert runtime.browser_account_id is None
                        assert runtime.driver is None and runtime.douyin is None
                    else:
                        assert response['code'] == 200, response
                        assert runtime.browser_account_id == 'login-account'
                        assert runtime.login_pending['account_id'] == 'login-account'
                    service._quit_browser()
                    assert runtime.browser_account_id is None
        """)

    def test_lazy_login_imports_preserve_cookie_qr_and_sms_paths(self):
        self.run_isolated("""
            import base64, json
            from selenium.common.exceptions import NoSuchElementException
            from spark_backend import douyin_core
            from unittest.mock import Mock, patch
            runtime.driver = Mock()
            runtime.douyin = Mock()
            runtime.init = True
            runtime.driver.find_element.side_effect = NoSuchElementException('offline')
            inner = base64.b64encode(json.dumps([{'name': 'sessionid', 'value': 'offline'}]).encode()).decode()
            cookie = base64.b64encode(json.dumps(inner).encode()).decode()
            with (patch.object(service, 'check_driver', return_value=None),
                    patch.object(service.time, 'sleep'),
                    patch.object(service, '_save_current_cookies_to_account'),
                    patch.object(douyin_core, 'Douyin') as douyin):
                assert service.Login(cookie, False, authorization=None)['code'] == 200
                assert service.PngLogin(authorization=None)['code'] == 200
                assert service.GetLogin(authorization=None)['data'] == 'Yes'
                assert service.GetLoginPng(authorization=None)['code'] == 404
                runtime.driver.find_element.side_effect = None
                assert service.LoginPhone('86', 'test', authorization=None)['code'] == 200
                assert service.LoginPhoneInput('test', authorization=None)['code'] == 400
                assert douyin.LoginInit.call_count == 2
            runtime.driver = None
            runtime.init = False
        """)


if __name__ == "__main__":
    unittest.main()
