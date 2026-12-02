"""Offline tests for connection guidance, model selection and key privacy."""
from html.parser import HTMLParser
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "src/web_ui/modules/ai_gateway/ui.html"


class PageIds(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        self.ids.extend(value for name, value in attrs if name == "id")


class GatewayWebStaticTests(unittest.TestCase):
    def test_controls_have_unique_targets_and_no_html_string_injection(self):
        source = PAGE.read_text(encoding="utf-8")
        parser = PageIds()
        parser.feed(source)
        self.assertEqual(len(parser.ids), len(set(parser.ids)))
        for control in ("base", "chatEndpoint", "apiFormat", "modelSearch",
                        "modelProvider", "modelRows", "exampleModel",
                        "copyExample", "copyCurl", "connectionStatus",
                        "apiKey", "toggleKey", "keyStatus"):
            self.assertIn(control, parser.ids)
        self.assertNotRegex(source, r"\.(?:innerHTML|outerHTML)\s*=|insertAdjacentHTML")
        self.assertIn("&lt;API_KEY&gt;", source)
        self.assertIn("完整模型 ID", source)
        self.assertRegex(source, r'id="credentialAuthorization" type="password"')
        self.assertIn("apiForm('credentials/'", source)
        self.assertNotIn("file.text()", source)
        self.assertNotIn("readCredentialConfig", source)
        self.assertRegex(source, r'id="apiKey" type="password" readonly autocomplete="off"')
        self.assertNotIn("api('key','POST'", source)


HARNESS = r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const html=fs.readFileSync(process.argv[1],'utf8');
const source=html.match(/<script>([\s\S]*?)<\/script>/)[1];
class Element {
  constructor(tag='div'){this.tagName=tag.toUpperCase();this.children=[];this.value='';
    this.disabled=false;this.textContent='';this.className='';this.attributes={};this.style={};}
  append(...nodes){this.children.push(...nodes);if(this.tagName==='SELECT'&&!this.value)this.value=nodes[0]?.value||'';}
  replaceChildren(...nodes){const old=this.value;this.children=[];this.value='';this.append(...nodes);
    if(this.tagName==='SELECT'&&nodes.some(node=>node.value===old))this.value=old;}
  setAttribute(name,value){this.attributes[name]=value;}
  addEventListener(name,fn){this['on'+name]=fn;}
  set innerHTML(value){throw new Error('unsafe innerHTML assignment');}
  set outerHTML(value){throw new Error('unsafe outerHTML assignment');}
  click(){this.clicked=true;if(this.onclick)return this.onclick();}
  remove(){this.removed=true;}
  showModal(){this.open=true;}
  close(){this.open=false;}
}
const ids={};
for(const match of html.matchAll(/<([a-z]+)\b[^>]*\bid="([^"]+)"[^>]*>/gi)){
  const element=new Element(match[1]);element.type=match[0].match(/\btype="([^"]+)"/)?.[1]||'';
  element.readOnly=/\breadonly\b/.test(match[0]);element.disabled=/\bdisabled\b/.test(match[0]);ids[match[2]]=element;}
ids.apiFormat.value='openai-chat-completions';
const get=id=>{assert(ids[id],'unknown DOM target '+id);return ids[id];};
const texts=node=>[node.textContent,...node.children.map(texts)].join(' ');
const fixture={base_url:'http://127.0.0.1:8765/v1',
  endpoints:{models:'http://127.0.0.1:8765/v1/models',chat_completions:'http://127.0.0.1:8765/v1/chat/completions',messages:'http://127.0.0.1:8765/v1/messages'},
  authentication:{header:'Authorization',value_template:'Bearer <API_KEY>',alternative_header:'x-api-key'},
  client_fields:{api_format:'OpenAI Chat Completions',base_url:'http://127.0.0.1:8765/v1',
    full_url_help:'完整 URL 填完整请求端点，不要重复追加 /v1',model_id_help:'必须填写平台/模型',api_key_help:'使用统一 API Key'},
  summary:{model_count:3,chat_provider_count:2,enabled_account_count:2},
  models:[{id:'trae/Seed',provider:'trae',provider_name:'Trae CN',api_formats:['openai-chat-completions'],input_mode:'single_user_text',tools_supported:false,agent_compatible:false,usage_note:'Trae 仅支持单轮纯文本'},
    {id:'kimi/alpha',provider:'kimi',provider_name:'Kimi',api_formats:['openai-chat-completions','anthropic-messages'],input_mode:'messages',tools_supported:null,agent_compatible:null,usage_note:'工具能力取决于上游'},
    {id:'kimi/<img src=x onerror=boom>',provider:'kimi',provider_name:'Kimi',api_formats:['openai-chat-completions'],input_mode:'messages',tools_supported:null,agent_compatible:null,usage_note:'<script>boom</script>'}],
  providers:[{id:'trae',name:'Trae CN',model_count:1},{id:'kimi',name:'Kimi',model_count:2}],
  client_guidance:['从目录复制完整模型 ID','单轮平台不适合 Agent'],
  example:{method:'POST',url:'http://127.0.0.1:8765/v1/chat/completions',headers:{Authorization:'Bearer <API_KEY>','Content-Type':'application/json'},body:{model:'trae/Seed',messages:[{role:'user',content:'Reply exactly OK'}],stream:true}}};
