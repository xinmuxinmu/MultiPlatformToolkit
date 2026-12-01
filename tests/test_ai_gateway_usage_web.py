"""Exercise usage dashboard rendering, pricing, and refresh races without HTTP."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

from test_ai_gateway_web_ui import HARNESS, PAGE, PageIds


SCRIPT = PAGE.with_name("usage.js")
BOOTSTRAP = r'''
function counts(extra={}) {return {requests:1,successful_requests:1,failed_requests:0,cancelled_requests:0,
  input_tokens:1000,output_tokens:100,total_tokens:1100,cache_read_tokens:600,cache_creation_tokens:100,
  reasoning_tokens:20,measured_requests:1,estimated_requests:0,unknown_requests:0,cost_usd:null,
  priced_requests:0,unpriced_requests:1,avg_duration_ms:2300,cache_hit_rate:0.6,...extra};}
let usageMode='ok',usagePending=[],priceModels=[],priceWrites=[],priceMode='ok';
const usageFixture={timezone:'Asia/Shanghai',days:7,granularity:'day',today:counts(),lifetime:counts(),period:counts(),
  rpm:1,tpm:1100,by_provider:[{provider:'kimi',...counts()}],
  by_model:[{provider:'kimi',model:'kimi/<img src=x onerror=boom>',...counts()}],
  trend:[{bucket:'2026-11-30',...counts({requests:0,total_tokens:0})},{bucket:'2026-12-01',...counts()}],
  recent:[{id:'test',started_at:'2026-12-01T12:00:00+08:00',provider:'kimi',model:'kimi/<script>boom</script>',
    account_id:'test',status:'success',usage_source:'upstream',duration_ms:2300,...counts()}]};
ids.usageDays.value='7';ids.usageGranularity.value='day';
vm.runInContext('const state = '+JSON.stringify(stateFixture),context);
'''
FETCH = r'''
    if(url.includes('/usage?')){
      if(usageMode==='pending')return await new Promise(resolve=>usagePending.push(resolve));
      if(usageMode==='error')return {ok:false,json:async()=>({error:{message:'secret-upstream-error'}})};
      const result=structuredClone(usageFixture);
      if(usageMode==='empty'){
        result.by_provider=[];result.by_model=[];result.recent=[];result.trend=[];
        for(const key of ['today','lifetime','period'])result[key]=counts({requests:0,measured_requests:0});
      }
      return {ok:true,json:async()=>result};
    }
    if(url.endsWith('/usage/pricing')){
      if(priceMode==='error')return {ok:false,json:async()=>({})};
      if(options.method==='PUT'){
        const body=JSON.parse(options.body);priceWrites.push(body);
        priceModels=priceModels.filter(row=>row.model!==body.model);priceModels.push(body);
      }
      return {ok:true,json:async()=>({currency:'USD',unit:'per_million_tokens',models:structuredClone(priceModels)})};
    }
'''


class UsageWebStaticTests(unittest.TestCase):
    def test_dashboard_targets_are_unique_and_render_labels_as_text(self):
        source = PAGE.read_text(encoding="utf-8")
        parser = PageIds()
        parser.feed(source)
        self.assertEqual(len(parser.ids), len(set(parser.ids)))
        for target in ("usageMetrics", "usageChart", "usageProviders", "usageModels", "usageRecent",
                       "usagePriceForm", "usageDays", "usageGranularity"):
            self.assertIn(target, parser.ids)
        script = SCRIPT.read_text(encoding="utf-8")
        self.assertNotRegex(script, r"\.(?:innerHTML|outerHTML)\s*=|insertAdjacentHTML")
        self.assertNotIn("https://cdn", source + script)
        self.assertIn("/ai-gateway/usage.js", source)


@unittest.skipUnless(shutil.which("node"), "Node.js is required for offline web UI checks")
class UsageWebJsTests(unittest.TestCase):
    def run_js(self, checks):
        harness = HARNESS.replace(
            "const source=html.match(/<script>([\\s\\S]*?)<\\/script>/)[1];",
            "const source=fs.readFileSync(process.argv[2],'utf8');")
        harness = harness.replace(
            "document:{getElementById:get,createElement:tag=>new Element(tag),body:new Element('body')}",
            "document:{getElementById:get,createElement:tag=>new Element(tag),"
            "createElementNS:(_,tag)=>new Element(tag),addEventListener(){},hidden:false,body:new Element('body')}")
        harness = harness.replace("throw new Error('unexpected request '+url);", FETCH + "throw new Error('unexpected request '+url);")
        harness = harness.replace("vm.runInContext(source,context);", BOOTSTRAP + "\nvm.runInContext(source,context);")
        script = harness + "\n(async()=>{await settle();\n" + checks + r'''
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result = subprocess.run([shutil.which("node"), "-e", script, str(PAGE), str(SCRIPT)],
                                capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_auto_load_shows_usage_cache_trend_and_safe_remote_names(self):
        self.run_js(r'''
assert.equal(requests.filter(row=>row.url.includes('/usage?')).length,1);
assert.equal(get('usageMetrics').children.length,8);
assert.match(texts(get('usageMetrics')),/今日 Token/);
assert.match(texts(get('usageMetrics')),/1,100 TPM/);
assert.match(texts(get('usageMetrics')),/60.0%/);
assert.match(texts(get('usageCoverage')),/已包含在输出/);
assert.match(texts(get('usageProviders')),/Kimi/);
assert.match(texts(get('usageModels')),/<img src=x onerror=boom>/);
assert.match(texts(get('usageRecent')),/<script>boom<\/script>/);
assert.match(texts(get('usageRecent')),/上游用量/);
assert.equal(get('usageChart').children[0].tagName,'SVG');
assert.equal(get('usageLegend').children.length,5);
assert.equal(get('usageMetrics').attributes['aria-busy'],'false');
assert(!requests.some(row=>/chat|\/key/.test(row.url)));
''')

    def test_unknown_and_estimated_calls_are_distinct_and_null_cost_is_not_zero(self):
        self.run_js(r'''
usageFixture.recent[0].usage_source='unknown';usageFixture.recent[0].status='failed';
await get('usageRefresh').onclick();
assert.match(texts(get('usageRecent')),/未返回用量/);
assert.match(texts(get('usageRecent')),/失败/);
assert.equal(get('usageRecent').children[0].children[3].textContent,'—');
assert.equal(get('usageRecent').children[0].children.at(-1).textContent,'—');
usageFixture.recent[0].usage_source='estimated';await get('usageRefresh').onclick();
assert.match(texts(get('usageRecent')),/本地粗估/);
usageMode='empty';await get('usageRefresh').onclick();
assert.match(get('usageStatus').textContent,/暂无调用记录/);
assert.match(texts(get('usageChart')),/暂无调用记录/);
assert.match(texts(get('usageRecent')),/暂无调用记录/);
''')

    def test_range_refresh_stale_responses_and_failure_keep_last_result_labeled(self):
        self.run_js(r'''
usageMode='pending';get('usageDays').value='30';const old=get('usageDays').onchange();
await settle();assert(requests.at(-2).url.includes('days=30'));
usageMode='ok';get('usageDays').value='1';get('usageGranularity').value='hour';
usageFixture.period.total_tokens=7777;await get('usageGranularity').onchange();
const latest=texts(get('usageMetrics'));
assert(requests.some(row=>row.url.includes('days=1&granularity=hour')));
usagePending.shift()({ok:true,json:async()=>({...usageFixture,period:counts({total_tokens:99})})});await old;
assert.equal(texts(get('usageMetrics')),latest);
usageMode='error';await get('usageRefresh').onclick();
assert.match(get('usageStatus').textContent,/读取失败.*上次结果/);
assert(!get('usageStatus').textContent.includes('secret-upstream-error'));
assert.equal(texts(get('usageMetrics')),latest);
''')

    def test_pricing_zero_blank_validation_and_draft_survives_refresh(self):
        self.run_js(r'''
const event={preventDefault(){}};
get('usagePriceModel').value='bare-model';await get('usagePriceForm').onsubmit(event);
assert.equal(priceWrites.length,0);assert.match(get('usagePriceStatus').textContent,/完整模型 ID/);
get('usagePriceModel').value='kimi/alpha';get('usagePriceInput').value='-1';await get('usagePriceForm').onsubmit(event);
assert.equal(priceWrites.length,0);
get('usagePriceInput').value='2.5';get('usagePriceOutput').value='0';get('usagePriceInput').oninput();
await get('usageRefresh').onclick();assert.equal(get('usagePriceInput').value,'2.5');
await get('usagePriceForm').onsubmit(event);
assert.deepEqual(priceWrites[0],{model:'kimi/alpha',input:2.5,output:0,cache_read:null,cache_creation:null});
assert.match(get('usagePriceStatus').textContent,/仅对后续请求生效/);
assert.equal(get('usagePriceSave').disabled,false);
priceMode='error';await get('usagePriceForm').onsubmit(event);
assert.match(get('usagePriceStatus').textContent,/保存失败/);
assert.equal(get('usagePriceSave').disabled,false);
''')


if __name__ == "__main__":
    unittest.main()
