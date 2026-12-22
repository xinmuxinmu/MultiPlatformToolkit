"""Exercise the real web script without network or account credentials."""
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class XingchiWebCredentialTests(unittest.TestCase):
    def test_rotated_credentials_reach_next_save_without_overwriting_user_edits(self):
        node = shutil.which("node")
        bundled = ROOT / ".venv/Lib/site-packages/playwright/driver/node.exe"
        if not node and bundled.exists():
            node = str(bundled)
        if not node:
            self.skipTest("Node.js is needed to exercise the web script")
        script = r'''
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const html = fs.readFileSync("src/web_ui/modules/ai_checkin/ui.html", "utf8");
const source = html.match(/<script>\s*([\s\S]*?)<\/script>/)[1];
const elements = new Map(), credentials = new Map(), requests = [], accountControls = [];
function controls(selector) {return accountControls.filter(item=>selector === "["+item.attribute+"]");}
function element(id = "") {
  if (!elements.has(id)) elements.set(id, {
    value: id === "schedTime" ? "10:20" : "", checked: true,
    classList: {add() {}}, addEventListener() {}, querySelectorAll(selector) {return controls(selector);},
    appendChild() {}, remove() {}, scrollIntoView() {},
    querySelector(selector){return selector === ".badge" ? {className:"",textContent:""} : null;}
  });
  return elements.get(id);
}
Object.defineProperty(element("cards"), "innerHTML", {set(markup) {
  this.markup = markup;
  credentials.clear();
  for (const match of markup.matchAll(/data-cred="([^"]+)" value="([^"]*)"/g)) {
    const key = match[1];
    credentials.set(key, {value:match[2], getAttribute() {return key;}});
  }
}});
Object.defineProperty(element("xingchiAccounts"), "innerHTML", {set(markup) {
  this.markup = markup;
  accountControls.length = 0;
  for (const match of markup.matchAll(/(data-xingchi-enabled|data-xingchi-remove)="([^"]+)"/g)) {
    accountControls.push({attribute:match[1],id:match[2],disabled:false,
      addEventListener(){},getAttribute(){return this.id;}});
  }
}});
let config = {platforms:{xingchi:true}, schedule:{enabled:true,time:"10:20"},
  xingchi_token:"initial-auth", xingchi_refresh_token:"initial-refresh"};
let saveOk = true, accountOk = true, running = false;
let importOk = true;
let logData = {running:false,done:false,logs:[]};
let accounts = [], login = {stage:"idle",msg:""}, cancelStage = "cancelled", heldStatus = null, resolveStatus = null;
const timers = new Map();
let nextTimer = 0;
const context = {
  document: {getElementById:element, body:{classList:{add(){}},appendChild(){}},
    createElement(){return element("toast");},
    querySelector(selector){
      const match = selector.match(/^\[data-cred="([^"]+)"\]$/);
      if (selector.startsWith('[data-pid="')) return element("platform-card");
      return match ? credentials.get(match[1]) : null;
    },
    querySelectorAll(selector){
      if (selector === "[data-cred]") return [...credentials.values()];
      if (selector === "[data-toggle]") return [{checked:true,getAttribute(){return "xingchi";}}];
      return controls(selector);
    }
  },
  location:{search:""},
  setTimeout(callback,delay){const id=++nextTimer;timers.set(id,{callback,delay});return id;},
  clearTimeout(id){timers.delete(id);},
  fetch:async (url, options = {}) => {
    const body = options.body && JSON.parse(options.body);
    requests.push({url,body,method:options.method||"GET"});
    let data;
    if (url.endsWith("/save")) {
      if (saveOk) config = {...config,...structuredClone(body)};
      data = {ok:saveOk,error:"save rejected"};
    } else if (url.endsWith("/state")) {
      data = {config:structuredClone(config),state:{},running,xingchi_accounts:structuredClone(accounts),xingchi_login:structuredClone(login),
        platforms:[{id:"xingchi",name:"星驰API公益站",cred:"xingchi"}]};
    } else if (url.endsWith("/xingchi-import")) {
      login = importOk ? {stage:"verifying",msg:"正在核实导入的星驰登录状态…"} : {stage:"error",msg:"登录态无效"};
      data = {ok:importOk,...login};
    } else if (url.includes("/xingchi-accounts/")) {
      const id = decodeURIComponent(url.split("/").at(-1));
      if (accountOk) accounts = options.method === "DELETE" ? accounts.filter(account=>account.id!==id) :
        accounts.map(account=>account.id===id ? {...account,enabled:body.enabled} : account);
      data = {ok:accountOk,xingchi_accounts:structuredClone(accounts)};
    } else if (url.endsWith("/xingchi-login/status")) {
      if (heldStatus) {
        const promise = heldStatus;
        heldStatus = null;
        return promise;
      }
      data = structuredClone(login);
    } else if (url.endsWith("/xingchi-login/cancel")) {
      login = {stage:cancelStage,msg:cancelStage==="verifying" ? "正在关闭登录窗口，请稍候…" : "已取消星驰登录"};
      data = structuredClone(login);
    } else if (url.endsWith("/xingchi-login")) {
      login = {stage:"waiting",msg:"请在官方页面登录"};
      data = {ok:true,...login};
    } else if (url.endsWith("/run")) data = {ok:true};
    else data = structuredClone(logData);
    return {json:async()=>data};
  }
};
vm.createContext(context);
vm.runInContext(source.replace(/  load\(\);\s*\}\)\(\);\s*$/,
  "  globalThis.webTest = {load, refreshState, save, run, poll, state, changeXingchiAccount, startXingchiLogin, startXingchiImport, pollXingchiLogin, cancelXingchiLogin, setBusy};\n})();"), context);
async function flush(){for(let i=0;i<20;i++) await Promise.resolve();}
(async()=>{
  await context.webTest.load();
  assert.match(element("cards").markup,/type="password"[^>]*data-cred="xingchi_token"/);
  assert.equal(credentials.has("qoder_token"),false);

  config.xingchi_token = "rotated-auth";
  config.xingchi_refresh_token = "rotated-refresh";
  await context.webTest.refreshState();
  assert.equal(credentials.get("xingchi_token").value,"rotated-auth");
  assert.equal(credentials.get("xingchi_refresh_token").value,"rotated-refresh");
  assert.equal(context.webTest.state.config.xingchi_token,"rotated-auth");
  requests.length = 0;
  await context.webTest.save();
  assert.equal(Object.hasOwn(requests[0].body,"xingchi_token"),false);
  assert.equal(Object.hasOwn(requests[0].body,"xingchi_refresh_token"),false);
  assert.equal(config.xingchi_token,"rotated-auth");
  assert.equal(config.xingchi_refresh_token,"rotated-refresh");

  credentials.get("xingchi_token").value = "user-edited-auth";
  config.xingchi_token = "second-rotation-auth";
  config.xingchi_refresh_token = "second-rotation-refresh";
  await context.webTest.refreshState();
  assert.equal(credentials.get("xingchi_token").value,"user-edited-auth");
  assert.equal(credentials.get("xingchi_refresh_token").value,"second-rotation-refresh");
  assert.equal(context.webTest.state.config.xingchi_token,"second-rotation-auth");
  requests.length = 0;
  await context.webTest.save();
  assert.equal(requests[0].body.xingchi_token,"user-edited-auth");
  assert.equal(Object.hasOwn(requests[0].body,"xingchi_refresh_token"),false);
  assert.equal(config.xingchi_refresh_token,"second-rotation-refresh");

  config.xingchi_token = "background-auth";
  config.xingchi_refresh_token = "background-refresh";
  element("schedTime").value = "11:20";
  requests.length = 0;
  await context.webTest.save();
  assert.equal(requests[0].body.schedule.time,"11:20");
  assert.equal(Object.hasOwn(requests[0].body,"xingchi_token"),false);
  assert.equal(Object.hasOwn(requests[0].body,"xingchi_refresh_token"),false);
  assert.equal(config.xingchi_token,"background-auth");
  assert.equal(config.xingchi_refresh_token,"background-refresh");
  assert.equal(credentials.get("xingchi_token").value,"background-auth");

  credentials.get("xingchi_refresh_token").value = " ";
  requests.length = 0;
  await context.webTest.save();
  assert.equal(requests[0].body.xingchi_refresh_token,"");
  assert.equal(config.xingchi_refresh_token,"");

  requests.length = 0;
  await context.webTest.run(["xingchi"],true); await flush();
  assert.deepEqual(requests.map(item=>item.url),["/ai-checkin/api/save",
    "/ai-checkin/api/state","/ai-checkin/api/run","/ai-checkin/api/logs?since=0"]);
  assert.equal(requests[2].body.dry,true);
  context.webTest.setBusy(false);
  saveOk = false; requests.length = 0;
  await context.webTest.run(["xingchi"],false); await flush();
  assert.deepEqual(requests.map(item=>item.url),["/ai-checkin/api/save"]);

  saveOk = true;
  accounts = [{id:"account/one",name:'账号 <script>alert(1)</script>',enabled:true,status:"already",message:"已领取 <300>",at:"2026-12-01 10:20",token:"must-not-show"},
              {id:"second",name:"账号二",enabled:true,status:"failed",message:"需要重新登录",at:"2026-12-01 10:20"}];
  await context.webTest.refreshState();
  assert.match(element("cards").markup,/常用浏览器登录/);
  assert.match(element("cards").markup,/独立窗口登录/);
  assert.equal(element("cards").markup.includes('href="https://api.xingchiapi.com/login?redirect=/dashboard"'),true);
  assert.match(element("cards").markup,/type="password"[^>]*autocomplete="off"[^>]*placeholder="auth_token/);
  assert.match(element("cards").markup,/未添加账号时使用；添加账号后以账号列表为准/);
  assert.match(element("xingchiAccounts").markup,/账号 &lt;script&gt;/);
  assert.match(element("xingchiAccounts").markup,/今日已签/);
  assert.match(element("xingchiAccounts").markup,/已领取 &lt;300&gt;/);
  assert.equal(element("xingchiAccounts").markup.includes("must-not-show"),false);
  assert.equal(Object.hasOwn(context.webTest.state.xingchi_accounts[0],"token"),false);
  credentials.get("xingchi_token").value = "unsaved-manual-auth";
  element("schedTime").value = "08:25";
  requests.length = 0;
  await context.webTest.changeXingchiAccount("account/one",false);
  assert.equal(requests[0].url,"/ai-checkin/api/xingchi-accounts/account%2Fone");
  assert.equal(requests[0].method,"POST");
  assert.deepEqual(requests[0].body,{enabled:false});
  assert.equal(context.webTest.state.xingchi_accounts[0].enabled,false);
  await context.webTest.changeXingchiAccount("second");
  assert.equal(requests[1].method,"DELETE");
  assert.equal(context.webTest.state.xingchi_accounts.length,1);
  assert.equal(element("schedTime").value,"08:25");
  assert.equal(credentials.get("xingchi_token").value,"unsaved-manual-auth");
  assert.equal(requests.some(item=>item.url.endsWith("/save")),false);

  accountOk = false;
  await context.webTest.changeXingchiAccount("account/one",true);
  assert.equal(context.webTest.state.xingchi_accounts[0].enabled,false);
  assert.equal(accountControls.every(item=>!item.disabled),true);
  accountOk = true;
  context.webTest.setBusy(true);
  assert.equal(accountControls.every(item=>item.disabled),true);
  const count = requests.length;
  await context.webTest.changeXingchiAccount("account/one",true);
  await context.webTest.startXingchiLogin();
  assert.equal(requests.length,count);
  context.webTest.setBusy(false);

  requests.length = 0;
  await context.webTest.startXingchiLogin();
  assert.equal(requests[0].url,"/ai-checkin/api/xingchi-login");
  assert.equal(accountControls.every(item=>item.disabled),true);
  await context.webTest.changeXingchiAccount("account/one",true);
  assert.equal(requests.length,1);
  accounts.push({id:"third",name:"新账号",enabled:true});
  config.xingchi_token = "background-rotated-fallback";
  login = {stage:"success",msg:"星驰账号已添加"};
  await context.webTest.pollXingchiLogin();
  assert.equal(context.webTest.state.xingchi_accounts.length,2);
  assert.equal(credentials.get("xingchi_token").value,"unsaved-manual-auth");
  assert.equal(element("schedTime").value,"08:25");
  assert.equal(accountControls.every(item=>!item.disabled),true);

  await context.webTest.startXingchiLogin();
  heldStatus = new Promise(resolve=>{resolveStatus=resolve;});
  const stalePoll = context.webTest.pollXingchiLogin();
  await flush();
  await context.webTest.cancelXingchiLogin();
  assert.equal(context.webTest.state.login.stage,"cancelled");
  await context.webTest.startXingchiLogin();
  resolveStatus({json:async()=>({stage:"success",msg:"stale-success"})});
  await stalePoll;
  assert.equal(context.webTest.state.login.stage,"waiting");
  assert.equal(element("xingchiLoginStatus").textContent,"请在官方页面登录");
  assert.equal(credentials.get("xingchi_token").value,"unsaved-manual-auth");
  await context.webTest.cancelXingchiLogin();

  running = true; logData = {running:true,done:false,logs:[]};
  requests.length = 0;
  await context.webTest.load(); await flush();
  assert.equal(requests.some(item=>item.url.startsWith("/ai-checkin/api/logs?")),true);
  assert.equal(context.webTest.state.taskBusy,true);
  assert.equal(element("btnAll").disabled,true);
  assert.equal(accountControls.every(item=>item.disabled),true);

  running = false; logData = {running:false,done:true,logs:[]};
  context.webTest.poll(); await flush();
  assert.equal(context.webTest.state.taskBusy,false);
  assert.equal(element("btnAll").disabled,false);
  assert.equal(accountControls.every(item=>!item.disabled),true);

  login = {stage:"waiting",msg:"请在官方页面登录"};
  await context.webTest.load();
  context.webTest.poll(); await flush();
  assert.equal(context.webTest.state.taskBusy,false);
  assert.equal(context.webTest.state.login.stage,"waiting");
  assert.equal(element("btnAll").disabled,true);
  assert.equal(accountControls.every(item=>item.disabled),true);
  await context.webTest.cancelXingchiLogin();

  await context.webTest.startXingchiLogin();
  cancelStage = "verifying";
  await context.webTest.cancelXingchiLogin();
  assert.equal(context.webTest.state.login.stage,"verifying");
  assert.equal(element("btnAll").disabled,true);
  const cleanupPoll = timers.get(context.webTest.state.loginTimer);
  assert.equal(cleanupPoll?.delay,1200);
  login = {stage:"cancelled",msg:"已取消星驰登录"};
  cleanupPoll.callback(); await flush();
  assert.equal(context.webTest.state.login.stage,"cancelled");
  assert.equal(element("btnAll").disabled,false);

  credentials.get("xingchi_token").value = "keep-draft-manual";
  element("schedTime").value = "07:55";
  requests.length = 0;
  element("xingchiImportToken").value = "";
  await context.webTest.startXingchiImport();
  assert.equal(requests.length,0);
  element("xingchiImportToken").value = "private-import-access";
  element("xingchiImportRefresh").value = "private-import-refresh";
  context.webTest.setBusy(true);
  await context.webTest.startXingchiImport();
  assert.equal(requests.length,0);
  assert.equal(element("xingchiImportToken").disabled,true);
  context.webTest.setBusy(false);
  await context.webTest.startXingchiImport();
  assert.equal(requests[0].url,"/ai-checkin/api/xingchi-import");
  assert.deepEqual(requests[0].body,{auth_token:"private-import-access",refresh_token:"private-import-refresh"});
  assert.equal(context.webTest.state.login.stage,"verifying");
  assert.equal(element("xingchiImportToken").value,"");
  assert.equal(element("xingchiImportRefresh").value,"");
  assert.equal(JSON.stringify(context.webTest.state).includes("private-import-access"),false);
  assert.equal(element("btnAll").disabled,true);
  assert.equal(requests.some(item=>item.url.endsWith("/save")),false);
  const importRequestCount = requests.length;
  element("xingchiImportToken").value = "another-import";
  await context.webTest.startXingchiImport();
  assert.equal(requests.length,importRequestCount);
  accounts.push({id:"imported",name:"导入的账号",enabled:true});
  login = {stage:"success",msg:"导入成功"};
  await context.webTest.pollXingchiLogin();
  assert.equal(context.webTest.state.xingchi_accounts.some(account=>account.id==="imported"),true);
  assert.equal(credentials.get("xingchi_token").value,"keep-draft-manual");
  assert.equal(element("schedTime").value,"07:55");
  assert.equal(element("btnAll").disabled,false);

  importOk = false;
  element("xingchiImportToken").value = "expired-import-access";
  await context.webTest.startXingchiImport();
  assert.equal(context.webTest.state.login.stage,"error");
  assert.equal(element("btnAll").disabled,false);
  assert.equal(element("xingchiImportToken").value,"");
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result = subprocess.run([node, "-"], input=script, cwd=ROOT,
                                capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