const stateFixture={base_url:fixture.base_url,providers:[
  {id:'trae',name:'Trae CN',capabilities:{chat:true,local_import:true,login:false}},
  {id:'kimi',name:'Kimi',capabilities:{chat:true,local_import:true,login:true}},
  {id:'manual-provider',name:'Manual provider',capabilities:{chat:true,credential_import:true}}],
  accounts:[{id:'account-a',provider:'trae',label:'<img src=x onerror=boom>',enabled:true}]};
const requests=[],clipboard=[],blobs=[],forms=[];let mode='ok',pending=null,credentialFailure=false,credentialFailureCode='',loginHint;
let keyMode='ok',keyValue='explicitly-requested-test-key',keyPending=[];
const keyResponse=value=>({ok:true,json:async()=>({api_key:value})});
const context=vm.createContext({document:{getElementById:get,createElement:tag=>new Element(tag),body:new Element('body')},
  navigator:{clipboard:{writeText:async text=>clipboard.push(text)}},
  Blob:class{constructor(parts,options){this.parts=parts;this.options=options;blobs.push(this);}},
  FormData:class{constructor(){this.fields=[];forms.push(this);}append(...values){this.fields.push(values);}get(name){return this.fields.find(row=>row[0]===name)?.[1]??null;}},
  URL:{createObjectURL:()=> 'blob:offline-test',revokeObjectURL(){}},
  setTimeout(){return 1;},clearTimeout(){},
  fetch:async(url,options)=>{requests.push({url,options});
    if(url.endsWith('/connection')){if(mode==='pending')await new Promise(resolve=>pending=resolve);
      if(mode==='error')return {ok:false,json:async()=>({error:{message:'offline catalogue unavailable'}})};
      return {ok:true,json:async()=>mode==='empty'?{...fixture,models:[],summary:{model_count:0,chat_provider_count:0,enabled_account_count:0}}:structuredClone(fixture)};}
    if(url.endsWith('/state'))return {ok:true,json:async()=>structuredClone(stateFixture)};
    if(url.endsWith('/key')){
      if(keyMode==='pending')return await new Promise(resolve=>keyPending.push(resolve));
      if(keyMode==='error')return {ok:false,json:async()=>({error:{message:'server echoed secret-key-in-error'}})};
      return keyResponse(keyMode==='invalid'?'':keyValue);}
    if(url.includes('/credentials/'))return {ok:!credentialFailure,json:async()=>credentialFailure?{error:{code:credentialFailureCode,message:'server echoed Basic private-input-secret'}}:{account:{id:'imported-test'}}};
    if(url.includes('/login/')&&options.method==='POST')return {ok:true,json:async()=>({id:'qr-test',auth_url:'https://yun.139.com/w/#/qrcLogin?sID=test',qr_data:'data:image/png;base64,offline-test',login_hint:loginHint})};
    if(url.includes('/login/')&&options.method==='DELETE')return {ok:true,json:async()=>({ok:true})};
    if(url.includes('/accounts/'))return {ok:true,json:async()=>({ok:true})};
    throw new Error('unexpected request '+url);}});
