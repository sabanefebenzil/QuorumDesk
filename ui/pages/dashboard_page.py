from datetime import datetime
from typing import Any, Callable, Dict

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon as FIF,
    IconWidget,
    IndeterminateProgressBar,
    LargeTitleLabel,
    LineEdit,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
    ToolButton,
    ToolTipFilter,
    ToolTipPosition,
    TransparentToolButton,
)


class MetricCard(CardWidget):
    """Windows 11 4px grid uyumlu, Fluent outline ikonlu KPI durum kartı."""

    def __init__(self, icon: FIF, title: str, initial_value: str = "-", parent=None) -> None:
        super().__init__(parent)
        self.setFixedHeight(76)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)

        self.iconWidget = IconWidget(icon, self)
        self.iconWidget.setFixedSize(16, 16)

        self.titleLabel = CaptionLabel(title, self)
        self.titleLabel.setTextColor(QColor("#606060"), QColor("#a6a6a6"))

        top_row.addWidget(self.iconWidget, 0, Qt.AlignmentFlag.AlignVCenter)
        top_row.addWidget(self.titleLabel, 1, Qt.AlignmentFlag.AlignVCenter)

        self.valueLabel = StrongBodyLabel(initial_value, self)

        layout.addLayout(top_row)
        layout.addWidget(self.valueLabel)

    def set_value(self, text: str) -> None:
        self.valueLabel.setText(text)


