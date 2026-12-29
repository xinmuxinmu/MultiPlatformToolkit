"""QQ settings regression tests without account files, network, or real tasks."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtCore import Qt, QTime
from PySide6.QtWidgets import QApplication, QCheckBox, QTimeEdit

from app.desktop.qq_selection import QQSelectionWidget
from app.desktop.task_components import TaskSettingsEditor, overview_data


def state(*, automatic=True):
    return {
        "music": {"auto_all_free": automatic, "medal_selected_ids": ["one"],
                  "medal_task_types": ["browse"], "schedule_enabled": False,
                  "schedule_time": "09:30", "card_draw_enable": False},
        "cached": {"medal": {"medals": [
            {"id": "one", "name": "选中歌手", "tasks": [
                {"type": "browse", "name": "浏览", "capability": "auto"},
                {"type": "newly_supported", "name": "新增免费项", "capability": "auto"},
                {"type": "manual", "name": "需客户端", "capability": "manual", "auto": True},
                {"type": "paid", "name": "消费项", "capability": "paid"},
            ]},
            {"id": "two", "name": "未选歌手", "tasks": []},
        ]}},
    }


class QQSettingsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widget = QQSelectionWidget()

    def tearDown(self):
        self.widget.deleteLater()
        self.application.processEvents()

    def task(self, typ):
        return next(self.widget.tasks.topLevelItem(i)
                    for i in range(self.widget.tasks.topLevelItemCount())
                    if self.widget.tasks.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole) == typ)

    def test_automatic_mode_uses_dynamic_types_and_preserves_artist_selection(self):
        current = state()
        self.widget.set_state(current)
        result = self.widget.update_config(current["music"])
        self.assertTrue(result["auto_all_free"])
        self.assertIsNone(result["medal_task_types"])
        self.assertEqual(result["medal_selected_ids"], ["one"])
        self.assertEqual(self.task("newly_supported").checkState(0), Qt.CheckState.Checked)
        self.assertFalse(self.widget.select_auto.isEnabled())
        self.assertFalse(self.task("browse").flags() & Qt.ItemFlag.ItemIsUserCheckable)
        self.assertEqual(current["music"]["medal_task_types"], ["browse"])

    def test_manual_capability_is_never_promoted_by_old_auto_flag(self):
        self.widget.set_state(state())
        self.assertEqual(self.task("manual").text(1), "需手动")
        self.assertEqual(self.task("manual").checkState(0), Qt.CheckState.Unchecked)
        self.assertFalse(self.task("paid").flags() & Qt.ItemFlag.ItemIsEnabled)

    def test_custom_mode_persists_explicit_empty_selection(self):
        current = state(automatic=False)
        self.widget.set_state(current)
        self.assertTrue(self.widget.tasks.isEnabled())
        self.assertTrue(self.task("browse").flags() & Qt.ItemFlag.ItemIsUserCheckable)
        self.assertEqual(self.task("browse").checkState(0), Qt.CheckState.Checked)
        self.assertEqual(self.task("newly_supported").checkState(0), Qt.CheckState.Unchecked)
        self.widget._check_all(self.widget.tasks, False)
        result = self.widget.update_config(current["music"])
        self.assertFalse(result["auto_all_free"])
        self.assertEqual(result["medal_task_types"], [])
        self.assertEqual(result["medal_selected_ids"], ["one"])

    def test_auto_toggle_and_polling_preserve_unsaved_artist_selection(self):
        current = state(automatic=False)
        self.widget.set_state(current)
        self.widget.medals.topLevelItem(0).setCheckState(0, Qt.CheckState.Unchecked)
        self.widget.auto_all_free.setChecked(True)
        self.assertEqual(self.task("newly_supported").checkState(0), Qt.CheckState.Checked)
        self.widget.set_state(state())
        result = self.widget.update_config(current["music"])
        self.assertEqual(result["medal_selected_ids"], [])
        self.assertTrue(result["auto_all_free"])
        self.assertIsNone(result["medal_task_types"])

    def test_schedule_controls_round_trip_and_do_not_expose_secrets(self):
        editor = TaskSettingsEditor("/qq")
        config = {**state()["music"], "cookie": "offline-secret", "sign_enable": True}
        config["moneytree_enable"] = True
        config["schedule_followup"] = True
        config["http_only"] = True
        editor.set_config(config)
        enabled = editor.findChild(QCheckBox, "config_schedule_enabled")
        at = editor.findChild(QTimeEdit, "config_schedule_time")
        self.assertIsNotNone(enabled)
        self.assertIsNotNone(at)
        draw = editor.findChild(QCheckBox, "config_card_draw_enable")
        self.assertIsNotNone(draw)
        self.assertFalse(draw.isChecked())
        self.assertIn("1 次", draw.toolTip())
        moneytree = editor.findChild(QCheckBox, "config_moneytree_enable")
        self.assertIsNotNone(moneytree)
        self.assertTrue(moneytree.isChecked())
        http_only = editor.findChild(QCheckBox, "config_http_only")
        self.assertIsNotNone(http_only)
        self.assertTrue(http_only.isChecked())
        followup = editor.findChild(QCheckBox, "config_schedule_followup")
        self.assertTrue(followup.isChecked())
        followup.setChecked(False)
        enabled.setChecked(True)
        at.setTime(QTime(7, 5))
        result = editor.value()
        self.assertTrue(result["schedule_enabled"])
        self.assertFalse(result["schedule_followup"])
        self.assertIs(result["http_only"], True)
        self.assertEqual(result["schedule_time"], "07:05")
        self.assertEqual(result["cookie"], "offline-secret")
        self.assertEqual(result["medal_selected_ids"], ["one"])
        self.assertNotIn("offline-secret", str(overview_data("/qq", {"music": result})))
        editor.deleteLater()

    def test_overview_shows_moneytree_outcome_without_counting_it_as_a_medal_task(self):
        state_data = {"music": {"cookie": "offline-secret"}}
        summary = {"moneytree": {"state": "claimed", "verified": True,
                                   "readback": {"inventory_delta": 100}}}
        info = overview_data("/qq", state_data, summary)
        row = next(item for item in info["tasks"] if item["name"] == "摇钱树普通免费签到")
        self.assertEqual(row["status"], "已完成")
        self.assertEqual(row["reason"], "已核实水滴 +100")
        self.assertEqual(info["metrics"][1][0], "勋章任务")
        self.assertNotIn("offline-secret", str(info))

    def test_only_selected_progress_counts_and_game_rounds_cannot_override_medal_status(self):
        data = {"music": {"medal_selected_ids": [1]}, "cached": {
            "moneytree": {"state": "claimed", "verified": True,
                          "readback": {"unit": "coin", "inventory_delta": 100}},
            "medal": {"medals": [
                {"id": "1", "name": "所选", "signed": True, "tasks": [
                    {"name": "翻卡", "finish": 6, "need": 6, "done": False},
                    {"name": "听歌", "done": False, "run_status": "failed"}]},
                {"id": "2", "name": "其他", "tasks": [{"done": True}]}]}}}
        result = overview_data("/qq", data)
        self.assertEqual(result["metrics"][:2], [("所选勋章签到", "1/1"), ("勋章任务", "0/2")])
        self.assertEqual(result["tasks"][1]["reason"], "已核实金币 +100")
        self.assertEqual([t["status"] for t in result["tasks"][2]["children"]], ["待完成", "处理失败"])
        data["scheduler"] = {"progress": {"done": 1, "total": 2}}
        self.assertEqual(overview_data("/qq", data)["metrics"][1], ("复核后勋章任务", "1/2"))

    def test_extra_free_tasks_are_visible_without_inflating_medal_progress(self):
        pending = {"total": 3, "extra": [{"name": "广告额外次数", "type": "second_click_ads_singer",
                   "finish": 0, "need": 1, "client_required": True, "verified": True}]}
        data = {"music": {"medal_selected_ids": ["one"]}, "cached": {"medal": {"medals": [
            {"id": "one", "name": "所选", "tasks": [{"done": False}, {"done": True}],
             "free_pending": pending},
            {"id": "two", "tasks": [], "unselected": True,
             "free_pending": {"total": 100, "extra": [{"name": "unselected-extra-task"}]}},
            {"id": "three", "tasks": [],
             "free_pending": {"total": 100, "extra": [{"name": "not-in-selection-extra-task"}]}}]}}}
        result = overview_data("/qq", data)
        self.assertIn(("勋章任务", "1/2"), result["metrics"])
        self.assertIn(("免费待办", "3"), result["metrics"])
        extra = result["tasks"][2]["children"][-1]
        self.assertEqual(extra["name"], "额外免费任务 · 广告额外次数")
        self.assertEqual(extra["status"], "客户端流程待接入")
        self.assertNotIn("unselected-extra-task", str(result))
        self.assertNotIn("not-in-selection-extra-task", str(result))


@unittest.skipUnless(shutil.which("node"), "Node.js is required for the offline web UI test")
class QQWebUiTests(unittest.TestCase):
    def test_browser_selection_and_failed_save_block_execution(self):
        # Execute the page's actual JS with a small DOM/fetch substitute. No server is started.
        script = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const html = fs.readFileSync(process.argv[1], 'utf8');
let source = html.match(/<script>([\s\S]*?)<\/script>/)[1];
source = source.slice(0, source.lastIndexOf('(async () => {'));
class Element {
  constructor(){this.checked=false;this.value='';this.disabled=false;this.style={};this.checks=[];
    this.classList={add(){},toggle(){},remove(){}};this.valid=true;}
  set innerHTML(value){this.html=value;this.checks=[...value.matchAll(/<input\b([^>]*)>/g)].map(m=>{
    const attrs=m[1];return {value:(attrs.match(/value="([^"]*)"/)||[])[1],checked:/\schecked(?:\s|$)/.test(attrs),
      disabled:/\sdisabled(?:\s|$)/.test(attrs),dataset:{auto:(attrs.match(/data-auto="([^"]*)"/)||[])[1]}};});}
  get innerHTML(){return this.html||'';}
  querySelectorAll(selector){return this.checks.filter(x=>!selector.includes(':not(:disabled)')||!x.disabled);}
  checkValidity(){return this.valid;}
}
const elements={};const get=id=>elements[id]||(elements[id]=new Element());
const requests=[],timers=[];let rejectSave=false;
const context=vm.createContext({location:{search:'',hash:''},document:{body:get('body'),visibilityState:'visible',
  getElementById:get,querySelectorAll(selector){const m=selector.match(/^#(\w+)/);return m?get(m[1]).querySelectorAll(selector):[];}},
  setTimeout(callback){timers.push(callback);return timers.length;},clearTimeout(){},setInterval(){return 1;},clearInterval(){},
  fetch:async(url,options)=>{requests.push({url,options});return {ok:!rejectSave,json:async()=>rejectSave?{ok:false,error:'配置未保存'}:{ok:true}};}});
context.window=context;
vm.runInContext(source,context);
context.fixture={music:{auto_all_free:true,medal_task_types:['browse'],medal_selected_ids:['one'],schedule_time:'09:30',moneytree_enable:true,miner_browser_enable:true},
  cached:{moneytree:{state:'claimed',verified:true,readback:{unit:'coin',inventory_delta:100}},
    medal:{medals:[{id:'one',name:'选择的歌手',signed:true,task_total:5,task_done:1,tasks:[
    {type:'browse',name:'浏览',capability:'auto'},
    {type:'newly_supported',name:'新增任务',capability:'auto',run_status:'failed'},
    {type:'manual',name:'客户端任务',capability:'manual',auto:true},
    {type:'mp_reward_light',name:'广告助力',capability:'manual',auto:false,need:1,finish:0,client_required:true,
      url:'https://y.qq.com/tmead/promotion/h5/fans-medal'},
    {type:'paid',name:'消费',capability:'paid'}],free_pending:{total:3,extra:[
      {name:'<广告二次激励>',type:'second_click_ads_singer',finish:0,need:1,client_required:true,verified:true,reason:'免费广告 & 待接入'}]}},
    {id:'two',name:'未选歌手',task_total:15,task_done:5,tasks:[]}]}}};
(async()=>{
  vm.runInContext('state=fixture;fillForm();paintState();',context);
  assert.ok(get('missionList').innerHTML.includes('已签到 1/1 枚 · 任务 1/5'));
  vm.runInContext('state.scheduler={progress:{done:2,total:5}};renderMissions(state.cached)',context);
  assert.ok(get('missionList').innerHTML.includes('任务 2/5'));
  assert.ok(get('medalBody').innerHTML.includes('处理失败'));
  assert.ok(get('moneytreeResult').textContent.includes('金币 +100'));
  assert.ok(get('medalBody').innerHTML.includes('免费待办 3 项'));
  assert.ok(get('medalBody').innerHTML.includes('额外免费待办（1 项，不计入勋章总数）'));
  assert.ok(get('medalBody').innerHTML.includes('&lt;广告二次激励&gt;'));
  assert.ok(get('medalBody').innerHTML.includes('客户端流程待接入'));
  assert.equal(get('http_only').checked,true);
  assert.equal(get('miner_browser_enable').disabled,true);
  get('http_only').checked=false;get('http_only').onchange();
  assert.equal(get('miner_browser_enable').disabled,false);
  get('http_only').checked=true;get('http_only').onchange();
  assert.equal(get('taskPick').checks.find(x=>x.value==='newly_supported').checked,true);
  assert.equal(get('taskPick').checks.find(x=>x.value==='manual').checked,false);
  assert.equal(await vm.runInContext('saveAll(true,false)',context),true);
  let saved=JSON.parse(requests.at(-1).options.body).music;
  assert.equal(saved.auto_all_free,true);assert.equal(saved.medal_task_types,null);
  assert.equal(Object.hasOwn(saved,'cookie'),false);
  assert.equal(saved.card_draw_enable,false);
  assert.equal(saved.farm_rewards_enable,true);assert.equal(saved.farm_harvest_enable,false);
  assert.equal(saved.moneytree_enable,true);
  assert.equal(saved.http_only,true);assert.equal(saved.miner_browser_enable,true);
  assert.equal(saved.schedule_followup,true);
  get('schedule_enabled').checked=true;get('schedule_followup').checked=false;
  assert.equal(await vm.runInContext('saveAll(true,false)',context),true);
  saved=JSON.parse(requests.at(-1).options.body).music;
  assert.equal(saved.schedule_followup,false);
  vm.runInContext('renderSchedule({active:true,enabled:true,time:"09:30",message:"下次复核 10:02"})',context);
  assert.ok(get('scheduleOverview').textContent.includes('下次复核 10:02'));
  get('schedule_time').value='08:50';
  await vm.runInContext('refreshSchedule()',context);
  assert.equal(requests.at(-1).url,'/qq/api/schedule');
  assert.equal(get('schedule_time').value,'08:50');
  get('music_cookie').value='synthetic-login';
  assert.equal(await vm.runInContext('saveAll(true,false)',context),true);
  assert.equal(JSON.parse(requests.at(-1).options.body).music.cookie,'synthetic-login');
  assert.deepEqual(saved.medal_selected_ids,['one']);
  vm.runInContext('setAutoTaskPicks()',context);
  assert.equal(await vm.runInContext('saveAll(true,false)',context),true);
  saved=JSON.parse(requests.at(-1).options.body).music;
  assert.equal(saved.auto_all_free,false);assert.deepEqual(saved.medal_task_types,['browse','newly_supported']);
  const before=requests.length;get('schedule_time').valid=false;
  await vm.runInContext('run()',context);assert.equal(requests.length,before);
  assert.match(get('medalBody').innerHTML,/data-refresh-on-return="1"/);
  const timerCount=timers.length;
  get('medalBody').onclick({target:{closest(selector){
    assert.equal(selector,'a[data-refresh-on-return="1"]');return {};}}});
  context.window.onblur();context.document.visibilityState='hidden';context.document.onvisibilitychange();
  context.document.visibilityState='visible';context.document.onvisibilitychange();
  assert.equal(timers.length,timerCount+1);
  await timers.at(-1)();
  assert.equal(requests.slice(before).some(x=>x.url==='/qq/api/refresh'&&x.options.method==='POST'),true);
  assert.equal(requests.slice(before).some(x=>x.url==='/qq/api/save'),false);
  const beforeFailedSave=requests.length;
  get('schedule_time').valid=true;rejectSave=true;
  await vm.runInContext('run()',context);assert.equal(requests.length,beforeFailedSave+1);
  assert.equal(requests.at(-1).url,'/qq/api/save');
  console.log('web UI mode, artist, capability and failed-save checks passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result = subprocess.run(
            [shutil.which("node"), "-e", script, str(ROOT / "src/web_ui/modules/qq_tasks/ui.html")],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