const settle=()=>new Promise(resolve=>setImmediate(resolve));
const run=code=>vm.runInContext(code,context);
const keyRequests=()=>requests.filter(request=>request.url.endsWith('/key'));
vm.runInContext(source,context);
'''


@unittest.skipUnless(shutil.which("node"), "Node.js is required for offline web UI checks")
class GatewayWebJsTests(unittest.TestCase):
    def run_js(self, checks, *, before_load=""):
        harness = HARNESS.replace("vm.runInContext(source,context);",
                                  before_load + "\nvm.runInContext(source,context);")
        script = harness + "\n(async()=>{await settle();\n" + checks + r'''
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result = subprocess.run([shutil.which("node"), "-e", script, str(PAGE)],
                                capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_automatic_load_shows_connection_and_initializes_masked_key_once(self):
        self.run_js(r'''
assert.equal(requests.filter(r=>r.url.endsWith('/connection')).length,1);
assert.equal(get('base').textContent,fixture.base_url);
assert.equal(get('chatEndpoint').textContent,fixture.endpoints.chat_completions);
assert.equal(get('modelsEndpoint').textContent,fixture.endpoints.models);
assert.match(texts(get('clientGuidance')),/不要重复追加/);
assert.match(get('connectionSummary').textContent,/3 个模型/);
assert.equal(get('modelRows').children.length,3);
assert.match(texts(get('modelRows')),/<img src=x onerror=boom>/);
assert.match(texts(get('accounts')),/<img src=x onerror=boom>/);
assert.equal(get('login').disabled,true);assert.equal(get('import').disabled,false);
assert.equal(get('apiKey').value,keyValue);assert.equal(get('apiKey').type,'password');
assert.equal(get('apiKey').readOnly,true);assert.equal(get('toggleKey').disabled,false);
assert.match(get('keyStatus').textContent,/已准备好/);assert.equal(clipboard.length,0);
assert(!Object.values(ids).map(texts).join(' ').includes(keyValue));
assert(!run('JSON.stringify(state)').includes(keyValue));
assert(!run('JSON.stringify(connection)').includes(keyValue));
assert(!run('JSON.stringify(exampleRequest())').includes(keyValue));
get('platform').value='kimi';get('platform').onchange();assert.equal(get('login').disabled,false);
const accountAction=get('accounts').children[0].children.at(-1).children[0];
await accountAction.onclick();
assert(requests.some(r=>r.url.endsWith('/accounts/account-a')&&r.options.method==='PATCH'));
assert.equal(keyRequests().length,1);
await run('load()');await get('models').onclick();assert.equal(keyRequests().length,1);
assert(keyRequests().every(request=>request.options.method==='GET'));
''')

    def test_search_platform_and_format_filters_select_compatible_full_ids(self):
        self.run_js(r'''
get('modelSearch').value='seed';get('modelSearch').oninput();
assert.equal(get('modelRows').children.length,1);assert.match(texts(get('modelRows')),/trae\/Seed/);
assert.match(get('selectedModelNote').textContent,/不适合 Agent/);
get('modelSearch').value='';get('modelProvider').value='kimi';get('modelProvider').onchange();
assert.equal(get('modelRows').children.length,2);
get('apiFormat').value='anthropic-messages';get('apiFormat').onchange();
assert.equal(get('chatEndpoint').textContent,fixture.endpoints.messages);
assert.equal(get('clientGuidance').children[0].textContent,'客户端 API 格式：Anthropic Messages');
assert.equal(get('modelRows').children.length,1);assert.match(texts(get('modelRows')),/kimi\/alpha/);
assert.equal(get('exampleModel').value,'kimi/alpha');
const request=run('exampleRequest()');assert.equal(request.body.max_tokens,256);
assert.equal(request.headers['x-api-key'],'<API_KEY>');
get('modelSearch').value='nothing-matches';get('modelSearch').oninput();
assert.match(texts(get('modelRows')),/没有匹配/);assert.equal(get('copyExample').disabled,true);
assert.equal(keyRequests().length,1);
''')

    def test_qr_login_shows_provider_hint_and_resets_to_other_platform_default(self):
        self.run_js(r'''
get('platform').value='kimi';get('platform').onchange();
loginHint='请使用中国移动云盘 App 或微信扫码，并在手机上确认登录。';
await get('login').onclick();assert.equal(get('dialog').open,true);
assert.equal(get('loginHint').textContent,loginHint);
assert.equal(get('url').value,'https://yun.139.com/w/#/qrcLogin?sID=test');
await get('close').onclick();assert.equal(get('dialog').open,false);
assert(requests.some(r=>r.url.endsWith('/login/qr-test')&&r.options.method==='DELETE'));
loginHint=undefined;await get('login').onclick();
assert.equal(get('loginHint').textContent,'用手机扫描后完成平台授权。每次授权添加一个账号。');
await get('close').onclick();assert.equal(keyRequests().length,1);
''')

    def test_credential_import_is_capability_driven_and_refreshes_accounts_and_models(self):
        self.run_js(r'''
assert.equal(get('credentials').hidden,true);assert.equal(get('credentials').disabled,true);
get('platform').value='manual-provider';get('platform').onchange();
assert.equal(get('credentials').hidden,false);assert.equal(get('credentials').disabled,false);
get('credentials').onclick();assert.equal(get('credentialDialog').open,true);
get('credentialAuthorization').value=' Basic private-input-secret ';get('credentialUserId').value=' user-a ';
const priorState=requests.filter(r=>r.url.endsWith('/state')).length,priorModels=requests.filter(r=>r.url.endsWith('/connection')).length;
await get('credentialSubmit').onclick();
const request=requests.find(r=>r.url.includes('/credentials/'));
assert(request.url.endsWith('/credentials/manual-provider'));assert.equal(request.options.method,'POST');
assert.deepEqual(JSON.parse(request.options.body),{authorization:'Basic private-input-secret',user_id:'user-a'});
assert.equal(requests.filter(r=>r.url.endsWith('/state')).length,priorState+1);
assert.equal(requests.filter(r=>r.url.endsWith('/connection')).length,priorModels+1);
assert.equal(get('credentialDialog').open,false);assert.equal(get('credentialAuthorization').value,'');
assert.equal(get('credentialUserId').value,'');assert.equal(get('credentialFile').value,'');
assert.equal(keyRequests().length,1);
''')

    def test_credential_config_uploads_file_without_browser_parsing_and_cancel_clears_secrets(self):
        self.run_js(r'''
get('platform').value='manual-provider';get('platform').onchange();get('credentials').onclick();
const file={name:'config.json',size:200,source:'config file with private fields'};
get('credentialFile').files=[file];await get('credentialFile').onchange();
assert.equal(get('credentialAuthorization').value,'');assert.match(get('credentialStatus').textContent,/config.json/);
get('credentialAuthorization').value='Basic manual-secret';get('credentialUserId').value='manual-user';
await get('credentialSubmit').onclick();
const request=requests.find(r=>r.url.endsWith('/credentials/manual-provider/config'));
assert.equal(request.options.method,'POST');assert.equal(request.options.headers,undefined);
assert.equal(request.options.body.get('config'),file);
assert.deepEqual(request.options.body.fields,[['config',file,'config.json'],['authorization','Basic manual-secret'],['user_id','manual-user']]);
get('credentials').onclick();get('credentialAuthorization').value='Basic cancel-secret';get('credentialUserId').value='cancel-user';
get('credentialCancel').onclick();assert.equal(get('credentialAuthorization').value,'');assert.equal(get('credentialUserId').value,'');
assert.equal(get('credentialFile').value,'');
get('credentials').onclick();assert.equal(get('credentialAuthorization').value,'');get('credentialCancel').onclick();
''')

    def test_credential_errors_never_show_input_or_server_echo_and_allow_retry(self):
        self.run_js(r'''
get('platform').value='manual-provider';get('platform').onchange();get('credentials').onclick();
await get('credentialSubmit').onclick();assert(!requests.some(r=>r.url.includes('/credentials/')));
const file={name:'config.json',size:20,source:'{"authorization":"Basic private-input-secret"'};
get('credentialFile').files=[file];
await get('credentialFile').onchange();assert.match(get('credentialStatus').textContent,/config.json/);
assert(!get('credentialStatus').textContent.includes('private-input-secret'));credentialFailure=true;credentialFailureCode='invalid_credential_config';
await get('credentialSubmit').onclick();assert.match(get('credentialStatus').textContent,/配置文件无效/);
assert(!get('credentialStatus').textContent.includes('private-input-secret'));
assert.equal(get('credentialAuthorization').value,'');assert.equal(get('credentialSubmit').disabled,false);
assert.equal(requests.at(-1).options.body.get('config'),file);
const oversized={name:'large-config.json',size:1024*1024+1};credentialFailureCode='credential_config_too_large';
get('credentialFile').files=[oversized];await get('credentialFile').onchange();
await get('credentialSubmit').onclick();assert.match(get('credentialStatus').textContent,/不能超过 1 MiB/);
assert(!get('credentialStatus').textContent.includes('private-input-secret'));
assert.equal(get('credentialDialog').open,true);assert.equal(keyRequests().length,1);
get('credentialDialog').oncancel({preventDefault(){}});assert.equal(get('credentialDialog').open,false);
''')

    def test_bom_config_is_forwarded_without_browser_parsing_or_stale_fields(self):
        self.run_js(r'''
get('platform').value='manual-provider';get('platform').onchange();get('credentials').onclick();
const bomFile={name:'config.json',size:200,source:'\\uFEFF{"authorization":"Basic old-authorization","account":"fallback-account","realToken":"fallback-token","userId":"old-user"}'};
get('credentialFile').files=[bomFile];await get('credentialFile').onchange();
assert.equal(get('credentialAuthorization').value,'');assert.equal(get('credentialUserId').value,'');
await get('credentialSubmit').onclick();
assert.equal(requests.find(r=>r.url.endsWith('/credentials/manual-provider/config')).options.body.get('config'),bomFile);
get('credentials').onclick();
const secondFile={name:'config.json',size:70,source:'{"authorization":"Basic old-only-authorization","userId":"old-user"}'};
get('credentialFile').files=[secondFile];await get('credentialFile').onchange();
const count=requests.filter(r=>r.url.includes('/credentials/')).length;await get('credentialSubmit').onclick();
assert.equal(requests.filter(r=>r.url.includes('/credentials/')).length,count+1);
assert.equal(requests.filter(r=>r.url.endsWith('/credentials/manual-provider/config')).at(-1).options.body.get('config'),secondFile);
get('credentialCancel').onclick();
''')

    def test_server_preferred_example_is_used_when_current_selection_disappears(self):
        self.run_js(r'''
fixture.example.body.model='kimi/alpha';run("selectedModelId=''");await run('loadConnection()');
assert.equal(get('exampleModel').value,'kimi/alpha');
assert.equal(run('exampleRequest()').body.model,'kimi/alpha');
assert.equal(keyRequests().length,1);
''')

    def test_copy_examples_keep_placeholder_key_and_follow_selected_model(self):
        self.run_js(r'''
get('exampleModel').value='kimi/alpha';get('exampleModel').onchange();
await get('copyModel').onclick();assert.equal(clipboard.at(-1),'kimi/alpha');
await get('copyExample').onclick();assert.equal(JSON.parse(clipboard.at(-1)).model,'kimi/alpha');
await get('copyCurl').onclick();const curl=clipboard.at(-1);
assert(curl.includes('Bearer <API_KEY>'));assert(curl.includes('kimi/alpha'));
assert(curl.includes(String.fromCharCode(92,10)));assert(!curl.includes('explicitly-requested-test-key'));
assert.equal(keyRequests().length,1);
assert.equal(run('shellQuote("a\'b")'),"'a'\"'\"'b'");
await get('copyBase').onclick();assert.equal(clipboard.at(-1),fixture.base_url);
await get('copyEndpoint').onclick();assert.equal(clipboard.at(-1),fixture.endpoints.chat_completions);
await get('key').onclick();assert.equal(keyRequests().length,2);
assert.equal(clipboard.at(-1),'explicitly-requested-test-key');
assert(!Object.values(ids).map(texts).join(' ').includes('explicitly-requested-test-key'));
''')

    def test_named_models_render_as_text_and_search_copy_and_requests_keep_full_ids(self):
        self.run_js(r'''
fixture.models[1].name='豆包专业模型 <img src=x onerror=boom>';await run('loadConnection()');
get('modelSearch').value='豆包专业';get('modelSearch').oninput();
assert.equal(get('modelRows').children.length,1);
assert(texts(get('modelRows')).includes(fixture.models[1].name));
assert.equal(get('exampleModel').children[0].textContent,fixture.models[1].name+' · kimi/alpha');
assert.equal(get('exampleModel').value,'kimi/alpha');
assert.equal(run('exampleRequest()').body.model,'kimi/alpha');
await get('copyModel').onclick();assert.equal(clipboard.at(-1),'kimi/alpha');
await get('copyExample').onclick();assert.equal(JSON.parse(clipboard.at(-1)).model,'kimi/alpha');
assert.equal(keyRequests().length,1);
''')

    def test_export_preserves_legacy_fields_and_adds_connection_metadata(self):
        self.run_js(r'''
assert.equal(keyRequests().length,1);await get('export').onclick();
assert.equal(keyRequests().length,2);const saved=JSON.parse(blobs.at(-1).parts.join(''));
assert.equal(saved.base_url,fixture.base_url);assert.equal(saved.api_key,'explicitly-requested-test-key');
assert.deepEqual(saved.models,fixture.models.map(model=>model.id));
assert.equal(saved.connection.endpoints.messages,fixture.endpoints.messages);
assert.equal(saved.connection.models[0].agent_compatible,false);
assert.equal(saved.connection.example.headers.Authorization,'Bearer <API_KEY>');
''')

    def test_key_initialization_shows_preparing_without_touching_clipboard(self):
        self.run_js(r'''
assert.equal(keyRequests().length,1);assert.equal(get('apiKey').value,'');
assert.equal(get('apiKey').type,'password');assert.equal(get('toggleKey').disabled,true);
assert.match(get('keyStatus').textContent,/正在准备/);assert.equal(clipboard.length,0);
await get('models').onclick();assert.equal(keyRequests().length,1);
keyPending[0](keyResponse('prepared-key'));await settle();
assert.equal(get('apiKey').value,'prepared-key');assert.equal(get('apiKey').type,'password');
assert.equal(get('toggleKey').disabled,false);assert.match(get('keyStatus').textContent,/已准备好/);
assert.equal(clipboard.length,0);assert(!texts(get('keyStatus')).includes('prepared-key'));
''', before_load="keyMode='pending';")

    def test_failed_initial_key_load_is_visible_and_copy_retries_current_key(self):
        self.run_js(r'''
assert.equal(keyRequests().length,1);assert.equal(get('apiKey').value,'');
assert.equal(get('toggleKey').disabled,true);assert.match(get('keyStatus').textContent,/读取失败.*复制 API Key.*重试/);
assert(!get('keyStatus').textContent.includes('secret-key-in-error'));assert.equal(clipboard.length,0);
await run('load()');await get('models').onclick();assert.equal(keyRequests().length,1);
keyMode='ok';keyValue='retried-current-key';await get('key').onclick();
assert.equal(keyRequests().length,2);assert.equal(clipboard.at(-1),keyValue);
assert.equal(get('apiKey').value,keyValue);assert.equal(get('apiKey').type,'password');
assert.equal(get('toggleKey').disabled,false);assert.match(get('keyStatus').textContent,/已准备好/);
assert.equal(get('status').textContent,'API Key 已复制');
assert(!Object.values(ids).map(texts).join(' ').includes(keyValue));
''', before_load="keyMode='error';")

    def test_key_visibility_toggle_and_copy_refresh_keep_the_secret_out_of_guidance(self):
        self.run_js(r'''
assert.equal(get('apiKey').type,'password');get('toggleKey').onclick();
assert.equal(get('apiKey').type,'text');assert.equal(get('toggleKey').textContent,'隐藏');
assert.equal(get('toggleKey').attributes['aria-pressed'],'true');
get('toggleKey').onclick();assert.equal(get('apiKey').type,'password');
assert.equal(get('toggleKey').textContent,'显示');assert.equal(keyRequests().length,1);
get('toggleKey').onclick();keyValue='new-current-key';await get('key').onclick();
assert.equal(keyRequests().length,2);assert.equal(get('apiKey').value,keyValue);
assert.equal(get('apiKey').type,'password');assert.equal(get('toggleKey').textContent,'显示');
assert.equal(get('toggleKey').attributes['aria-pressed'],'false');assert.equal(clipboard.at(-1),keyValue);
for(const id of ['keyHelp','keyStatus','clientGuidance','requestExample','status'])assert(!texts(get(id)).includes(keyValue));
assert(!run('JSON.stringify(state)').includes(keyValue));assert(!run('JSON.stringify(connection)').includes(keyValue));
assert(!run('JSON.stringify(exampleRequest())').includes(keyValue));
assert(keyRequests().every(request=>request.options.method==='GET'));
''')

    def test_copy_failure_clears_stale_key_and_invalid_responses_never_copy(self):
        self.run_js(r'''
for(const failureMode of ['error','invalid']){
  keyMode=failureMode;await get('key').onclick();
  assert.equal(get('apiKey').value,'');assert.equal(get('apiKey').type,'password');
  assert.equal(get('toggleKey').disabled,true);assert.match(get('keyStatus').textContent,/读取失败/);
  assert.equal(clipboard.length,0);assert(!get('status').textContent.includes('secret-key-in-error'));
}
assert.equal(keyRequests().length,3);keyMode='ok';keyValue='retry-after-copy-failure';
await get('key').onclick();assert.equal(keyRequests().length,4);assert.equal(clipboard.at(-1),keyValue);
assert.equal(get('apiKey').value,keyValue);assert.equal(get('apiKey').type,'password');
''')

    def test_malformed_keys_are_rejected_without_copy_and_retry_preserves_exact_valid_key(self):
        self.run_js(r'''
const malformed=['',' ','mpt- key',' mpt-key','mpt-key ','mpt-\nkey','x'.repeat(4097),
  ...Array.from({length:33},(_,code)=>'mpt-'+String.fromCharCode(code)+'key'),'mpt-'+String.fromCharCode(127)+'key'];
for(const value of malformed){
  keyValue=value;await get('key').onclick();
  assert.equal(get('apiKey').value,'');assert.equal(get('apiKey').type,'password');
  assert.equal(get('toggleKey').disabled,true);assert.match(get('keyStatus').textContent,/读取失败/);
  assert.equal(clipboard.length,0);
}
keyValue='x'.repeat(4096);await get('key').onclick();
assert.equal(get('apiKey').value,keyValue);assert.equal(clipboard.at(-1),keyValue);
keyValue='mpt-exact-retry-key';await get('key').onclick();
assert.equal(get('apiKey').value,keyValue);assert.equal(get('apiKey').type,'password');
assert.equal(clipboard.at(-1),keyValue);assert.equal(clipboard.length,2);
assert.equal(get('toggleKey').disabled,false);assert.match(get('keyStatus').textContent,/已准备好/);
''')

    def test_stale_initialization_response_cannot_replace_a_later_copy_result(self):
        self.run_js(r'''
assert.equal(keyPending.length,1);const copying=get('key').onclick();await settle();
assert.equal(keyPending.length,2);assert.equal(keyRequests().length,2);
keyPending[1](keyResponse('newer-copy-key'));await copying;
assert.equal(get('apiKey').value,'newer-copy-key');assert.deepEqual(clipboard,['newer-copy-key']);
keyPending[0](keyResponse('stale-initial-key'));await settle();
assert.equal(get('apiKey').value,'newer-copy-key');assert.equal(get('apiKey').type,'password');
assert.deepEqual(clipboard,['newer-copy-key']);assert.equal(get('status').textContent,'API Key 已复制');
assert.match(get('keyStatus').textContent,/已准备好/);
''', before_load="keyMode='pending';")

    def test_earlier_copy_response_cannot_override_newer_key_or_copy_again(self):
        self.run_js(r'''
keyMode='pending';const earlier=get('key').onclick();await settle();
const newer=get('key').onclick();await settle();assert.equal(keyPending.length,2);
keyPending[1](keyResponse('latest-copy-key'));await newer;
keyPending[0](keyResponse('older-copy-key'));await earlier;
assert.equal(get('apiKey').value,'latest-copy-key');assert.deepEqual(clipboard,['latest-copy-key']);
assert.equal(get('status').textContent,'API Key 已复制');assert.match(get('keyStatus').textContent,/已准备好/);
''')

    def test_loading_empty_and_error_states_disable_invalid_copy_and_export(self):
        self.run_js(r'''
mode='pending';const loading=run('loadConnection()');await settle();
assert.match(get('connectionStatus').textContent,/正在加载/);assert.equal(get('models').disabled,true);
mode='empty';pending();await loading;
assert.match(get('connectionStatus').textContent,/没有可用聊天模型/);
assert.match(texts(get('modelRows')),/暂无可用模型/);assert.equal(get('copyExample').disabled,true);
mode='error';await get('models').onclick();
assert.match(get('connectionStatus').textContent,/加载失败.*offline catalogue unavailable/);
assert.equal(get('modelStatus').textContent,'模型目录加载失败');
assert.equal(get('export').disabled,true);assert.equal(get('copyEndpoint').disabled,true);
await get('export').onclick();assert.equal(keyRequests().length,1);
assert.equal(blobs.length,0);
''')


if __name__ == "__main__":
    unittest.main()
