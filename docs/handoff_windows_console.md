# Windows 登录与浏览器 CMD 闪窗修复交接

2026 年 12 月 25 日 · MultiPlatformToolkit · 分支 `main` · 基线 `a1a9940`

## 交接结论

本轮已将修复写入 10 个 Python 源文件并核对差异。最值得关注的触发点包括登录结束时的端口查询与进程清理、汽水调用 ADB，以及火花打开浏览器前检查驱动版本。它们都可能从无控制台的桌面程序启动命令行工具。此前只重定向了输出，仍可能出现短暂的控制台窗口。

按本轮要求，没有新增或运行测试，没有启动应用、登录账号、操作浏览器或执行签到。**已确认代码和启动参数已更新，尚未在真实登录过程中确认闪窗消失，也没有认定某个进程是唯一原因。**

日常仍使用桌面的 **MultiPlatformToolkit.exe**。若应用已在运行，等当前任务结束后完全退出，再从桌面打开。再次双击可能只会唤起旧进程。桌面启动器无需重新生成。

## 实际改动

| 所在文件 | 本次处理 |
| --- | --- |
| [快捷登录](../src/app/quick_login.py) | `_kill_port()` 的 `netstat` 和 `taskkill`，以及 `read_profile_cookies()` 启动的后台浏览器，都加入无控制台选项。 |
| [平台签到](../src/modules/signin/core.py) | `launch_browser()` 保留独立可见的 Chrome 或 Edge 登录窗口。`kill_browser()` 关闭窗口时不再为清理命令新建控制台。 |
| [汽水客户端登录](../src/modules/douyin_fans/qishui_client_login.py) | 在 `_run()` 统一设置 ADB 进程的窗口选项。 |
| [汽水客户端播放](../src/modules/douyin_fans/qishui_client_player.py) | 在 `_run()` 覆盖 ADB 与模拟器管理命令，保留已有的超时、环境变量和返回值。 |
| [火花浏览器管理](../src/modules/spark/spark_backend/browser_manager.py) | 处理驱动 `--version` 检查。新建浏览器和接入已有浏览器共用 Chrome 或 Edge 驱动服务的启动选项，继续按原设置显示登录窗口。 |
| [豆包](../src/modules/ai_checkin/vendor/doubao_checkin.py) | 补齐 Windows 本机数据库备份工具的子进程窗口参数，保留原有命令和错误处理。 |
| [AI 计划任务](../src/install_ai_task.py) | 创建或移除任务时，非交互环境下的 `schtasks.exe` 使用无控制台选项。交互式终端保留输出。 |
| [StarSky 核心](../src/modules/starsky/core.py) | 启动桌面客户端时保留正常界面。新保存的计划优先使用当前解释器同目录的 `pythonw.exe`，缺失时回退到原解释器。 |
| [StarSky 页面](../src/modules/starsky/routes.py) | 页面与命令行共用 `schedule_args()`，避免写入不同的解释器。保留任务名称、时间和权限设置。 |
| [StarSky 命令行](../src/modules/starsky/scripts/checkin.py) | 非交互环境调用计划任务管理命令时不另开控制台，仍保留原有的管理员授权流程。 |

代码在支持的平台使用 `CREATE_NO_WINDOW`，其他平台回退为 `0`。浏览器的可见性仍由各自的浏览器选项决定。未对 Python 的全局进程启动函数做替换，也未修改虚拟环境或第三方依赖。

## 复查过的启动路径

- **桌面入口**　只读检查了现有桌面 EXE。其 PE 子系统为 Windows GUI，内含本项目目录、`bootstrap.py` 和 `APP_LAUNCHER_HIDDEN` 标记。[启动器](../src/launcher/Program.cs) 设置 `CreateNoWindow`，[bootstrap](../src/bootstrap.py) 在桌面模式使用 `pythonw.exe`。生成 EXE 和创建快捷方式的两个 PowerShell 脚本无需修改。
- **Playwright 1.64.1**　核对了本机 `playwright/_impl/_transport.py` 的 `PipeTransport.connect()` 以及 Python 3.15.3 的 Windows 异步子进程实现。驱动已有 `STARTF_USESHOWWINDOW` 与 `SW_HIDE`。抖音账号、粉丝圈继续使用可见窗口，高德、小黑盒及热搜沿用原有模式。
- **Selenium 4.51.0**　核对了本机 `selenium/webdriver/common/service.py`。服务从 `popen_kw` 读取 `creation_flags`，再传给 `Popen` 的 `creationflags`。Selenium Manager 自身已有 Windows 无控制台处理。
- **其他入口**　QQ 任务、汽水音频工作进程、WorkBuddy、签到探测工具和 StarSky 后台 PowerShell 已有进程窗口设置。Qt 打开网址或目录时交给系统默认程序，火花独立入口使用系统浏览器。没有更改浏览器关联。
- **有意保留的窗口**　直接双击 [启动.bat](../启动.bat) 和两个 StarSky 手动批处理时，Windows 会先启动命令解释器。保留这三个入口的交互和诊断输出。扫码窗口、StarSky 客户端和 Windows 授权提示仍可正常显示。
- **计划任务**　只读查询未找到根目录下的默认任务 `StarSky自动签到` 和 `AI-AutoCheckin`。没有创建、更新或删除系统任务。其他机器已注册的旧任务不会被源码修改自动重写。若明确指向 `python.exe`，可在对应页面重新保存原签到时间。

## 静态核对与工作区

- 解析了 `src/` 下 220 个非测试 Python 文件。共找到 33 处直接创建子进程的调用，其中 31 处传入了进程选项或调用已有的启动参数函数。另 2 处由 macOS 平台判断保护，Windows 不会执行。另行检查了浏览器框架、系统打开方式、C#、PowerShell 和批处理入口。
- 本轮代码差异为 10 个文件，新增和删除各 39 行。`git diff --check` 未报告空白错误。Git 对部分文件提示下次写入时会按配置转换行尾，本轮未批量改动行尾。
- 本报告为新增文档。改动留在工作区，未暂存、提交或推送。没有重启当前应用或改动本地账号、数据、任务及桌面启动器。
- 下列 8 个文件在本轮开始前已有未提交的汽水签到预检修复，涉及歌手资料接口偶发空响应。逐个比对 SHA-256 后确认内容未变化。单独提交 CMD 修复时，请与这批文件分开。

```text
src/app/desktop/qishui_login.py
src/modules/douyin_fans/qishui.py
src/modules/douyin_fans/qishui_login.py
src/modules/douyin_fans/qishui_run.py
tests/test_douyin_fans_qishui_content_diagnostics.py
tests/test_douyin_fans_qishui_login.py
tests/test_douyin_fans_qishui_login_desktop.py
tests/test_douyin_fans_qishui_run.py
```

## 后续定位依据

如果仍有黑窗，最有用的信息是入口名称、发生时间，以及它出现在浏览器打开前、登录成功后、关闭窗口时还是设备连接时。打开前优先看火花驱动检查，登录结束时优先看快捷登录清理命令，设备连接时优先看汽水 ADB 与模拟器工具。第三方客户端自行启动的进程和系统自定义文件关联仍需按实际现象判断。

启动日志位于 `data/logs/launcher.log`，应用日志位于 `data/logs/app.log`。自定义数据目录时查看该目录下的 `logs/`。排查只需对应时间段的脱敏信息，避免分享 Cookie、令牌和账号数据。
