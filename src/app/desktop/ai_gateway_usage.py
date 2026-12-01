"""Local gateway usage dashboard using aggregated metadata only."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QComboBox, QDialog, QDoubleSpinBox, QFormLayout,
    QGridLayout, QHBoxLayout, QPushButton, QScrollArea, QTabWidget,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .task_components import Card, label
from .theme import color


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else 0
    except (ValueError, TypeError):
        return 0


def tokens(value):
    value = number(value)
    for divisor, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if abs(value) >= divisor:
            return f"{value / divisor:,.2f}".rstrip("0").rstrip(".") + suffix
    return f"{value:,.0f}"


def money(value):
    return "未配置" if value is None else "$" + f"{number(value):,.4f}"


def duration(value):
    return f"{number(value) / 1000:,.2f}s"


def clock_text(value):
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if when.tzinfo is not None:
            when = when.astimezone(timezone(timedelta(hours=8)))
        return when.strftime("%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        return str(value or "—")


class Metric(Card):
    def __init__(self, title):
        super().__init__(title)
        self.value = label("—")
        self.value.setProperty("role", "stat")
        self.detail = label("等待统计", muted=True)
        self.detail.setMinimumHeight(34)
        self.content.addWidget(self.value)
        self.content.addWidget(self.detail)

    def display(self, value, detail):
        self.value.setText(str(value))
        self.detail.setText(detail)


class TokenTrend(QWidget):
    """Theme-aware chart without a browser or a plotting dependency."""
    series = (("input", "输入（不含缓存）", "#437fe5"),
              ("output_tokens", "输出", "#25b58b"),
              ("cache_read_tokens", "缓存读取", "#14a9c5"),
              ("cache_creation_tokens", "缓存创建", "#f0a025"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []
        self.setMinimumHeight(270)
        self.setMouseTracking(True)
        self.setAccessibleName("Token 使用趋势")

    @staticmethod
    def count(row, field):
        if field == "input":
            return max(0, number(row.get("input_tokens")) - number(row.get("cache_read_tokens")) -
                       number(row.get("cache_creation_tokens")))
        return number(row.get(field))

    def set_rows(self, rows):
        self.rows = list(rows or [])
        self.update()

    def plot_rect(self):
        return QRectF(58, 48, max(1, self.width() - 80), max(1, self.height() - 86))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(self.font())
        plot = self.plot_rect()
        legend_x = plot.left()
        for _, title, stroke in self.series:
            painter.setPen(QPen(QColor(stroke), 3))
            painter.drawLine(QPointF(legend_x, 17), QPointF(legend_x + 14, 17))
            painter.setPen(QColor(color("muted")))
            painter.drawText(QRectF(legend_x + 20, 6, 125, 23), title)
            legend_x += 146 if title.startswith("输入") else 106
        maximum = max((self.count(row, field) for row in self.rows
                       for field, _, _ in self.series), default=0)
        if not self.rows or maximum <= 0:
            painter.setPen(QColor(color("muted")))
            painter.drawText(plot, Qt.AlignmentFlag.AlignCenter, "暂无 Token 用量记录")
            return
        maximum *= 1.12
        for tick in range(5):
            y = plot.bottom() - plot.height() * tick / 4
            painter.setPen(QPen(QColor(color("border")), 1))
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(QColor(color("muted")))
            painter.drawText(QRectF(0, y - 9, plot.left() - 8, 20),
                             Qt.AlignmentFlag.AlignRight, tokens(maximum * tick / 4))
        count = len(self.rows)
        for field, _, stroke in self.series:
            path = QPainterPath()
            for index, row in enumerate(self.rows):
                x = plot.left() + plot.width() * index / max(1, count - 1)
                y = plot.bottom() - self.count(row, field) / maximum * plot.height()
                path.moveTo(x, y) if index == 0 else path.lineTo(x, y)
                if count == 1:
                    painter.setPen(QPen(QColor(stroke), 5))
                    painter.drawPoint(QPointF(x, y))
            painter.setPen(QPen(QColor(stroke), 2.3))
            painter.drawPath(path)
        step = max(1, math.ceil(count / max(2, int(plot.width() / 105))))
        for index in sorted({*range(0, count, step), count - 1}):
            x = plot.left() + plot.width() * index / max(1, count - 1)
            bucket = str(self.rows[index].get("bucket", ""))
            text = bucket[5:10] + (" " + bucket[11:16] if len(bucket) > 10 else "")
            painter.setPen(QColor(color("muted")))
            painter.drawText(QRectF(x - 46, plot.bottom() + 10, 92, 21),
                             Qt.AlignmentFlag.AlignCenter, text)

    def mouseMoveEvent(self, event):
        plot = self.plot_rect()
        if self.rows and plot.contains(event.position()):
            index = round((event.position().x() - plot.left()) / plot.width() * (len(self.rows) - 1))
            row = self.rows[max(0, min(index, len(self.rows) - 1))]
            self.setToolTip(str(row.get("bucket", "")) + "\n" + "\n".join(
                f"{title}：{self.count(row, field):,.0f}" for field, title, _ in self.series) +
                f"\n缓存命中率：{number(row.get('cache_hit_rate')):.1%}")
        else:
            self.setToolTip("")
        super().mouseMoveEvent(event)


class PricingDialog(QDialog):
    def __init__(self, api, models, saved, parent):
        super().__init__(parent)
        self.api, self.saved = api, saved
        self.prices = {}
        self.loading = self.closed = False
        self.setWindowTitle("模型参考单价")
        self.setMinimumWidth(460)
        box = QVBoxLayout(self)
        box.addWidget(label("按每百万 Token 的美元单价计算参考费用。仅影响保存后的调用，不代表平台账单或余额。", muted=True))
        form = QFormLayout()
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.addItems(sorted(set(str(value) for value in models if value)))
        self.model.setMinimumContentsLength(25)
        self.model.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        form.addRow("完整模型 ID", self.model)
        self.rates = {}
        for key, title in (("input", "普通输入"), ("output", "输出"),
                           ("cache_read", "缓存读取"), ("cache_creation", "缓存创建")):
            field = QDoubleSpinBox()
            field.setDecimals(6)
            field.setRange(-1, 1_000_000)
            field.setSingleStep(0.1)
            field.setSpecialValueText("未配置")
            field.setValue(-1)
            field.setSuffix(" USD / M")
            self.rates[key] = field
            form.addRow(title, field)
        box.addLayout(form)
        box.addWidget(label("0 表示免费，未配置表示未知。输入单价仅用于不含缓存的部分；缓存单独计价。", muted=True))
        self.status = label("正在读取参考单价…", muted=True)
        box.addWidget(self.status)
        row = QHBoxLayout()
        self.save_button = QPushButton("保存参考单价")
        self.save_button.setProperty("variant", "primary")
        self.save_button.clicked.connect(self.save)
        close = QPushButton("关闭")
        close.clicked.connect(self.reject)
        row.addWidget(self.save_button)
        row.addStretch()
        row.addWidget(close)
        box.addLayout(row)
        self.model.currentTextChanged.connect(self.model_changed)
        self.finished.connect(lambda *_: setattr(self, "closed", True))
        self.set_busy(True)
        api.get("/ai-gateway/api/usage/pricing", self.loaded, quiet=True, error=self.failed,
                done=lambda: self.set_busy(False))

    def set_busy(self, busy):
        if self.closed:
            return
        self.loading = busy
        self.save_button.setEnabled(not busy)
        self.model.setEnabled(not busy)
        for field in self.rates.values():
            field.setEnabled(not busy)

    def loaded(self, data):
        if self.closed:
            return
        self.prices = {row["model"]: row for row in data.get("models", [])}
        selected = self.model.currentText()
        known = {self.model.itemText(index) for index in range(self.model.count())}
        for model in sorted(set(self.prices) - known):
            self.model.addItem(model)
        self.model.setCurrentText(selected or (self.model.itemText(0) if self.model.count() else ""))
        self.model_changed()
        self.status.setText("填写完整模型 ID 与对应参考单价。未配置的费用显示为未知。")

    def model_changed(self, *_):
        row = self.prices.get(self.model.currentText().strip(), {})
        for key, field in self.rates.items():
            field.setValue(-1 if row.get(key) is None else number(row[key]))

    def save(self):
        if self.loading or self.closed:
            return
        model = self.model.currentText().strip()
        if "/" not in model or not all(model.split("/", 1)):
            self.status.setText("请填写带平台前缀的完整模型 ID，例如 workbuddy/default。")
            return
        body = {"model": model, **{key: None if field.value() < 0 else field.value()
                                   for key, field in self.rates.items()}}
        self.set_busy(True)
        self.status.setText("正在保存参考单价…")
        self.api.call("PUT", "/ai-gateway/api/usage/pricing", self.stored, body=body,
                      quiet=True, error=self.failed, done=lambda: self.set_busy(False))

    def stored(self, data):
        if self.closed:
            return
        self.loaded(data)
        self.status.setText("参考单价已保存，将用于后续调用的费用估算。")
        self.saved()

    def failed(self, _message):
        if not self.closed:
            self.status.setText("参考单价读取或保存失败，请检查本机服务后重试。")


class GatewayUsagePanel(QWidget):
    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        self.active = self.initialized = self.loading = False
        self.generation = 0
        self.data = self.pricing_dialog = None
        self.catalog_models = []
        self.metric_columns = 0
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        content = QWidget()
        scroll.setWidget(content)
        outer.addWidget(scroll)
        box = QVBoxLayout(content)
        box.setContentsMargins(16, 16, 16, 16)
        box.setSpacing(12)
        header = QHBoxLayout()
        header.addWidget(label("反代用量统计", section=True), 1)
        self.refresh_button = QPushButton("刷新统计")
        self.refresh_button.clicked.connect(self.refresh)
        header.addWidget(self.refresh_button)
        box.addLayout(header)
        controls = QHBoxLayout()
        controls.addWidget(label("时间范围"))
        self.range = QComboBox()
        for title, value in (("今天", 1), ("近 7 天", 7), ("近 30 天", 30), ("近 90 天", 90)):
            self.range.addItem(title, value)
        self.range.setCurrentIndex(1)
        controls.addWidget(self.range)
        controls.addWidget(label("粒度"))
        self.granularity = QComboBox()
        self.granularity.addItem("按天", "day")
        self.granularity.addItem("按小时", "hour")
        controls.addWidget(self.granularity)
        controls.addStretch()
        price_button = QPushButton("配置参考单价")
        price_button.clicked.connect(self.edit_pricing)
        controls.addWidget(price_button)
        box.addLayout(controls)
        self.range.currentIndexChanged.connect(self.filters_changed)
        self.granularity.currentIndexChanged.connect(self.filters_changed)
        self.status = label("打开此页后读取本机统计。", muted=True)
        box.addWidget(self.status)
        self.grid = QGridLayout()
        self.grid.setSpacing(12)
        self.metrics = {key: Metric(title) for key, title in (
            ("today_tokens", "今日 Token"), ("lifetime_tokens", "累计 Token"),
            ("today_requests", "今日请求"), ("period_requests", "范围内请求"),
            ("rate", "最近一分钟"), ("latency", "平均响应"),
            ("cost", "今日参考费用"), ("cache", "范围内缓存命中率"))}
        self.reflow_metrics(4)
        box.addLayout(self.grid)
        self.tabs = QTabWidget()
        self.trend = TokenTrend()
        trend_tab = QWidget()
        trend_box = QVBoxLayout(trend_tab)
        trend_box.addWidget(self.trend)
        trend_box.addWidget(label("输入包含缓存；图中普通输入与缓存拆开显示，避免重复计数。悬停曲线可查看精确数量。", muted=True))
        self.tabs.addTab(trend_tab, "Token 趋势")
        self.providers = self.table(["平台", "请求", "输入", "输出", "缓存读取", "缓存创建", "总 Token", "参考费用"])
        self.tabs.addTab(self.providers, "按平台")
        self.models = self.table(["模型", "请求", "输入", "输出", "缓存读取", "缓存创建", "总 Token", "参考费用"])
        self.tabs.addTab(self.models, "按模型")
        self.recent = self.table(["时间（北京时间）", "模型", "状态", "用量来源", "输入", "输出", "缓存", "耗时", "参考费用"])
        self.tabs.addTab(self.recent, "最近调用")
        self.tabs.setMinimumHeight(345)
        box.addWidget(self.tabs)
        self.note = label("统计仅记录请求元数据；上游未提供用量时会标明估算或未知。费用使用调用时已配置的参考单价。", muted=True)
        box.addWidget(self.note)
        box.addStretch()
        self.timer = QTimer(self)
        self.timer.setInterval(15000)
        self.timer.timeout.connect(self.auto_refresh)

    @staticmethod
    def table(headers):
        table = QTreeWidget()
        table.setRootIsDecorated(False)
        table.setAlternatingRowColors(True)
        table.setHeaderLabels(headers)
        table.setColumnWidth(0, 230)
        table.setMinimumHeight(260)
        return table

    def reflow_metrics(self, columns):
        if columns == self.metric_columns:
            return
        for metric in self.metrics.values():
            self.grid.removeWidget(metric)
        for index, metric in enumerate(self.metrics.values()):
            self.grid.addWidget(metric, index // columns, index % columns)
        for index in range(4):
            self.grid.setColumnStretch(index, int(index < columns))
        self.metric_columns = columns

    def resizeEvent(self, event):
        self.reflow_metrics(2 if self.width() < 1000 else 4)
        super().resizeEvent(event)

    def set_active(self, active):
        was_active = self.active
        self.active = bool(active)
        if active:
            if (not was_active or not self.initialized) and not self.loading:
                self.refresh()
            if self.isVisible():
                self.timer.start()
        else:
            self.timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        if self.active:
            self.timer.start()
            if not self.loading:
                self.refresh()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def auto_refresh(self):
        if self.active and self.isVisible() and not self.loading:
            self.refresh()

    def filters_changed(self, *_):
        if self.active or self.initialized:
            self.refresh(force=True)

    def refresh(self, *_args, force=False):
        if self.loading and not force:
            return
        self.generation += 1
        generation = self.generation
        self.loading = True
        self.refresh_button.setEnabled(False)
        self.status.setText("正在读取用量统计…")
        params = {"days": self.range.currentData(), "granularity": self.granularity.currentData()}
        self.api.get("/ai-gateway/api/usage", lambda data: self.loaded(data, generation),
                     params=params, quiet=True, error=lambda message: self.failed(message, generation),
                     done=lambda: self.finished(generation))

    def finished(self, generation):
        if generation == self.generation:
            self.loading = False
            self.refresh_button.setEnabled(True)

    def failed(self, _message, generation):
        if generation != self.generation:
            return
        self.status.setText("统计读取失败，请检查本机服务后重试。" + (" 当前保留上次结果。" if self.data else ""))

    def loaded(self, data, generation):
        if generation != self.generation:
            return
        self.data, self.initialized = data, True
        today, lifetime, period = (data.get(key) or {} for key in ("today", "lifetime", "period"))
        for key, row in (("today_tokens", today), ("lifetime_tokens", lifetime)):
            self.metrics[key].display(tokens(row.get("total_tokens")),
                f"输入 {tokens(row.get('input_tokens'))} / 输出 {tokens(row.get('output_tokens'))}\n"
                f"缓存读取 {tokens(row.get('cache_read_tokens'))} / 创建 {tokens(row.get('cache_creation_tokens'))}")
            self.metrics[key].setToolTip(f"总量 {number(row.get('total_tokens')):,.0f} Token；推理 {number(row.get('reasoning_tokens')):,.0f} Token（包含在输出中）")
        self.metrics["today_requests"].display(tokens(today.get("requests")),
            f"累计 {int(number(lifetime.get('requests'))):,} 次请求")
        self.metrics["period_requests"].display(tokens(period.get("requests")),
            f"成功 {tokens(period.get('successful_requests'))} / 失败 {tokens(period.get('failed_requests'))} / 取消 {tokens(period.get('cancelled_requests'))}")
        self.metrics["rate"].display(f"{tokens(data.get('rpm'))} RPM", f"{tokens(data.get('tpm'))} TPM · 近 60 秒开始且已结束")
        self.metrics["latency"].display(duration(period.get("avg_duration_ms")), "范围内请求的完整处理耗时")
        self.metrics["cost"].display(money(today.get("cost_usd")),
            f"累计参考 {money(lifetime.get('cost_usd'))} · USD\n"
            f"今日已计价 {tokens(today.get('priced_requests'))} / 未计价 {tokens(today.get('unpriced_requests'))} 次")
        self.metrics["cache"].display(f"{number(period.get('cache_hit_rate')):.1%}", "缓存读取 Token / 输入 Token")
        self.trend.set_rows(data.get("trend") or [])
        for table, rows, name in ((self.providers, data.get("by_provider") or [], "provider"),
                                  (self.models, data.get("by_model") or [], "model")):
            table.clear()
            for row in rows:
                item = QTreeWidgetItem([str(row.get(name, "—")), tokens(row.get("requests")),
                    *[tokens(row.get(key)) for key in ("input_tokens", "output_tokens", "cache_read_tokens",
                                                      "cache_creation_tokens", "total_tokens")], money(row.get("cost_usd"))])
                item.setToolTip(7, f"已计价 {tokens(row.get('priced_requests'))} 次 / 未计价 {tokens(row.get('unpriced_requests'))} 次")
                table.addTopLevelItem(item)
        self.recent.clear()
        for row in data.get("recent") or []:
            source = {"upstream": "上游实测", "estimated": "本地估算", "unknown": "未知"}.get(row.get("usage_source"), "未知")
            state = {"success": "成功", "failed": "失败", "cancelled": "已取消"}.get(row.get("status"), "未知")
            unknown = row.get("usage_source") == "unknown"
            item = QTreeWidgetItem([clock_text(row.get("started_at")), str(row.get("model", "—")), state, source,
                "—" if unknown else tokens(row.get("input_tokens")), "—" if unknown else tokens(row.get("output_tokens")),
                "—" if unknown else tokens(row.get("cache_read_tokens")), duration(row.get("duration_ms")), money(row.get("cost_usd"))])
            item.setToolTip(6, f"缓存读取 {tokens(row.get('cache_read_tokens'))} / 创建 {tokens(row.get('cache_creation_tokens'))}；推理 {tokens(row.get('reasoning_tokens'))}")
            self.recent.addTopLevelItem(item)
        requests = int(number(period.get("requests")))
        self.status.setText((f"范围内 {requests:,} 次请求 · 北京时间（UTC+8） · 每 15 秒自动刷新" if requests else
                             "还没有调用记录。通过统一反代发起请求后，这里会显示用量。"))
        self.note.setText(f"用量来源：上游实测 {tokens(period.get('measured_requests'))} 次 / 本地估算 {tokens(period.get('estimated_requests'))} 次 / 未知 {tokens(period.get('unknown_requests'))} 次。"
            "估算量不等同于平台实际计费量；费用按调用时参考单价计算，历史费用不会随单价修改重算。")

    def edit_pricing(self):
        if self.pricing_dialog is not None:
            self.pricing_dialog.raise_()
            self.pricing_dialog.activateWindow()
            return
        models = [*self.catalog_models,
                  *[row.get("model") for row in (self.data or {}).get("by_model", [])]]
        dialog = PricingDialog(self.api, models, lambda: self.refresh(force=True), self)
        self.pricing_dialog = dialog
        dialog.finished.connect(lambda *_: setattr(self, "pricing_dialog", None))
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()
