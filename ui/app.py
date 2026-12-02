import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices, QIcon
from PySide6.QtWidgets import QApplication

from qfluentwidgets import (
    FluentIcon as FIF,
    FluentWindow,
    InfoBar,
    InfoBarPosition,
    NavigationItemPosition,
)

from core.config import ConfigManager
from core.i18n import I18nManager
from core.paths import APP_NAME, APP_VERSION, get_data_dir, get_icon_path
from core.providers import ProviderManager
from core.shutdown_guard import (
    WM_ENDSESSION,
    WM_QUERYENDSESSION,
    extract_win32_message_info,
    handle_windows_shutdown,
    install_console_shutdown_handler,
    notify_windows_endsession,
)
from core.system import check_github_update, open_folder, set_windows_startup
from engine.automation import (
    AutomationEngine,
    TelegramRemoteController,
    open_account_setup_browser,
)
from integrations.portal_client import PortalClient
from integrations.telegram_bot import TelegramBotClient
from ui.fluent_cards import apply_fluent_theme
from ui.pages import (
    AboutPage,
    AccountsPage,
    DashboardPage,
    IntegrationsPage,
    MeetingPage,
    SettingsPage,
    WhitelistPage,
)


class QuorumDeskWindow(FluentWindow):
    """Windows 11 Mica & WinUI 3 NavigationView tabanlı ana QuorumDesk penceresi."""

    _active_instance: Optional["QuorumDeskWindow"] = None

    logSignal = Signal(str)
    stateSignal = Signal(dict)
    infoBarSignal = Signal(str, str, str)   # (kind, title, content)
    whitelistPulledSignal = Signal(list)
    updateFoundSignal = Signal(str, str)    # (version, url)
    setupFinishedSignal = Signal()
    configChangedSignal = Signal()

    def __init__(self, autostart_arg: bool = False) -> None:
        self.cfg = ConfigManager()
        self.i18n = I18nManager(self.cfg.get("language", "tr"))
        self.providers = ProviderManager()
        self._autostart_arg = autostart_arg
        self._restarting = False
        self._closing = False
        self._close_deadline = 0.0
        self._setup_browser_open = False

        apply_fluent_theme(self.cfg.get("theme", "system"))

        super().__init__()
        QuorumDeskWindow._active_instance = self

        self._state: Dict[str, Any] = {
            "status": "status_idle",
            "platform": self._current_provider_name(),
            "participants": 0,
            "recording": "status_rec_off",
            "webrtc": "status_disconnected",
            "portal": "status_disconnected",
            "link": "",
        }
        self._update_url: Optional[str] = None
        self._update_version: Optional[str] = None
        self._countdown_remaining = 0

        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._on_countdown_tick)

        self.engine = AutomationEngine(
            config=self.cfg,
            providers=self.providers,
            on_log=self._on_engine_log,
            on_state=self._on_engine_state,
            can_start_cb=self._can_start_engine,
        )
        self.tg_remote = TelegramRemoteController(
            config=self.cfg,
            engine=self.engine,
            on_log=self._on_engine_log,
            on_config_changed=self.configChangedSignal.emit,
        )

        self._connect_internal_signals()
        self._init_window()
        self._init_pages()
        self._init_navigation()
        self._load_all_pages()

        self.dashboardPage.update_state(self._state)

        install_console_shutdown_handler(self.engine, on_log=self._on_engine_log)
        self.tg_remote.start()

        self._start_background_checks()
        self._maybe_start_countdown()

    def t(self, key: str, **kwargs) -> str:
        return self.i18n.t(key, **kwargs)

    def _current_provider_name(self) -> str:
        pid = self.cfg.get("provider_id", "google_meet")
        prov = self.providers.get(pid)
        return prov.get("name", pid) if prov else pid

    # ------------------------------------------------------------------
    # Pencere, Mica ve NavigationView Kurulumu
    # ------------------------------------------------------------------
    def _init_window(self) -> None:
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.resize(1160, 740)
        self.setMinimumSize(940, 640)

        icon_path = get_icon_path()
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

        try:
            self.setMicaEffectEnabled(True)
        except Exception:
            pass

        screen = QApplication.primaryScreen()
        if screen:
            geo = screen.availableGeometry()
            x = geo.x() + (geo.width() - self.width()) // 2
            y = geo.y() + (geo.height() - self.height()) // 2
            self.move(max(geo.x(), x), max(geo.y(), y))

    def _init_pages(self) -> None:
        self.dashboardPage = DashboardPage(self.t, self)
        self.accountsPage = AccountsPage(self.t, self)
        self.meetingPage = MeetingPage(self.t, self.providers.list_providers(), self)
        self.integrationsPage = IntegrationsPage(self.t, self)
        self.whitelistPage = WhitelistPage(self.t, self)
        self.settingsPage = SettingsPage(self.t, self.i18n.available_languages(), self)
        self.aboutPage = AboutPage(self.t, self)

        self.dashboardPage.startRequested.connect(self._handle_start)
        self.dashboardPage.stopRequested.connect(self._handle_stop)
        self.dashboardPage.copyLinkRequested.connect(self._copy_active_link)

        self.accountsPage.openSetupRequested.connect(self._open_account_setup)

        self.meetingPage.saveRequested.connect(self._save_all_settings)
        self.integrationsPage.saveRequested.connect(self._save_all_settings)
        self.whitelistPage.saveRequested.connect(self._save_all_settings)
        self.settingsPage.saveRequested.connect(self._save_all_settings)

        self.integrationsPage.testTelegramRequested.connect(self._test_telegram)
        self.integrationsPage.testPortalRequested.connect(self._test_portal)
        self.integrationsPage.pullWhitelistRequested.connect(self._pull_portal_whitelist)

        self.settingsPage.syncProvidersRequested.connect(self._manual_sync_providers)
        self.settingsPage.openDataDirRequested.connect(lambda: open_folder(get_data_dir()))
        self.settingsPage.themeChanged.connect(self._preview_theme)

        self.aboutPage.copyEmailRequested.connect(self._copy_dev_email)

    def _init_navigation(self) -> None:
        self.navigationInterface.setExpandWidth(224)
        self.navigationInterface.setCollapsible(True)
        self.navigationInterface.setReturnButtonVisible(False)

        self.addSubInterface(self.dashboardPage, FIF.HOME, self.t("nav_dashboard"))
        self.addSubInterface(self.accountsPage, FIF.LINK, "Hesap Bağlantıları")
        self.addSubInterface(self.meetingPage, FIF.VIDEO, self.t("nav_meeting"))
        self.addSubInterface(self.integrationsPage, FIF.SHARE, self.t("nav_integrations"))
        self.addSubInterface(self.whitelistPage, FIF.PEOPLE, self.t("nav_whitelist"))

        self.navigationInterface.addSeparator(NavigationItemPosition.BOTTOM)
        self.addSubInterface(
            self.settingsPage,
            FIF.SETTING,
            self.t("nav_settings"),
            NavigationItemPosition.BOTTOM,
        )
        self.addSubInterface(
            self.aboutPage,
            FIF.INFO,
            self.t("nav_about"),
            NavigationItemPosition.BOTTOM,
        )

        if bool(self.cfg.get("sidebar_collapsed", False)):
            self.navigationInterface.collapse()

    def _connect_internal_signals(self) -> None:
        self.logSignal.connect(self._append_log)
        self.stateSignal.connect(self._apply_engine_state)
        self.infoBarSignal.connect(self._show_infobar)
        self.whitelistPulledSignal.connect(self._apply_pulled_whitelist)
        self.updateFoundSignal.connect(self._show_update_nav_item)
        self.setupFinishedSignal.connect(self._on_setup_browser_closed)
        self.configChangedSignal.connect(self._reload_remote_changed_pages)

    # ------------------------------------------------------------------
    # Windows Kapatma Sinyali Yakalama (WM_QUERYENDSESSION)
    # ------------------------------------------------------------------
    def nativeEvent(self, eventType, message):
        if os.name == "nt" and eventType == b"windows_generic_MSG":
            info = extract_win32_message_info(message)
            if info is not None:
                msg_id, wparam, lparam = info
                if msg_id == WM_ENDSESSION:
                    notify_windows_endsession(wparam, lparam)
                elif msg_id == WM_QUERYENDSESSION and self.engine.is_running and not self._restarting:
                    try:
                        hwnd = int(self.winId())
                    except Exception:
                        hwnd = None
                    if handle_windows_shutdown(
                        hwnd,
                        self.engine,
                        on_log=self._on_engine_log,
                        lparam=lparam,
                    ):
                        return True, 0
        return super().nativeEvent(eventType, message)

    # ------------------------------------------------------------------
    # Hesap Bağlantıları
    # ------------------------------------------------------------------
    def _open_account_setup(self, urls: List[str], profile_name: str) -> None:
        if self.engine.is_running:
            self._show_infobar(
                "warning",
                APP_NAME,
                "Önce çalışan toplantı otomasyonunu durdurun.",
            )
            return
        if self._setup_browser_open:
            self._show_infobar("info", APP_NAME, "Kurulum tarayıcısı zaten açık.")
            return

        self._setup_browser_open = True
        self.accountsPage.set_busy(True)
        self._show_infobar(
            "info",
            "Hesap Bağlantıları",
            "Tarayıcı açılıyor. Giriş yaptıktan sonra pencereyi kapatabilirsiniz.",
        )

        threading.Thread(
            target=open_account_setup_browser,
            kwargs={
                "urls": urls,
                "profile_name": profile_name,
                "on_log": self._on_engine_log,
                "on_finished": self.setupFinishedSignal.emit,
            },
            daemon=True,
        ).start()

    def _on_setup_browser_closed(self) -> None:
        self._setup_browser_open = False
        if self._restarting or self._closing:
            return
        self.accountsPage.set_busy(False)
        self._show_infobar(
            "success",
            "Hesap Bağlantıları",
            "Kurulum tarayıcısı kapatıldı; oturumlar kaydedildi.",
        )

    def _can_start_engine(self) -> Tuple[bool, str]:
        if self._closing or self._restarting:
            return False, "Uygulama kapanıyor veya yeniden başlatılıyor."
        if self._setup_browser_open:
            return False, "Otomasyonu başlatmadan önce Hesap Bağlantıları tarayıcısını kapatın."
        return True, ""

    def _reload_remote_changed_pages(self) -> None:
        if self._restarting or self._closing:
            return
        self.whitelistPage.load_config(self.cfg.all())

    # ------------------------------------------------------------------
    # Ayarları Yükleme ve Kaydetme
    # ------------------------------------------------------------------
    def _load_all_pages(self) -> None:
        data = self.cfg.all()
        self.meetingPage.load_config(data)
        self.integrationsPage.load_config(data)
        self.whitelistPage.load_config(data)
        self.settingsPage.load_config(data)

    def _preview_theme(self, theme_name: str) -> None:
        apply_fluent_theme(theme_name)

    def _save_all_settings(self, show_notification: bool = True) -> None:
        old_lang = self.cfg.get("language", "tr")
        old_theme = self.cfg.get("theme", "system")

        updates: Dict[str, Any] = {}
        updates.update(self.meetingPage.collect_config())
        updates.update(self.integrationsPage.collect_config())
        updates.update(self.whitelistPage.collect_config())
        updates.update(self.settingsPage.collect_config())

        try:
            updates["sidebar_collapsed"] = not self.navigationInterface.isExpanded()
        except Exception:
            pass

        self.cfg.update(updates)
        try:
            self.engine.reload_whitelist()
        except Exception:
            pass
        set_windows_startup(bool(updates.get("run_on_windows_startup", False)))

        self._state["platform"] = self._current_provider_name()
        self.dashboardPage.update_state(self._state)
        self._append_log(self.t("msg_saved"))

        new_theme = updates.get("theme", old_theme)
        if new_theme != old_theme:
            apply_fluent_theme(new_theme)

        new_lang = updates.get("language", old_lang)
        if new_lang != old_lang:
            self.i18n.set_language(new_lang)
            if not self.engine.is_running:
                self._restart_window_for_language()
                return
            self._show_infobar("info", APP_NAME, self.t("msg_saved"))
            return

        if show_notification:
            self._show_infobar("success", APP_NAME, self.t("msg_saved"))

    def _restart_window_for_language(self) -> None:
        self._restarting = True
        self._cancel_countdown()
        self.tg_remote.stop(wait=True)
        new_window = QuorumDeskWindow(autostart_arg=False)
        new_window.switchTo(new_window.settingsPage)
        new_window.show()
        new_window._show_infobar("success", APP_NAME, new_window.t("msg_saved"))
        self.close()
        self.deleteLater()

    # ------------------------------------------------------------------
    # Otomasyon Başlat / Durdur / Geri Sayım
    # ------------------------------------------------------------------
    def _maybe_start_countdown(self) -> None:
        sec = int(self.cfg.get("auto_start_countdown_sec") or 0)
        if sec > 0 or self._autostart_arg:
            self._countdown_remaining = (
                max(5, sec) if self._autostart_arg and sec == 0 else sec
            )
            if self._countdown_remaining > 0:
                self.dashboardPage.set_countdown(self._countdown_remaining)
                self._countdown_timer.start()

    def _on_countdown_tick(self) -> None:
        self._countdown_remaining -= 1
        if self._countdown_remaining <= 0:
            self._cancel_countdown()
            self._handle_start()
        else:
            self.dashboardPage.set_countdown(self._countdown_remaining)

    def _cancel_countdown(self) -> None:
        if self._countdown_timer.isActive():
            self._countdown_timer.stop()
        self._countdown_remaining = 0
        self.dashboardPage.set_countdown(0)

    def _handle_start(self) -> None:
        if self._closing or self._restarting or self.engine.is_running:
            return
        if self._setup_browser_open:
            self._show_infobar(
                "warning",
                APP_NAME,
                "Otomasyonu başlatmadan önce Hesap Bağlantıları tarayıcısını kapatın.",
            )
            return

        self._cancel_countdown()
        self._save_all_settings(show_notification=False)
        started, err = self.engine.start()
        if not started:
            self.dashboardPage.set_running(self.engine.is_running)
            if err:
                self._show_infobar("warning", APP_NAME, err)
            return
        self.dashboardPage.set_running(True)
        self.switchTo(self.dashboardPage)

    def _handle_stop(self) -> None:
        self._cancel_countdown()
        if self.engine.is_running:
            self.engine.stop()
        else:
            self.dashboardPage.set_running(False)
            self.dashboardPage.update_state(self._state)

    # ------------------------------------------------------------------
    # Motor & Arka Plan Geri Çağrıları
    # ------------------------------------------------------------------
    def _on_engine_log(self, msg: str) -> None:
        self.logSignal.emit(msg)

    def _append_log(self, msg: str) -> None:
        self.dashboardPage.append_log(msg)

    def _on_engine_state(self, patch: Dict[str, Any]) -> None:
        self.stateSignal.emit(dict(patch))

    def _apply_engine_state(self, patch: Dict[str, Any]) -> None:
        self._state.update(patch)
        if "status" in patch:
            is_active = patch["status"] != "status_idle"
            if is_active:
                self._cancel_countdown()
            self.dashboardPage.set_running(is_active)
        self.dashboardPage.update_state(self._state)
        if self._closing and patch.get("status") == "status_idle":
            QTimer.singleShot(0, self._finish_close)

    # ------------------------------------------------------------------
    # Pano, Entegrasyon Testleri ve Senkronizasyon
    # ------------------------------------------------------------------
    def _copy_to_clipboard(self, text: str) -> None:
        clipboard = QApplication.clipboard()
        if clipboard:
            clipboard.setText(text)

    def _copy_active_link(self, link: str) -> None:
        self._copy_to_clipboard(link)
        self._append_log(self.t("msg_link_copied"))
        self._show_infobar("info", APP_NAME, self.t("msg_link_copied"))

    def _copy_dev_email(self, email: str) -> None:
        self._copy_to_clipboard(email)
        self._show_infobar("info", APP_NAME, self.t("msg_email_copied"))

    def _test_telegram(self, token: str, chat_id: str) -> None:
        def _worker():
            ok, msg = TelegramBotClient(token, chat_id).test_connection()
            self.infoBarSignal.emit("success" if ok else "error", "Telegram", msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _test_portal(self, url: str, token: str) -> None:
        def _worker():
            ok, msg = PortalClient(url, token).test_connection()
            self.infoBarSignal.emit("success" if ok else "error", "Portal", msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _pull_portal_whitelist(self, url: str, token: str) -> None:
        def _worker():
            ok, names = PortalClient(url, token).fetch_whitelist()
            if ok:
                self.whitelistPulledSignal.emit(names)
            else:
                self.infoBarSignal.emit("error", "Portal", "Portaldan liste çekilemedi.")

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_pulled_whitelist(self, names: List[str]) -> None:
        if self._restarting or self._closing:
            return
        self.whitelistPage.set_whitelist_names(names)
        msg = f"Portaldan {len(names)} katılımcı listeye aktarıldı."
        self._append_log(msg)
        self._show_infobar("success", "Portal", msg)

    def _manual_sync_providers(self) -> None:
        url = self.cfg.get("remote_providers_url", "")

        def _worker():
            ok, count = self.providers.sync_from_github(url)
            msg = self.t("msg_sync_ok", count=count) if ok else self.t("msg_sync_fail")
            self.logSignal.emit(msg)
            self.infoBarSignal.emit("success" if ok else "warning", APP_NAME, msg)

        threading.Thread(target=_worker, daemon=True).start()

    # ------------------------------------------------------------------
    # Arka Plan Kontrolleri
    # ------------------------------------------------------------------
    def _start_background_checks(self) -> None:
        if self.cfg.get("auto_sync_providers"):
            url = self.cfg.get("remote_providers_url", "")
            threading.Thread(
                target=lambda: self.providers.sync_from_github(url),
                daemon=True,
            ).start()

        if self.cfg.get("check_updates_on_start"):
            def _check_update():
                res = check_github_update()
                if res:
                    ver, url = res
                    self.updateFoundSignal.emit(ver, url)

            threading.Thread(target=_check_update, daemon=True).start()

    def _show_update_nav_item(self, version: str, url: str) -> None:
        if self._restarting or self._closing:
            return
        self._update_version = version
        self._update_url = url
        label = self.t("msg_update_avail", version=version)

        self.navigationInterface.addItem(
            routeKey="updateAction",
            icon=FIF.UPDATE,
            text=label,
            onClick=lambda: QDesktopServices.openUrl(QUrl(url)),
            selectable=False,
            position=NavigationItemPosition.BOTTOM,
        )
        self._show_infobar("info", self.t("btn_update_now"), label)

    # ------------------------------------------------------------------
    # Native Windows 11 InfoBar Bildirimleri
    # ------------------------------------------------------------------
    def _show_infobar(self, kind: str, title: str, content: str) -> None:
        if self._restarting or self._closing:
            return
        creators = {
            "success": InfoBar.success,
            "info": InfoBar.info,
            "warning": InfoBar.warning,
            "error": InfoBar.error,
        }
        creator = creators.get(kind, InfoBar.info)
        creator(
            title=title,
            content=content,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=3000,
            parent=self,
        )

    # ------------------------------------------------------------------
    # Kapanış
    # ------------------------------------------------------------------
    def _finish_close(self) -> None:
        if self.engine.is_running and time.monotonic() < self._close_deadline:
            QTimer.singleShot(400, self._finish_close)
        else:
            self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._cancel_countdown()
        if not self._restarting:
            self.tg_remote.stop()
            if not self._closing:
                try:
                    self.cfg.set("sidebar_collapsed", not self.navigationInterface.isExpanded())
                except Exception:
                    pass
            if self.engine.is_running and not self._closing:
                self._closing = True
                self._close_deadline = time.monotonic() + 120.0
                self._append_log("Pencere kapatılıyor: toplantı ve kayıt güvenle sonlandırılıyor...")
                self.engine.stop()
                QTimer.singleShot(400, self._finish_close)
                event.ignore()
                return
            if self._closing and self.engine.is_running and time.monotonic() < self._close_deadline:
                event.ignore()
                return
        self.tg_remote.stop(wait=False)
        super().closeEvent(event)