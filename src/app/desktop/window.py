"""Native workbench, styled after the user's yd reference."""
from __future__ import annotations

import html
from importlib import import_module
import sys
from PySide6.QtCore import Qt, QSize, QTimer, QUrl
from PySide6.QtGui import QCloseEvent, QDesktopServices, QFont, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)
from app.paths import DATA_ROOT, SRC_ROOT
from app.ui_settings import load_settings, save_settings
from .api import Api
from . import theme
from .icons import line_icon
from .window_chrome import TitleBar, WindowControlBar, apply_round_corners, install_resize_handles
from .gui_lifecycle import install_gui_gc

WINDOW_TITLE = "多平台工具箱"
SEARCH_ALIASES = {
    "音乐平台签到": "QQ 音乐 网易云 网易云音乐 酷狗 酷狗音乐",
    "平台任务": "B站 B站大会员 哔哩哔哩 bilibili 小黑盒 heybox 抖音粉丝团 汽水音乐 圈子",
}


def _page_factory(module, name, *args):
    def create():
        return getattr(import_module("." + module, __package__), name)(*args)
    return create


class Sidebar(QWidget):
    def __init__(self, specs, pick, toggle_theme, settings, parent=None, *,
                 manage_accounts=None, defer_navigation=False):
        super().__init__(parent)
        self.setObjectName("workbenchSidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(228)
        self.specs = specs
        self.pick_callback = pick
        self.buttons = []
        self.groups = []
        self._navigation_built = False
        self.current = -1
        outer = QVBoxLayout(self)
        self.outer_layout = outer
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        # Keep the fixed header in its own opaque hit surface. Navigation scrolls
        # below it; blank/header clicks must never trigger page navigation.
        self.header = QFrame()
        self.header.setObjectName("workbenchSidebarHeader")
        self.header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.header.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)
        self.header.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        header_layout = QVBoxLayout(self.header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(0)
        brand = QWidget()
        brand_row = QHBoxLayout(brand)
        brand_row.setContentsMargins(16, 16, 12, 16)
        mark = QLabel()
        self.brand_mark = mark
        mark.setObjectName("workbenchBrandMark")
        mark.setFixedSize(30, 34)
        mark.setPixmap(line_icon("table", "Link", 28).pixmap(QSize(28, 28)))
        brand_row.addWidget(mark)
        text = QVBoxLayout()
        text.setSpacing(2)
        name = QLabel("多平台工具箱")
        name.setObjectName("workbenchBrand")
        self.brand_title = name
        text.addWidget(name)
        sub = QLabel("聊天备份 · 每日任务")
        sub.setObjectName("workbenchBrandSub")
        text.addWidget(sub)
        brand_row.addLayout(text, 1)
        header_layout.addWidget(brand)
        search_box = QHBoxLayout()
        search_box.setContentsMargins(12, 0, 12, 10)
        self.search = QLineEdit()
        self.search.setObjectName("workbenchSearch")
        self.search.setPlaceholderText("搜索工具 · Ctrl+K")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        self.search.returnPressed.connect(self.pick_first_visible)
        search_box.addWidget(self.search)
        header_layout.addLayout(search_box)
        outer.addWidget(self.header)
        self.navigation_placeholder = QLabel("正在准备功能菜单…")
        self.navigation_placeholder.setObjectName("workbenchGroup")
        self.navigation_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(self.navigation_placeholder, 1)
        footer = QVBoxLayout()
        footer.setContentsMargins(12, 8, 12, 12)
        footer.setSpacing(4)
        self.theme_button = QPushButton()
        self.theme_button.setObjectName("workbenchFooter")
        self.theme_button.setToolTip("切换深色 / 浅色")
        self.theme_button.clicked.connect(toggle_theme)
        footer.addWidget(self.theme_button)
        self.account_button = QPushButton("账号与 Cookie 管理")
        self.account_button.setObjectName("workbenchFooter")
        self.account_button.setToolTip("管理音乐、B站大会员和签到任务的 Cookie 账号；AI、聊天等账号在对应功能页管理")
        self.account_button.setEnabled(manage_accounts is not None)
        if manage_accounts is not None:
            self.account_button.clicked.connect(manage_accounts)
        footer.addWidget(self.account_button)
        settings_button = QPushButton("全局设置")
        settings_button.setObjectName("workbenchFooter")
        settings_button.clicked.connect(settings)
        footer.addWidget(settings_button)
        outer.addLayout(footer)
        self.refresh_icons()
        if defer_navigation:
            QTimer.singleShot(80, self.populate_navigation)
        else:
            self.populate_navigation()

    def populate_navigation(self):
        if self._navigation_built:
            return
        self._navigation_built = True
        self.outer_layout.removeWidget(self.navigation_placeholder)
        self.navigation_placeholder.hide()
        self.navigation_placeholder.deleteLater()
        scroll = QScrollArea()
        self.navigation_scroll = scroll
        scroll.setObjectName("workbenchNavScroll")
        scroll.viewport().setObjectName("workbenchNavViewport")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        holder.setObjectName("workbenchNavItems")
        box = QVBoxLayout(holder)
        box.setContentsMargins(12, 0, 12, 8)
        box.setSpacing(2)
        for group in ("AI 接入", "每日任务", "聊天记录", "自动维护"):
            label = QLabel(group)
            label.setObjectName("workbenchGroup")
            box.addWidget(label)
            group_buttons = []
            for index, (name, category, icon, factory) in enumerate(self.specs):
                if category != group: continue
                button = QPushButton(name)
                button.setObjectName("workbenchNavButton")
                button.setProperty("search_aliases", SEARCH_ALIASES.get(name, ""))
                button.setCheckable(True)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setIconSize(QSize(18, 18))
                button.setProperty("icon_name", icon)
                button.setIcon(line_icon(icon, "PlaceholderText", 18))
                button.clicked.connect(lambda checked=False, i=index: self.pick_callback(i))
                box.addWidget(button)
                self.buttons.append((index, button))
                group_buttons.append(button)
            self.groups.append((label, group_buttons))
        box.addStretch(1)
        scroll.setWidget(holder)
        self.outer_layout.insertWidget(1, scroll, 1)
        self.filter(self.search.text())
        self.select(self.current)
        self.refresh_icons()

    def refresh_icons(self):
        self.theme_button.setText("深色模式 · 切换浅色" if theme.is_dark() else "浅色模式 · 切换深色")
        self.brand_mark.setPixmap(line_icon("table", "Link", 28).pixmap(QSize(28, 28)))
        for index, button in self.buttons:
            button.setIcon(line_icon(button.property("icon_name"), "Link" if index == self.current else "PlaceholderText", 18))

    def select(self, index):
        self.current = index
        for i, button in self.buttons: button.setChecked(i == index)
        self.refresh_icons()

    def filter(self, value):
        query = value.strip().casefold()
        for label, buttons in self.groups:
            for button in buttons:
                searchable = button.text() + " " + str(button.property("search_aliases") or "")
                button.setVisible(not query or query in searchable.casefold())
            label.setVisible(any(not button.isHidden() for button in buttons))

    def pick_first_visible(self):
        for index, button in self.buttons:
            if not button.isHidden():
                self.pick_callback(index)
                return


class Topbar(TitleBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("workbenchTopbar")
        self.setFixedHeight(54)
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 0, 8, 0)
        row.setSpacing(4)
        self.breadcrumb = QLabel()
        self.breadcrumb.setObjectName("workbenchBreadcrumb")
        row.addWidget(self.breadcrumb)
        row.addStretch(1)
        self.directory = QPushButton()
        self.directory.setObjectName("workbenchDirectory")
        self.directory.setFixedSize(32, 30)
        self.directory.setToolTip("打开数据目录")
        self.directory.setIconSize(QSize(16, 16))
        self.directory.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(DATA_ROOT))))
        row.addWidget(self.directory)
        divider = QFrame()
        divider.setObjectName("workbenchTopbarDivider")
        divider.setFixedSize(1, 18)
        row.addWidget(divider)
        self.controls = WindowControlBar(self)
        self.controls.minimize_requested.connect(lambda: self.window().showMinimized())
        self.controls.maximize_requested.connect(lambda: self.window().toggle_max_restore())
        self.controls.close_requested.connect(lambda: self.window().close())
        row.addWidget(self.controls)

    def refresh(self, group, name):
        self.breadcrumb.setText(f'<span style="color:{theme.color("muted")}">{html.escape(group)} / </span><span style="font-weight:600">{html.escape(name)}</span>')
        self.directory.setIcon(line_icon("folder", "PlaceholderText", 16))
        self.controls.refresh_icons()


