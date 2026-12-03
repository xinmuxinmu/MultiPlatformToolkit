"""网易云任务核验失败与部分完成的界面回归测试，不访问账号或网络。"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtWidgets import QApplication

from app.desktop.task_components import overview_data
from app.desktop.task_page import TaskPage


class NeteaseDesktopResultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def test_stale_completed_tasks_are_not_presented_as_confirmed(self):
        state = {"config": {"cookie": "offline-secret"}, "cached": {
            "missions_verified": False, "missions": [
                {"title": "发布笔记", "status": "COMPLETED", "current": 2, "total": 2},
            ],
        }}
        info = overview_data("/netease-fans", state, {"pending": 1})
        self.assertEqual(info["tasks"][0]["status"], "待核对")
        self.assertEqual(info["tasks"][0]["progress"], "2/2")
        self.assertIn("上次进度", info["notice"])
        self.assertIn("等待核验", info["notice"])
        self.assertNotIn("offline-secret", str(info))

    def test_partial_progress_and_read_warning_are_both_visible(self):
        info = overview_data("/netease-fans", {"cached": {
            "warn": "任务列表读取失败",
            "missions": [{"title": "点赞", "current": 3, "total": 5}],
        }}, {"ok": 4, "partial": 1, "pending": 0, "fail": 0})
        self.assertEqual(info["tasks"][0]["status"], "待完成")
        self.assertIn("部分进度", info["notice"])
        self.assertIn("任务列表读取失败", info["notice"])

    def test_finished_poll_distinguishes_pending_partial_and_failure(self):
        class FakeApi:
            def get(self, path, callback, *, done=None):
                callback({"config": {}, "cached": {}})
                if done:
                    done()

        page = TaskPage(FakeApi(), "/netease-fans", "网易云")
        try:
            for summary, expected in (
                ({"ok": 0, "pending": 5}, "等待核验"),
                ({"ok": 4, "partial": 1}, "部分进度"),
                ({"fail": 1, "pending": 1}, "失败项"),
                ({"error": "读取失败", "pending": 1}, "执行失败"),
            ):
                with self.subTest(summary=summary):
                    page._was_running = True
                    page.logs_loaded({"done": True, "running": False, "summary": summary})
                    self.assertIn(expected, page.status.text())
                    self.assertFalse(page._was_running)
        finally:
            page.deleteLater()
            self.application.processEvents()


@unittest.skipUnless(shutil.which("node"), "Node.js is required for the offline web UI test")
class NeteaseWebResultTests(unittest.TestCase):
    def test_stale_completion_and_finished_run_status(self):
        script = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const html = fs.readFileSync(process.argv[1], 'utf8');
let source = html.match(/<script>([\s\S]*?)<\/script>/)[1];
source = source.slice(0, source.lastIndexOf('(async () => {'));
const elements = {};
const get = id => elements[id] || (elements[id] = {textContent:'',innerHTML:'',classList:{toggle(){}},style:{}});
let response = {};
const context = vm.createContext({location:{search:''},document:{getElementById:get,querySelectorAll(){return [];}},
  setTimeout(){},clearTimeout(){},setInterval(){},clearInterval(){},
  fetch:async()=>({json:async()=>response})});
vm.runInContext(source, context);
context.fixture = [{id:1,title:'发布笔记',current:2,total:2,status:'COMPLETED',verified:false}];
vm.runInContext('renderMissions(fixture)', context);
assert.ok(get('missionList').innerHTML.includes('待核验'));
assert.ok(!get('missionList').innerHTML.includes('badge ok'));
assert.equal(get('missionSummary').textContent, '0/1 已完成');
context.fixture[0].verified = true;
vm.runInContext('renderMissions(fixture)', context);
assert.equal(get('missionSummary').textContent, '1/1 已完成');
(async()=>{
  for(const [summary, expected] of [[{pending:5},'等待核验'],[{partial:1,ok:4},'部分完成'],
      [{fail:1,pending:1},'有失败项'],[{error:'读取失败'},'执行失败'],[{ok:5},'已结束']]){
    response={running:false,summary};
    vm.runInContext('running=true', context);
    await vm.runInContext('poll()', context);
    assert.equal(get('logStat').textContent, expected);
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result = subprocess.run(
            [shutil.which("node"), "-e", script, str(ROOT / "src/web_ui/modules/netease_fans/ui.html")],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