class DashboardPage(QWidget):
    """Mica arka planı şeffaf yansıtan, Windows 11 native Kontrol Paneli."""

    startRequested = Signal()
    stopRequested = Signal()
    copyLinkRequested = Signal(str)

    _STATUS_DOT_COLORS: Dict[str, str] = {
        "idle": "#8a8a8a",
        "active": "#10b981",
        "recording": "#ef4444",
        "busy": "#f59e0b",
    }

    def __init__(self, translator: Callable[..., str], parent=None) -> None:
        super().__init__(parent)
        self.t = translator
        self._current_link = ""

        self.setObjectName("dashboardPage")
        self.setStyleSheet("QWidget#dashboardPage { background: transparent; }")

        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(16)

        # 1. Sayfa Başlığı (Title Large + Subtitle)
        header = QVBoxLayout()
        header.setContentsMargins(0, 0, 0, 4)
        header.setSpacing(4)

        self.titleLabel = LargeTitleLabel(self.t("nav_dashboard"), self)
        self.subtitleLabel = BodyLabel(self.t("app_subtitle"), self)
        self.subtitleLabel.setTextColor(QColor("#606060"), QColor("#a6a6a6"))

        header.addWidget(self.titleLabel)
        header.addWidget(self.subtitleLabel)
        root.addLayout(header)

        # 2. Hero Kontrol Kartı (Durum Özeti + Başlat/Durdur + Fluent ProgressBar)
        self.heroCard = CardWidget(self)
        hero_outer = QVBoxLayout(self.heroCard)
        hero_outer.setContentsMargins(0, 0, 0, 0)
        hero_outer.setSpacing(0)

        hero_body = QHBoxLayout()
        hero_body.setContentsMargins(20, 16, 20, 16)
        hero_body.setSpacing(16)

        # Sol: Durum Noktası + Başlık + Alt Metin (Platform / Geri Sayım)
        status_wrap = QHBoxLayout()
        status_wrap.setSpacing(12)

        self.statusDot = QFrame(self.heroCard)
        self.statusDot.setFixedSize(12, 12)
        self._set_dot_color("idle")

        status_text_col = QVBoxLayout()
        status_text_col.setSpacing(2)

        self.heroStatusLabel = SubtitleLabel(self.t("status_idle"), self.heroCard)
        self.heroSubLabel = CaptionLabel(self.t("no_active_link"), self.heroCard)
        self.heroSubLabel.setTextColor(QColor("#606060"), QColor("#a6a6a6"))

        status_text_col.addWidget(self.heroStatusLabel)
        status_text_col.addWidget(self.heroSubLabel)

        status_wrap.addWidget(self.statusDot, 0, Qt.AlignmentFlag.AlignVCenter)
        status_wrap.addLayout(status_text_col)
        hero_body.addLayout(status_wrap, 1)

        # Sağ: Accent Başlat & Standard Durdur Butonları
        self.startBtn = PrimaryPushButton(FIF.PLAY, self.t("btn_start"), self.heroCard)
        self.startBtn.setMinimumWidth(168)
        self.startBtn.setFixedHeight(36)
        self.startBtn.clicked.connect(self.startRequested.emit)

        self.stopBtn = PushButton(FIF.POWER_BUTTON, self.t("btn_stop"), self.heroCard)
        self.stopBtn.setMinimumWidth(112)
        self.stopBtn.setFixedHeight(36)
        self.stopBtn.setEnabled(False)
        self.stopBtn.clicked.connect(self.stopRequested.emit)

        hero_body.addWidget(self.startBtn)
        hero_body.addWidget(self.stopBtn)
        hero_outer.addLayout(hero_body)

        # Geçiş anlarında çalışan ince Windows 11 ilerleme çubuğu
        self.progressBar = IndeterminateProgressBar(self.heroCard)
        self.progressBar.setFixedHeight(3)
        self.progressBar.stop()
        self.progressBar.hide()
        hero_outer.addWidget(self.progressBar)

        root.addWidget(self.heroCard)

        # 3. 3x2 KPI Metrik Izgarası
        metrics_grid = QGridLayout()
        metrics_grid.setContentsMargins(0, 0, 0, 0)
        metrics_grid.setHorizontalSpacing(12)
        metrics_grid.setVerticalSpacing(12)

        metric_defs = [
            ("status", FIF.INFO, "badge_status", 0, 0),
            ("platform", FIF.GLOBE, "badge_platform", 0, 1),
            ("participants", FIF.PEOPLE, "badge_participants", 0, 2),
            ("recording", FIF.VIDEO, "badge_recording", 1, 0),
            ("webrtc", FIF.WIFI, "badge_webrtc", 1, 1),
            ("portal", FIF.SHARE, "badge_portal", 1, 2),
        ]
        self.metricCards: Dict[str, MetricCard] = {}
        for key, icon, title_key, row, col in metric_defs:
            card = MetricCard(icon, self.t(title_key), "-", self)
            metrics_grid.addWidget(card, row, col)
            metrics_grid.setColumnStretch(col, 1)
            self.metricCards[key] = card

        root.addLayout(metrics_grid)

        # 4. Aktif Toplantı Bağlantısı Kartı
        self.linkCard = CardWidget(self)
        link_layout = QVBoxLayout(self.linkCard)
        link_layout.setContentsMargins(16, 12, 16, 14)
        link_layout.setSpacing(8)

        link_header = QHBoxLayout()
        link_header.setSpacing(8)
        link_icon = IconWidget(FIF.LINK, self.linkCard)
        link_icon.setFixedSize(16, 16)
        link_title = StrongBodyLabel(self.t("section_live_link"), self.linkCard)
        link_header.addWidget(link_icon)
        link_header.addWidget(link_title)
        link_header.addStretch(1)
        link_layout.addLayout(link_header)

        link_row = QHBoxLayout()
        link_row.setSpacing(8)

        self.linkEdit = LineEdit(self.linkCard)
        self.linkEdit.setReadOnly(True)
        self.linkEdit.setPlaceholderText(self.t("no_active_link"))

        self.copyBtn = PushButton(FIF.COPY, self.t("btn_copy"), self.linkCard)
        self.copyBtn.setEnabled(False)
        self.copyBtn.clicked.connect(self._on_copy_clicked)

        self.openLinkBtn = ToolButton(FIF.GLOBE, self.linkCard)
        self.openLinkBtn.setEnabled(False)
        self.openLinkBtn.setToolTip("Tarayıcıda aç / Open in browser")
        self.openLinkBtn.installEventFilter(
            ToolTipFilter(self.openLinkBtn, 300, ToolTipPosition.TOP)
        )
        self.openLinkBtn.clicked.connect(self._on_open_link_clicked)

        link_row.addWidget(self.linkEdit, 1)
        link_row.addWidget(self.copyBtn)
        link_row.addWidget(self.openLinkBtn)
        link_layout.addLayout(link_row)

        root.addWidget(self.linkCard)

        # 5. Canlı İşlem Günlüğü Kartı (Kalan tüm dikey alanı doldurur)
        self.logCard = CardWidget(self)
        log_layout = QVBoxLayout(self.logCard)
        log_layout.setContentsMargins(16, 12, 16, 14)
        log_layout.setSpacing(8)

        log_header = QHBoxLayout()
        log_header.setSpacing(8)
        log_icon = IconWidget(FIF.DOCUMENT, self.logCard)
        log_icon.setFixedSize(16, 16)
        log_title = StrongBodyLabel(self.t("section_logs"), self.logCard)

        self.clearLogBtn = TransparentToolButton(FIF.DELETE, self.logCard)
        self.clearLogBtn.setToolTip("Günlüğü temizle / Clear log")
        self.clearLogBtn.installEventFilter(
            ToolTipFilter(self.clearLogBtn, 300, ToolTipPosition.TOP)
        )
        self.clearLogBtn.clicked.connect(self.clear_logs)

        log_header.addWidget(log_icon)
        log_header.addWidget(log_title)
        log_header.addStretch(1)
        log_header.addWidget(self.clearLogBtn)
        log_layout.addLayout(log_header)

        self.logBox = PlainTextEdit(self.logCard)
        self.logBox.setReadOnly(True)
        mono = QFont("Cascadia Mono", 10)
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.logBox.setFont(mono)
        log_layout.addWidget(self.logBox, 1)

        root.addWidget(self.logCard, 1)

    # ------------------------------------------------------------------
    # Dışarıdan (QuorumDeskWindow) Çağrılan Güncelleme Metodları
    # ------------------------------------------------------------------
    def _set_dot_color(self, mode: str) -> None:
        color = self._STATUS_DOT_COLORS.get(mode, self._STATUS_DOT_COLORS["idle"])
        self.statusDot.setStyleSheet(f"background-color: {color}; border-radius: 6px;")

    def update_state(self, state: Dict[str, Any]) -> None:
        st_key = state.get("status", "status_idle")
        rec_key = state.get("recording", "status_rec_off")
        platform = str(state.get("platform", "-"))

        st_text = self.t(st_key)
        self.heroStatusLabel.setText(st_text)

        self.metricCards["status"].set_value(st_text)
        self.metricCards["platform"].set_value(platform)
        self.metricCards["participants"].set_value(str(state.get("participants", 0)))
        self.metricCards["recording"].set_value(self.t(rec_key))
        self.metricCards["webrtc"].set_value(self.t(state.get("webrtc", "status_disconnected")))
        self.metricCards["portal"].set_value(self.t(state.get("portal", "status_disconnected")))

        # Durum noktası & ilerleme çubuğu davranışı
        is_busy = st_key in (
            "status_starting",
            "status_waiting_net",
            "status_renewing",
            "status_stopping",
        )
        if rec_key != "status_rec_off":
            self._set_dot_color("recording")
        elif st_key == "status_active":
            self._set_dot_color("active")
        elif is_busy:
            self._set_dot_color("busy")
        else:
            self._set_dot_color("idle")

        if is_busy:
            self.progressBar.show()
            self.progressBar.start()
        else:
            self.progressBar.stop()
            self.progressBar.hide()

        # Aktif toplantı bağlantısı
        raw_link = (state.get("link") or "").strip()
        self._current_link = raw_link
        has_link = raw_link.startswith(("http://", "https://"))
        self.linkEdit.setText(raw_link if raw_link else "")
        self.copyBtn.setEnabled(bool(raw_link))
        self.openLinkBtn.setEnabled(has_link)

        # Alt bilgi (geri sayım yoksa platform veya link bilgisini göster)
        if st_key == "status_active" and raw_link:
            self.heroSubLabel.setText(f"{platform}  •  {raw_link}")
        elif st_key == "status_idle":
            self.heroSubLabel.setText(f"{platform}  •  {self.t('no_active_link')}")
        else:
            self.heroSubLabel.setText(platform)

        if st_key == "status_idle":
            self.set_running(False)

    def set_running(self, running: bool) -> None:
        self.startBtn.setEnabled(not running)
        self.stopBtn.setEnabled(running)

    def set_countdown(self, seconds: int) -> None:
        if seconds > 0:
            self.heroSubLabel.setText(self.t("countdown_label", sec=seconds))
            self.stopBtn.setEnabled(True)
            self._set_dot_color("busy")
        else:
            self._set_dot_color("idle")

    def append_log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.logBox.appendPlainText(f"[{stamp}] {message}")
        sb = self.logBox.verticalScrollBar()
        sb.setValue(sb.maximum())

    def clear_logs(self) -> None:
        self.logBox.clear()

    def _on_copy_clicked(self) -> None:
        if self._current_link:
            self.copyLinkRequested.emit(self._current_link)

    def _on_open_link_clicked(self) -> None:
        if self._current_link.startswith(("http://", "https://")):
            QDesktopServices.openUrl(QUrl(self._current_link))