class SettingsPage(QWidget):
    def __init__(self, api, window):
        super().__init__()
        self.api, self.window = api, window
        settings = load_settings()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(12)
        appearance = QFrame()
        appearance.setProperty("variant", "card")
        layout = QVBoxLayout(appearance)
        layout.setContentsMargins(12, 12, 12, 12)
        heading = QLabel("外观与运行")
        heading.setProperty("role", "sectionTitle")
        layout.addWidget(heading)
        row = QHBoxLayout()
        row.addWidget(QLabel("界面主题"))
        self.theme = QComboBox()
        self.theme.addItem("浅色", "light")
        self.theme.addItem("深色", "dark")
        self.theme.setCurrentIndex(1 if settings["theme"] == "dark" else 0)
        self.theme.setFixedWidth(160)
        row.addWidget(self.theme)
        row.addStretch()
        layout.addLayout(row)
        self.headless = QCheckBox("后台执行时隐藏浏览器（登录窗口仍会显示）")
        self.headless.setChecked(settings["headless"])
        layout.addWidget(self.headless)
        row = QHBoxLayout()
        row.addStretch()
        save = QPushButton("保存设置")
        save.setProperty("variant", "primary")
        save.clicked.connect(self.save)
        row.addWidget(save)
        layout.addLayout(row)
        outer.addWidget(appearance)
        storage = QFrame()
        storage.setProperty("variant", "card")
        box = QVBoxLayout(storage)
        box.setContentsMargins(12, 12, 12, 12)
        title = QLabel("本机数据")
        title.setProperty("role", "sectionTitle")
        box.addWidget(title)
        info = QLabel("账号、设置和聊天记录保存在本机。导出的离线页面可以直接打开。")
        info.setProperty("role", "muted")
        info.setWordWrap(True)
        box.addWidget(info)
        directory = QHBoxLayout()
        path = QLineEdit(str(DATA_ROOT))
        path.setReadOnly(True)
        path.setToolTip(str(DATA_ROOT))
        directory.addWidget(path, 1)
        browse = QPushButton("打开目录")
        browse.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(DATA_ROOT))))
        directory.addWidget(browse)
        box.addLayout(directory)
        outer.addWidget(storage)
        outer.addStretch()

    def save(self):
        save_settings({"headless": self.headless.isChecked(), "theme": self.theme.currentData()})
        self.window.apply_theme(self.theme.currentData())
        self.window.toast("设置已保存")


