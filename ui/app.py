import threading
from typing import Any, Dict, List, Optional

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
from core.paths import APP_NAME, APP_VERSION, get_data_dir, get_install_dir
from core.providers import ProviderManager
from core.system import check_github_update, open_folder, set_windows_startup
from engine.automation import AutomationEngine, open_account_setup_browser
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

    # Dil değişiminde yeni pencere örneğini canlı tutmak için referans
    _active_instance: Optional["QuorumDeskWindow"] = None

    # Thread-safe arka plan -> UI sinyalleri
    logSignal = Signal(str)
    stateSignal = Signal(dict)
    infoBarSignal = Signal(str, str, str)   # (kind, title, content)
    whitelistPulledSignal = Signal(list)
    updateFoundSignal = Signal(str, str)    # (version, url)
    setupFinishedSignal = Signal()

    def __init__(self, autostart_arg: bool = False) -> None:
        self.cfg = ConfigManager()
        self.i18n = I18nManager(self.cfg.get("language", "tr"))
        self.providers = ProviderManager()
        self._autostart_arg = autostart_arg
        self._restarting = False
        self._setup_browser_open = False

        # Tema ve Windows sistem Accent Color'ını pencere çizilmeden önce uygula
        apply_fluent_theme(self.cfg.get("theme", "system"))

        super().__init__()
        QuorumDeskWindow._active_instance = self

        # Canlı otomasyon durumu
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

        # Otomasyon motoru
        self.engine = AutomationEngine(
            config=self.cfg,
            providers=self.providers,
            on_log=self._on_engine_log,
            on_state=self._on_engine_state,
        )

        self._connect_internal_signals()
        self._init_window()
        self._init_pages()
        self._init_navigation()
        self._load_all_pages()

        self.dashboardPage.update_state(self._state)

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

        icon_path = get_install_dir() / "assets" / "quorumdesk.ico"
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

        # Windows 11 gerçek DWM Mica backdrop
        try:
            self.setMicaEffectEnabled(True)
        except Exception:
            pass

        # Ekranın ortasına yerleştir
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

        # Dashboard sinyalleri
        self.dashboardPage.startRequested.connect(self._handle_start)
        self.dashboardPage.stopRequested.connect(self._handle_stop)
        self.dashboardPage.copyLinkRequested.connect(self._copy_active_link)

        # Hesap Bağlantıları sinyali
        self.accountsPage.openSetupRequested.connect(self._open_account_setup)

        # Ayar kaydetme sinyalleri
        self.meetingPage.saveRequested.connect(self._save_all_settings)
        self.integrationsPage.saveRequested.connect(self._save_all_settings)
        self.whitelistPage.saveRequested.connect(self._save_all_settings)
        self.settingsPage.saveRequested.connect(self._save_all_settings)

        # Entegrasyon & Sistem araç sinyalleri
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

        # Üst menü öğeleri
        self.addSubInterface(self.dashboardPage, FIF.HOME, self.t("nav_dashboard"))
        self.addSubInterface(self.accountsPage, FIF.LINK, "Hesap Bağlantıları")
        self.addSubInterface(self.meetingPage, FIF.VIDEO, self.t("nav_meeting"))
        self.addSubInterface(self.integrationsPage, FIF.SHARE, self.t("nav_integrations"))
        self.addSubInterface(self.whitelistPage, FIF.PEOPLE, self.t("nav_whitelist"))

        # Alt menü öğeleri (Windows 11 Ayarlar standardı)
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

        # Kullanıcının daraltılmış menü tercihini uygula
        if bool(self.cfg.get("sidebar_collapsed", False)):
            self.navigationInterface.collapse()

    def _connect_internal_signals(self) -> None:
        self.logSignal.connect(self._append_log)
        self.stateSignal.connect(self._apply_engine_state)
        self.infoBarSignal.connect(self._show_infobar)
        self.whitelistPulledSignal.connect(self._apply_pulled_whitelist)
        self.updateFoundSignal.connect(self._show_update_nav_item)
        self.setupFinishedSignal.connect(self._on_setup_browser_closed)

    # ------------------------------------------------------------------
    # Hesap Bağlantıları (Google Meet & WhatsApp Web İlk Kurulum)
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
        self.accountsPage.set_busy(False)
        self._show_infobar(
            "success",
            "Hesap Bağlantıları",
            "Kurulum tarayıcısı kapatıldı; oturumlar kaydedildi.",
        )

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

        # Sol menü açık/kapalı durumunu da kaydet
        try:
            updates["sidebar_collapsed"] = not self.navigationInterface.isExpanded()
        except Exception:
            pass

        self.cfg.update(updates)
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
        """Motor boşta iken dil değişikliğini pürüzsüz biçimde anında uygular."""
        self._restarting = True
        self._cancel_countdown()
        new_window = QuorumDeskWindow(autostart_arg=False)
        new_window.switchTo(new_window.settingsPage)
        new_window.show()
        new_window._show_infobar("success", APP_NAME, new_window.t("msg_saved"))
        self.close()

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
        if self._setup_browser_open:
            self._show_infobar(
                "warning",
                APP_NAME,
                "Otomasyonu başlatmadan önce Hesap Bağlantıları tarayıcısını kapatın.",
            )
            return

        self._cancel_countdown()
        self._save_all_settings(show_notification=False)
        self.dashboardPage.set_running(True)
        self.switchTo(self.dashboardPage)
        self.engine.start()

    def _handle_stop(self) -> None:
        self._cancel_countdown()
        if self.engine.is_running:
            self.engine.stop()
        else:
            self.dashboardPage.set_running(False)
            self.dashboardPage.update_state(self._state)

    # ------------------------------------------------------------------
    # Motor & Arka Plan Geri Çağrıları (Thread-Safe)
    # ------------------------------------------------------------------
    def _on_engine_log(self, msg: str) -> None:
        self.logSignal.emit(msg)

    def _append_log(self, msg: str) -> None:
        self.dashboardPage.append_log(msg)

    def _on_engine_state(self, patch: Dict[str, Any]) -> None:
        self.stateSignal.emit(dict(patch))

    def _apply_engine_state(self, patch: Dict[str, Any]) -> None:
        self._state.update(patch)
        self.dashboardPage.update_state(self._state)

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
    # Arka Plan Kontrolleri (Güncelleme & Otomatik Sağlayıcı Senkronu)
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
    def closeEvent(self, event: QCloseEvent) -> None:
        self._cancel_countdown()
        if not self._restarting:
            try:
                self.cfg.set("sidebar_collapsed", not self.navigationInterface.isExpanded())
            except Exception:
                pass
            if self.engine.is_running:
                self.engine.stop()
        super().closeEvent(event)