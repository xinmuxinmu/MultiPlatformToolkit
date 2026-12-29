"""Run the adapter against an isolated rendered game fixture with network denied."""
import unittest
from unittest.mock import Mock

from app import quick_login
from modules.qq_tasks import miner_game as miner


URL = ("https://game.y.qq.com/tmegames/web_pages/qm_star_miner/index.html"
       "?CardPoolID=123-1&biz=lyric")
HTML = """<!doctype html><html lang="zh"><meta charset="utf-8"><style>
  body{margin:0}.scene-stage{position:relative;width:390px;height:800px}
  .hook-rig{position:absolute;top:20px;left:200px;width:1px;height:1px}
  .hook-claw-animated{position:absolute;top:50px;left:-4.5px;width:10px;height:10px;background:black}
  .album-card{position:absolute;top:300px;left:170px;width:60px;height:60px;background:blue}
</style><body><main></main><script>
let actions=[];
const root=document.querySelector('main');
function button(name, callback){const b=document.createElement('button');b.textContent=name;
 b.onclick=()=>{actions.push(name);callback()};root.append(b);return b}
function home(energy){root.innerHTML='<div class="home-energy-hint">'+
 '体力值剩余'+energy+'，每1局消耗1个体力值</div>';
 button('游戏规则',()=>{});
 button(energy?'开始游戏':'看广告+5体力',play)}
function play(){root.innerHTML='<div class="scene-stage"><div class="hook-rig hook-rig--swinging">'+
 '<div class="hook-claw-animated"></div></div><div class="album-card"></div></div>';
 document.querySelector('.album-card').onclick=()=>{actions.push('抓取');passed()}}
function title(text){root.innerHTML='<div class="result-title-text">'+text+
 '</div><div class="result-score-card">关卡1 本局成绩100 目标分数100</div>'}
function passed(){title('闯关成功');button('下一关',failed)}
function failed(){title('闯关失败');button('看广告复活',()=>{});
 button('结束比赛',()=>setTimeout(settled,350))}
function settled(){title('恭喜！抽卡机会+10');button('分享成绩',()=>{});button('回到首页',()=>home(0))}
home(ENERGY);
</script></body></html>"""


class MinerRenderedPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.executable = quick_login.find_browser()
        if not cls.executable:
            raise unittest.SkipTest("Chrome or Edge is required for the rendered fixture")
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("Playwright is required for the rendered fixture")
        cls.playwright = sync_playwright().start()
        try:
            cls.browser = cls.playwright.chromium.launch(executable_path=cls.executable, headless=True)
        except Exception:
            cls.playwright.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def test_real_locator_and_geometry_flow_never_clicks_ad_or_share(self):
        for energy in (0, 1):
            with self.subTest(energy=energy):
                context = self.browser.new_context(viewport={"width": 390, "height": 844})
                try:
                    def route(request):
                        if request.request.url == URL:
                            request.fulfill(status=200, content_type="text/html",
                                            body=HTML.replace("ENERGY", str(energy)))
                        else:
                            request.abort()
                    context.route("**/*", route)
                    page = context.new_page()
                    page.goto(URL)
                    marker = Mock()
                    result = miner._play_page(page, "123-1", marker, timeout_seconds=10)
                    self.assertEqual(result["played"], energy)
                    self.assertEqual(page.evaluate("actions"),
                                     ["开始游戏", "抓取", "下一关", "结束比赛", "回到首页"] if energy else [])
                    self.assertEqual(marker.call_count, energy)
                    if energy:
                        self.assertEqual((result["energy_after"], result["earned"]), (0, 10))
                finally:
                    context.close()