class DesktopWindow(QMainWindow):
    def __init__(self, base_url, *, on_close=None, service=None, on_ready=None, on_error=None,
                 on_shown=None, defer_navigation=False):
        super().__init__()
        application = QApplication.instance()
        install_gui_gc(application)
        theme.apply_theme(load_settings()["theme"], application)
        self.on_close = on_close
        self.service, self.on_ready, self.on_startup_error = service, on_ready, on_error
        self.on_shown = on_shown
        self._service_ready = service is None
        self._startup_failed = False
        self._service_start_scheduled = False
        self._closing = False
        self.api = Api(base_url, self)
        self.api.error.connect(self.show_error)
        self.setWindowTitle(WINDOW_TITLE)
        icon = QIcon(str(SRC_ROOT / "launcher" / "assets" / "toolkit.ico"))
        self.setWindowIcon(icon)
        application.setWindowIcon(icon)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.resize(1240, 820)
        self.setMinimumSize(880, 560)
        self.specs = [
            ("AI 账号与反代", "AI 接入", "refresh", _page_factory("ai_gateway_page", "AIGatewayPage", self.api)),
            ("火花续期", "AI 接入", "refresh", _page_factory("service_pages", "SparkPage", self.api)),
            ("一键签到", "每日任务", "table", _page_factory("task_page", "TaskPage", self.api, "/signin", "一键签到")),
            ("音乐平台签到", "每日任务", "play", _page_factory("music_signin_page", "MusicSigninPage", self.api)),
            ("平台任务", "每日任务", "table", _page_factory("platform_tasks_page", "PlatformTasksPage", self.api)),
            ("AI 工具签到", "每日任务", "table", _page_factory("task_page", "TaskPage", self.api, "/ai-checkin", "AI 工具签到")),
            ("StarSky", "每日任务", "refresh", _page_factory("service_pages", "StarskyPage", self.api)),
            ("高德地图", "每日任务", "table", _page_factory("amap_page", "AmapPage", self.api)),
            ("抖音聊天", "聊天记录", "download", _page_factory("chat_pages", "DouyinPage", self.api)),
            ("微博聊天", "聊天记录", "download", _page_factory("chat_pages", "ExportPage", self.api, "/weibo-chat", "微博聊天记录")),
            ("B站聊天", "聊天记录", "download", _page_factory("chat_pages", "ExportPage", self.api, "/bili-chat", "B站聊天记录")),
            ("淘宝聊天", "聊天记录", "download", _page_factory("chat_pages", "ExportPage", self.api, "/taobao", "淘宝旺旺聊天记录")),
            ("高级操作", "自动维护", "sliders", _page_factory("service_pages", "OperationsPage", self.api)),
            ("全局设置", "设置", "sliders", lambda: SettingsPage(self.api, self)),
        ]
        self.settings_index = next(i for i, spec in enumerate(self.specs) if spec[0] == "全局设置")
        root = QWidget()
        root.setProperty("windowSurface", True)
        row = QHBoxLayout(root)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.side = Sidebar(self.specs, self.select_page, self.toggle_theme,
                            lambda: self.select_page(self.settings_index),
                            manage_accounts=self.manage_accounts, defer_navigation=defer_navigation)
        self.side.account_button.setEnabled(self._service_ready)
        row.addWidget(self.side)
        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(0)
        self.top = Topbar()
        content.addWidget(self.top)
        self.pages = QStackedWidget()
        content.addWidget(self.pages, 1)
        row.addLayout(content, 1)
        self.setCentralWidget(root)
        self._loaded_pages = {}
        # Keep sidebar indices stable while creating only the page being opened.
        for _ in self.specs:
            self.pages.addWidget(QWidget())
        self.toast_label = QLabel(self)
        self.toast_label.setObjectName("desktopToast")
        self.toast_label.setWordWrap(True)
        self.toast_label.hide()
        self.toast_timer = QTimer(self)
        self.toast_timer.setSingleShot(True)
        self.toast_timer.timeout.connect(self.toast_label.hide)
        self.select_page(0)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(2000)
        self.wheel_guard = theme.WheelGuard(self)
        application.installEventFilter(self.wheel_guard)
        self.search_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self.search_shortcut.activated.connect(self.side.search.setFocus)
        self.statusBar().showMessage("就绪 · 数据保存在本机" if self._service_ready else "正在启动本机服务…")
        self.startup_timer = QTimer(self)
        self.startup_timer.setInterval(30)
        self.startup_timer.timeout.connect(self.service_status)
        if service is not None:
            self.startup_timer.start()
        self._resize_handles = install_resize_handles(self)

    def select_page(self, index):
        if not hasattr(self, "pages") or not 0 <= index < self.pages.count(): return
        if index not in self._loaded_pages:
            page = self.specs[index][3]()
            page.setProperty("pageSurface", True)
            if page.layout():
                page.layout().setContentsMargins(16, 16, 16, 16)
                page.layout().setSpacing(12)
            for label in page.findChildren(QLabel, "pageTitle"): label.hide()
            placeholder = self.pages.widget(index)
            self.pages.removeWidget(placeholder)
            self.pages.insertWidget(index, page)
            placeholder.deleteLater()
            self._loaded_pages[index] = page
        self.pages.widget(index).setEnabled(self._service_ready or index == self.settings_index)
        self.pages.setCurrentIndex(index)
        self.side.select(index)
        name, group, icon, factory = self.specs[index]
        self.top.refresh(group, name)
        activate = getattr(self.pages.currentWidget(), "on_activate", None)
        if activate and self._service_ready: activate()

    def service_status(self):
        if self._service_ready or self._startup_failed:
            return
        if self.service.error:
            self._startup_failed = True
            self.startup_timer.stop()
            self.show_error(self.service.error)
            self.statusBar().showMessage(self.service.error)
            if self.on_startup_error:
                self.on_startup_error(self.service.error)
        elif self.service.ready.is_set():
            self.startup_timer.stop()
            self._service_ready = True
            self.side.account_button.setEnabled(True)
            for page in self._loaded_pages.values():
                page.setEnabled(True)
            self.statusBar().showMessage("就绪 · 数据保存在本机")
            activate = getattr(self.pages.currentWidget(), "on_activate", None)
            if activate:
                activate()
            if self.on_ready:
                self.on_ready()

    def poll(self):
        if not self._service_ready:
            return
        function = getattr(self.pages.currentWidget(), "poll", None)
        if function: function()

    def manage_accounts(self):
        if not self._service_ready:
            self.toast("本机服务启动后即可管理平台账号。")
            return
        for page in self._loaded_pages.values():
            pending = getattr(page, "has_pending_account_operation", None)
            if pending and pending():
                self.toast("正在保存或启动任务，请稍后再切换账号。")
                return
        from .account_manager_dialog import AccountManagerDialog
        AccountManagerDialog(self.api, self).exec()
        for page in self._loaded_pages.values():
            refresh_accounts = getattr(page, "refresh_accounts", None)
            if refresh_accounts:
                refresh_accounts()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.service is not None and not self._service_start_scheduled:
            self._service_start_scheduled = True
            QTimer.singleShot(0, self.start_service)

    def start_service(self):
        if not self._closing and self.isVisible():
            self.service.start()

    def apply_theme(self, name):
        theme.apply_theme(name)
        self.side.refresh_icons()
        page_name, group, icon, factory = self.specs[self.pages.currentIndex()]
        self.top.refresh(group, page_name)
        settings_page = self._loaded_pages.get(self.settings_index)
        if settings_page is not None:
            settings_page.theme.setCurrentIndex(1 if name == "dark" else 0)

    def toggle_theme(self):
        name = "light" if theme.is_dark() else "dark"
        save_settings({"theme": name})
        self.apply_theme(name)
        self.toast("已切换深色" if name == "dark" else "已切换浅色")

    def toast(self, message, error=False):
        self.toast_label.setProperty("error", error)
        self.toast_label.style().unpolish(self.toast_label)
        self.toast_label.style().polish(self.toast_label)
        self.toast_label.setText(message)
        self.toast_label.setFixedWidth(min(580, max(280, self.width() - 260)))
        self.toast_label.adjustSize()
        self.toast_label.move((self.width() - self.toast_label.width()) // 2,
                              self.height() - self.toast_label.height() - 42)
        self.toast_label.show()
        self.toast_label.raise_()
        self.toast_timer.start(7000 if error else 2600)

    def show_error(self, message):
        self.statusBar().showMessage(message, 15000)
        self.toast(message, error=True)

    def toggle_max_restore(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()
        self.top.controls.set_maximized(self.isMaximized())

    def showEvent(self, event):
        super().showEvent(event)
        apply_round_corners(self)
        if self.on_shown:
            callback, self.on_shown = self.on_shown, None
            callback()

    def resizeEvent(self, event):
        if hasattr(self, "side"): self.side.setFixedWidth(200 if self.width() < 1040 else 228)
        super().resizeEvent(event)

    def closeEvent(self, event: QCloseEvent):
        self._closing = True
        self.timer.stop()
        self.startup_timer.stop()
        QApplication.instance().removeEventFilter(self.wheel_guard)
        if self.on_close: self.on_close()
        super().closeEvent(event)

def run_app_window(url, title=WINDOW_TITLE, *, on_close=None, service=None, on_shown=None, on_ready=None, on_error=None):
    application = QApplication.instance() or QApplication(sys.argv[:1])
    application.setApplicationName("MultiPlatformToolkit")
    application.setOrganizationName("MultiPlatformToolkit")
    application.setFont(QFont("Microsoft YaHei UI", 10))
    window = DesktopWindow(url, on_close=on_close, service=service, on_shown=on_shown,
                           on_ready=on_ready, on_error=on_error,
                           defer_navigation=True)
    window.setWindowTitle(WINDOW_TITLE)
    window.show()
    return application.exec()
