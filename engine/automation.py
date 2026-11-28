import logging
import os
import re
import secrets
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pyperclip
from playwright.sync_api import sync_playwright

from core.config import ConfigManager
from core.paths import (
    APP_NAME,
    cleanup_browser_caches,
    get_profile_dir,
    get_screenshots_dir,
)
from core.providers import ProviderManager
from core.system import prevent_sleep, shutdown_pc, wait_for_internet
from engine.recorder_bot import LocalRecorderBot, _find_browser_channel
from engine.webrtc import WEBRTC_HOOK_JS, WebRTCMonitor
from engine.whitelist import WhitelistManager
from integrations.portal_client import PortalClient
from integrations.telegram_bot import TelegramBotClient

logger = logging.getLogger(APP_NAME)

_STEALTH_JS = "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"

_FALLBACK_ENDED_TEXTS = [
    "Toplantıyı herkes için sonlandırdınız",
    "Çağrıyı herkes için sonlandırdınız",
    "Görüşmeyi herkes için sonlandırdınız",
    "Toplantıdan ayrıldınız",
    "Çağrıdan ayrıldınız",
    "Görüşmeden ayrıldınız",
    "Ana ekrana dön",
    "Yeniden katıl",
    "You ended the meeting for everyone",
    "You ended the call for everyone",
    "You left the meeting",
    "Return to home screen",
    "Rejoin",
]

_FALLBACK_LEAVE_SELECTORS = [
    "button[aria-label*='Çağrıdan ayrıl' i]",
    "button[aria-label*='Görüşmeden ayrıl' i]",
    "button[aria-label*='Aramadan ayrıl' i]",
    "button[aria-label*='Toplantıdan ayrıl' i]",
    "button[aria-label*='Görüşmeyi sonlandır' i]",
    "button[aria-label*='Çağrıyı sonlandır' i]",
    "button[aria-label*='Leave call' i]",
    "button[aria-label*='End call' i]",
    "button[jsname='CQylAd']",
    "button:has(i:text-is('call_end'))",
    "button:has(span:text-is('call_end'))",
]

_FALLBACK_ADMIT_SELECTORS = [
    "button:has-text('Kabul et')",
    "button:has-text('İzin ver')",
    "button:has-text('Admit')",
]

_FALLBACK_DENY_SELECTORS = [
    "button:has-text('Reddet')",
    "button:has-text('Deny')",
]

_FALLBACK_WAITING_ROW_SELECTORS = [
    "div[role='listitem']:has(button:has-text('Kabul et'))",
    "div[role='listitem']:has(button:has-text('İzin ver'))",
    "div[role='listitem']:has(button:has-text('Admit'))",
    "div[role='dialog']:has(button:has-text('Kabul et'))",
    "div[role='dialog']:has(button:has-text('İzin ver'))",
    "div[role='dialog']:has(button:has-text('Admit'))",
    "div[role='alertdialog']:has(button:has-text('Kabul et'))",
    "div[role='alertdialog']:has(button:has-text('İzin ver'))",
    "div[role='alertdialog']:has(button:has-text('Admit'))",
]


def _find_browser_executable() -> Optional[str]:
    """Playwright olmadan doğrudan açmak için sistemdeki gerçek Chrome/Edge .exe yolunu bulur."""
    if os.name != "nt":
        return None
    roots = [
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    candidates = [
        Path("Google") / "Chrome" / "Application" / "chrome.exe",
        Path("Microsoft") / "Edge" / "Application" / "msedge.exe",
    ]
    for rel in candidates:
        for root in roots:
            if root:
                full = Path(root) / rel
                if full.exists():
                    return str(full)
    return None


class AutomationEngine:
    def __init__(
        self,
        config: ConfigManager,
        providers: ProviderManager,
        on_log: Callable[[str], None],
        on_state: Callable[[Dict[str, Any]], None],
    ) -> None:
        self._cfg = config
        self._providers = providers
        self._on_log = on_log
        self._on_state = on_state

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._is_running = False
        self._last_waiting_panel_open_ts: float = 0.0
        self._waiting_panel_opened_by_bot: bool = False
        self._cloud_recording_active: bool = False

    @property
    def is_running(self) -> bool:
        return self._is_running

    def _log(self, msg: str) -> None:
        logger.info(msg)
        try:
            self._on_log(msg)
        except Exception:
            pass

    def _emit_state(self, **kwargs) -> None:
        try:
            self._on_state(kwargs)
        except Exception:
            pass

    def start(self) -> None:
        if self._is_running:
            return
        self._stop_event.clear()
        self._is_running = True
        self._thread = threading.Thread(target=self._run_safe, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._emit_state(status="status_stopping")

    def _run_safe(self) -> None:
        try:
            self._run_lifecycle()
        except Exception as exc:
            self._log(f"Beklenmeyen otomasyon hatası: {exc}")
            logger.exception("AutomationEngine fatal error")
        finally:
            prevent_sleep(False)
            cleaned = cleanup_browser_caches()
            if cleaned:
                self._log(f"Tarayıcı önbellek temizliği tamamlandı ({cleaned} klasör).")
            self._is_running = False
            self._emit_state(
                status="status_idle",
                recording="status_rec_off",
                webrtc="status_disconnected",
                portal="status_disconnected",
                participants=0,
                link="",
            )

    # ------------------------------------------------------------------
    # Seçici & Bekleme Yardımcıları
    # ------------------------------------------------------------------
    def _selectors(self, provider: Dict[str, Any], key: str) -> List[str]:
        return list(provider.get("selectors", {}).get(key, []))

    def _get_ended_texts(self, provider: Dict[str, Any]) -> List[str]:
        return list(
            dict.fromkeys(
                self._selectors(provider, "ended_verification_texts") + _FALLBACK_ENDED_TEXTS
            )
        )

    def _safe_wait(self, page, ms: int) -> None:
        try:
            if page is not None and not page.is_closed():
                page.wait_for_timeout(ms)
                return
        except Exception:
            pass
        time.sleep(ms / 1000.0)

    def _get_live_url(self, page) -> str:
        if page is None or page.is_closed():
            return ""
        try:
            href = page.evaluate("() => window.location.href")
            if href:
                return str(href)
        except Exception:
            pass
        try:
            return page.url or ""
        except Exception:
            return ""

    def _wake_bottom_toolbar(self, page, press_escape: bool = False) -> None:
        """Gizlenen Google Meet alt araç çubuğunu fare hareketiyle uyandırır."""
        if page is None or page.is_closed():
            return
        try:
            page.bring_to_front()
            if press_escape:
                page.keyboard.press("Escape")
            dims = page.evaluate(
                "() => ({ w: window.innerWidth || 1280, h: window.innerHeight || 720 })"
            )
            cx = int(dims.get("w", 1280) / 2)
            cy = max(100, int(dims.get("h", 720) - 60))
            page.mouse.move(cx, cy - 80)
            self._safe_wait(page, 180)
            page.mouse.move(cx, cy)
            self._safe_wait(page, 350)
        except Exception:
            pass

    def _try_click(self, page, provider: Dict[str, Any], key: str, timeout: int = 2000) -> bool:
        return self._try_click_list(page, self._selectors(provider, key), timeout=timeout)

    def _try_click_list(self, page, selectors: List[str], timeout: int = 1200) -> bool:
        if page is None or page.is_closed():
            return False
        for sel in selectors:
            try:
                loc = page.locator(sel)
                total = min(loc.count(), 5)
                for idx in range(total):
                    item = loc.nth(idx)
                    if item.is_visible(timeout=timeout):
                        item.click(timeout=timeout)
                        return True
            except Exception:
                continue
        return False

    def _click_by_text_regex(self, page, pattern: str, timeout: int = 500) -> bool:
        if page is None or page.is_closed():
            return False
        rx = re.compile(pattern, re.IGNORECASE)
        for loc in (
            page.get_by_role("button", name=rx),
            page.get_by_text(rx),
        ):
            try:
                total = min(loc.count(), 8)
                for idx in range(total):
                    item = loc.nth(idx)
                    if item.is_visible(timeout=timeout):
                        if item.is_disabled():
                            continue
                        item.click(timeout=timeout)
                        return True
            except Exception:
                continue
        return False

    def _type_unicode(self, page, text: str) -> None:
        try:
            page.keyboard.insert_text(text)
        except Exception:
            page.keyboard.type(text, delay=15)

    def _page_contains_any_text(self, page, texts: List[str]) -> bool:
        if not texts or page is None or page.is_closed():
            return False
        try:
            body_text = (page.inner_text("body", timeout=2000) or "").lower()
            return any(t.lower() in body_text for t in texts)
        except Exception:
            return False

    def _capture_error_to_telegram(
        self, page, tg: TelegramBotClient, caption: str
    ) -> None:
        if not (self._cfg.get("telegram_enabled") and self._cfg.get("telegram_send_error_screenshots")):
            return
        if not tg.is_configured() or page is None or page.is_closed():
            return
        try:
            shot = get_screenshots_dir() / f"err_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
            page.screenshot(path=str(shot), full_page=False)
            tg.send_photo(shot, caption=f"⚠️ QuorumDesk Hata Bildirimi:\n{caption}")
        except Exception as exc:
            logger.debug("Hata ekran görüntüsü alınamadı: %s", exc)

    # ------------------------------------------------------------------
    # Ana Yaşam Döngüsü
    # ------------------------------------------------------------------
    def _run_lifecycle(self) -> None:
        cfg = self._cfg.all()
        self._emit_state(status="status_waiting_net")
        self._log("İnternet bağlantısı kontrol ediliyor...")

        if not wait_for_internet(
            max_wait_sec=180,
            stop_event=self._stop_event,
            on_tick=lambda: self._log("İnternet bekleniyor..."),
        ):
            self._log("İnternet bağlantısı sağlanamadı veya kullanıcı iptal etti.")
            return

        if cfg.get("auto_sync_providers"):
            ok, count = self._providers.sync_from_github(cfg.get("remote_providers_url", ""))
            if ok and count > 0:
                self._log(f"GitHub'dan {count} platform tanımı güncellendi.")

        provider_id = cfg.get("provider_id", "google_meet")
        provider = self._providers.get(provider_id)
        if not provider:
            self._log(f"Seçili platform bulunamadı: {provider_id}")
            return

        self._emit_state(status="status_starting", platform=provider.get("name", provider_id))
        prevent_sleep(True)

        tg = TelegramBotClient(
            cfg.get("telegram_bot_token", ""),
            cfg.get("telegram_chat_id", ""),
        )
        if cfg.get("telegram_enabled") and tg.is_configured():
            tg.flush_old_updates()

        portal = PortalClient(
            cfg.get("portal_api_url", ""),
            cfg.get("portal_api_token", ""),
        )

        wl_names = list(cfg.get("whitelist_names", []))
        if cfg.get("portal_enabled") and cfg.get("portal_sync_whitelist") and portal.is_configured():
            ok, remote_names = portal.fetch_whitelist()
            if ok:
                wl_names = list(dict.fromkeys(wl_names + remote_names))
                self._log(f"Portaldan {len(remote_names)} izinli katılımcı senkronize edildi.")

        extra_bot_names = (
            [cfg.get("recorder_bot_name", "QuorumDesk Recorder")]
            if cfg.get("recorder_bot_enabled")
            else []
        )
        whitelist = WhitelistManager(wl_names, extra_system_names=extra_bot_names)

        session_start_ts = time.monotonic()
        part_number = 1
        should_shutdown_pc = False

        with sync_playwright() as pw:
            channel = _find_browser_channel()
            launch_args = [
                "--no-first-run",
                "--no-default-browser-check",
                "--enable-usermedia-screen-capturing",
                "--allow-http-screen-capture",
                "--auto-accept-this-tab-capture",
                "--disable-background-timer-throttling",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
                "--disable-features=CalculateNativeWinOcclusion",
            ]
            if cfg.get("fullscreen_mode"):
                launch_args.append("--start-fullscreen")
            else:
                launch_args.append("--start-maximized")

            ctx_kwargs: Dict[str, Any] = {
                "user_data_dir": str(get_profile_dir("main")),
                "headless": False,
                "args": launch_args,
                "chromium_sandbox": True,
                "ignore_default_args": ["--enable-automation", "--no-sandbox"],
                "no_viewport": True,
            }
            if channel:
                ctx_kwargs["channel"] = channel

            self._log(f"Tarayıcı başlatılıyor ({channel or 'Chromium'})...")
            context = pw.chromium.launch_persistent_context(**ctx_kwargs)
            try:
                context.grant_permissions(
                    ["microphone", "camera"], origin="https://meet.google.com"
                )
            except Exception:
                pass
            context.add_init_script(_STEALTH_JS)
            context.add_init_script(WEBRTC_HOOK_JS)
            meet_page = context.pages[0] if context.pages else context.new_page()
            wa_page = None
            recorder_bot: Optional[LocalRecorderBot] = None

            try:
                while not self._stop_event.is_set():
                    if meet_page.is_closed():
                        meet_page = context.new_page()

                    self._last_waiting_panel_open_ts = 0.0
                    self._waiting_panel_opened_by_bot = False
                    self._cloud_recording_active = False
                    room_start_ts = time.monotonic()

                    meeting_url = self._open_new_room(meet_page, provider, cfg, tg)
                    if not meeting_url or self._stop_event.is_set():
                        if not self._stop_event.is_set():
                            self._log("Oda bağlantısı alınamadı (_open_new_room boş döndü).")
                        break

                    self._emit_state(status="status_active", link=meeting_url)
                    self._log(f"Aktif toplantı bağlantısı: {meeting_url}")

                    try:
                        pyperclip.copy(meeting_url)
                    except Exception:
                        pass

                    if cfg.get("portal_enabled") and portal.is_configured():
                        if portal.update_meeting_link(meeting_url, provider_id):
                            self._emit_state(portal="status_connected")

                    if cfg.get("telegram_enabled") and tg.is_configured():
                        prefix = (
                            f"🔄 <b>Yeni Oda (Part {part_number})</b>\n"
                            if part_number > 1
                            else "🟢 <b>Toplantı Başladı</b>\n"
                        )
                        tg.send_message(f"{prefix}{meeting_url}")

                    if cfg.get("whatsapp_enabled") and cfg.get("whatsapp_group_name"):
                        wa_page = self._send_whatsapp_link(
                            context,
                            wa_page,
                            cfg,
                            meeting_url,
                            keep_open=cfg.get("whatsapp_keep_open_for_commands", True),
                        )
                        try:
                            if not meet_page.is_closed():
                                meet_page.bring_to_front()
                        except Exception:
                            pass

                    if self._stop_event.is_set():
                        self._graceful_end_meeting(meet_page, provider, cfg, tg)
                        break

                    # Yerel Recorder Bot başlatma
                    room_baseline = 1
                    if cfg.get("recorder_bot_enabled"):
                        recorder_bot = LocalRecorderBot(
                            playwright=pw,
                            provider=provider,
                            output_dir=cfg.get("recorder_output_dir", ""),
                            send_disclaimer=cfg.get("recorder_send_disclaimer", True),
                            disclaimer_text=cfg.get("recorder_disclaimer_text", ""),
                            log_cb=self._log,
                            bot_name=cfg.get("recorder_bot_name", "QuorumDesk Recorder"),
                        )
                        rec_started = recorder_bot.start(
                            meeting_url,
                            part_number=part_number,
                            host_page=meet_page,
                        )
                        if rec_started and recorder_bot.is_separate_participant:
                            room_baseline = 2

                    outcome = self._monitor_room(
                        meet_page=meet_page,
                        wa_page=wa_page,
                        provider=provider,
                        cfg=cfg,
                        tg=tg,
                        whitelist=whitelist,
                        recorder_bot=recorder_bot,
                        baseline_count=room_baseline,
                        room_start_ts=room_start_ts,
                        session_start_ts=session_start_ts,
                    )

                    if outcome == "renew":
                        self._emit_state(status="status_renewing")
                        self._log("Süre limiti yaklaştı; mevcut oda kapatılıp yeni oda açılıyor...")
                        if recorder_bot:
                            recorder_bot.stop()
                            recorder_bot = None
                        self._update_recording_badge(False, False)
                        self._graceful_end_meeting(meet_page, provider, cfg, tg)
                        part_number += 1
                        continue

                    if recorder_bot:
                        recorder_bot.stop()
                        recorder_bot = None
                    self._update_recording_badge(False, False)

                    verified = self._graceful_end_meeting(meet_page, provider, cfg, tg)
                    if verified:
                        self._log("Toplantının kesin olarak sonlandığı doğrulandı.")
                    else:
                        self._log("Sonlandırma ekranı doğrulanamadı, tarayıcı güvenli kapatılıyor.")

                    if cfg.get("portal_enabled") and portal.is_configured():
                        portal.mark_meeting_ended()
                        self._emit_state(portal="status_disconnected")

                    if cfg.get("telegram_enabled") and tg.is_configured():
                        tg.send_message("🔴 <b>Toplantı sonlandırıldı.</b>")

                    if outcome == "end_with_shutdown" and cfg.get("shutdown_pc_on_end"):
                        should_shutdown_pc = True
                    break
            finally:
                if recorder_bot:
                    recorder_bot.stop()
                try:
                    context.close()
                except Exception:
                    pass

        if should_shutdown_pc and not self._stop_event.is_set():
            self._log("Bilgisayar 10 saniye içinde kapatılıyor...")
            shutdown_pc(10)

    # ------------------------------------------------------------------
    # Oda Açma ve Hazırlık
    # ------------------------------------------------------------------
    def _open_new_room(
        self, page, provider: Dict[str, Any], cfg: Dict[str, Any], tg: TelegramBotClient
    ) -> Optional[str]:
        raw_url = provider.get("new_meeting_url", "https://meet.google.com/new")
        target_url = raw_url.replace("{random}", secrets.token_hex(4))
        room_regex = provider.get("room_url_regex", "")
        login_markers = provider.get("login_url_markers", [])

        self._log(f"Yeni toplantı odası açılıyor: {target_url}")
        page.goto(target_url, wait_until="domcontentloaded", timeout=45000)

        deadline = time.monotonic() + 45
        meeting_url: Optional[str] = None
        last_url = ""
        login_warned = False

        while time.monotonic() < deadline and not self._stop_event.is_set():
            if page.is_closed():
                return None

            cur = self._get_live_url(page)
            last_url = cur

            if any(m in cur for m in login_markers):
                if not login_warned:
                    self._log(
                        "Oturum giriş sayfasına düştü! 'Hesap Bağlantıları' sekmesinden giriş yapın."
                    )
                    self._capture_error_to_telegram(
                        page, tg, "Google/Platform oturumu düşmüş, giriş gerekiyor."
                    )
                    login_warned = True
                self._safe_wait(page, 2000)
                continue

            if not room_regex or re.search(room_regex, cur, re.IGNORECASE):
                meeting_url = cur.split("?")[0]
                break

            self._safe_wait(page, 750)

        if self._stop_event.is_set():
            return None

        if not meeting_url:
            self._log(f"Oda URL'si zamanında doğrulanamadı (son adres: {last_url}).")
            self._capture_error_to_telegram(page, tg, "Toplantı bağlantısı zamanında oluşturulamadı.")
            return None

        self._safe_wait(page, 2500)
        if self._stop_event.is_set() or page.is_closed():
            return None

        self._try_click(page, provider, "join_now_button", timeout=2000)
        self._safe_wait(page, 1200)
        self._try_click(page, provider, "dismiss_ready_popup", timeout=2500)

        if cfg.get("mute_mic_on_join"):
            self._try_click(page, provider, "mic_button", timeout=2000)
        if cfg.get("mute_cam_on_join"):
            self._try_click(page, provider, "cam_button", timeout=2000)

        return meeting_url

    # ------------------------------------------------------------------
    # WhatsApp Web Paylaşım & Komut İzleme
    # ------------------------------------------------------------------
    def _send_whatsapp_link(
        self, context, existing_wa_page, cfg: Dict[str, Any], link: str, keep_open: bool
    ):
        group_name = cfg.get("whatsapp_group_name", "").strip()
        template = cfg.get("whatsapp_message_template", "{link}")
        message = template.replace("{link}", link)

        wa_page = existing_wa_page
        try:
            if wa_page is None or wa_page.is_closed():
                wa_page = context.new_page()
                wa_page.bring_to_front()
                wa_page.goto("https://web.whatsapp.com", wait_until="domcontentloaded", timeout=45000)
                self._log("WhatsApp Web yükleniyor...")
            else:
                wa_page.bring_to_front()

            chat_list_ready = False
            qr_warned = False
            deadline = time.monotonic() + 60

            while time.monotonic() < deadline and not self._stop_event.is_set():
                if wa_page.is_closed():
                    return None
                try:
                    if wa_page.locator("#pane-side").first.is_visible(timeout=500):
                        chat_list_ready = True
                        break
                except Exception:
                    pass

                if not qr_warned:
                    try:
                        qr_visible = (
                            wa_page.locator("canvas[aria-label*='QR'], canvas").first.is_visible(timeout=300)
                            or wa_page.locator("div[data-ref]").first.is_visible(timeout=300)
                        )
                        if qr_visible:
                            self._log(
                                "WhatsApp Web oturumu açık değil (QR ekranı görünüyor). "
                                "QR kodu okutabilir veya 'Hesap Bağlantıları'ndan giriş yapabilirsiniz."
                            )
                            qr_warned = True
                    except Exception:
                        pass

                self._safe_wait(wa_page, 1000)

            if self._stop_event.is_set():
                self._log("Durdurma istendi, WhatsApp gönderimi iptal edildi.")
                return wa_page

            if not chat_list_ready:
                self._log("WhatsApp Web sohbet listesi zamanında yüklenemedi.")
                return wa_page

            self._safe_wait(wa_page, 1000)

            search_selectors = [
                "#side div[contenteditable='true'][role='textbox']",
                "div[contenteditable='true'][data-tab='3']",
                "#side input[type='text']",
                "#side input",
                "div[aria-label*='Arama'][contenteditable='true']",
                "div[aria-label*='Search'][contenteditable='true']",
                "div[title*='Arama'][contenteditable='true']",
                "div[title*='Search'][contenteditable='true']",
            ]
            search_box = None
            for sel in search_selectors:
                try:
                    loc = wa_page.locator(sel).first
                    if loc.is_visible(timeout=1500):
                        search_box = loc
                        break
                except Exception:
                    continue

            if search_box is None:
                wa_page.keyboard.press("Control+Alt+/")
                self._safe_wait(wa_page, 500)
            else:
                search_box.click()
                self._safe_wait(wa_page, 250)

            wa_page.keyboard.press("Control+A")
            wa_page.keyboard.press("Backspace")
            self._type_unicode(wa_page, group_name)
            self._safe_wait(wa_page, 1500)

            opened_chat = False
            for candidate in (
                wa_page.locator("#pane-side").get_by_title(group_name, exact=True).first,
                wa_page.locator("#pane-side").get_by_title(group_name, exact=False).first,
                wa_page.locator("#side").get_by_title(group_name, exact=False).first,
                wa_page.locator("#pane-side").get_by_text(group_name, exact=False).first,
            ):
                try:
                    if candidate.is_visible(timeout=2000):
                        candidate.click(timeout=5000)
                        opened_chat = True
                        break
                except Exception:
                    continue

            if not opened_chat:
                wa_page.keyboard.press("Enter")

            self._safe_wait(wa_page, 1000)

            msg_selectors = [
                "footer div[contenteditable='true'][role='textbox']",
                "footer div[contenteditable='true'][data-tab='10']",
                "footer div[contenteditable='true']",
                "div[aria-placeholder*='mesaj'][contenteditable='true']",
                "div[aria-placeholder*='message'][contenteditable='true']",
            ]
            msg_box = None
            for sel in msg_selectors:
                try:
                    loc = wa_page.locator(sel).first
                    if loc.is_visible(timeout=3000):
                        msg_box = loc
                        break
                except Exception:
                    continue

            if msg_box is None:
                self._log(
                    f"WhatsApp mesaj kutusu bulunamadı (grup adı eşleşmemiş olabilir: '{group_name}')."
                )
                return wa_page

            msg_box.click()
            self._safe_wait(wa_page, 200)
            for idx, line in enumerate(message.split("\n")):
                if idx > 0:
                    wa_page.keyboard.down("Shift")
                    wa_page.keyboard.press("Enter")
                    wa_page.keyboard.up("Shift")
                self._type_unicode(wa_page, line)
            wa_page.keyboard.press("Enter")
            self._safe_wait(wa_page, 1500)
            self._log(f"WhatsApp grubuna link gönderildi: {group_name}")

            if not keep_open:
                wa_page.close()
                return None
            return wa_page
        except Exception as exc:
            self._log(f"WhatsApp gönderim hatası: {exc}")
            return wa_page

    def _check_whatsapp_command(self, wa_page, keyword: str, sent_link: str) -> bool:
        if wa_page is None or wa_page.is_closed() or not keyword:
            return False
        try:
            texts = wa_page.evaluate(
                """() => Array.from(document.querySelectorAll('span.selectable-text')).slice(-12).map(e => e.innerText || '')"""
            )
            seen_link = False
            kw = keyword.lower().strip()
            for t in texts:
                if sent_link in t:
                    seen_link = True
                    continue
                if seen_link and kw in t.lower():
                    return True
        except Exception:
            pass
        return False

    # ------------------------------------------------------------------
    # Toplantı İçi İzleme Döngüsü
    # ------------------------------------------------------------------
    def _monitor_room(
        self,
        meet_page,
        wa_page,
        provider: Dict[str, Any],
        cfg: Dict[str, Any],
        tg: TelegramBotClient,
        whitelist: WhitelistManager,
        recorder_bot: Optional[LocalRecorderBot],
        baseline_count: int,
        room_start_ts: float,
        session_start_ts: float,
    ) -> str:
        webrtc = WebRTCMonitor()
        cloud_rec_started = False
        cloud_rec_attempts = 0
        tiled_applied = False
        meeting_had_guests = False
        empty_since_ts: Optional[float] = None
        keyword = (cfg.get("shutdown_keyword") or "!kapat").strip().lower()
        sent_link = self._get_live_url(meet_page).split("?")[0]
        ended_texts = self._get_ended_texts(provider)

        if (
            cfg.get("cloud_recording_enabled")
            and provider.get("supports_cloud_recording")
            and cfg.get("cloud_recording_trigger") == "immediate"
        ):
            cloud_rec_attempts += 1
            cloud_rec_started = self._start_cloud_recording(meet_page, provider, tg)
            self._cloud_recording_active = cloud_rec_started

        self._update_recording_badge(
            cloud_rec_started, bool(recorder_bot and recorder_bot.is_recording)
        )

        while not self._stop_event.is_set():
            if meet_page.is_closed():
                self._log("Toplantı tarayıcı penceresi kapatıldı.")
                return "manual_stop"

            now = time.monotonic()

            if recorder_bot:
                recorder_bot.check_health()

            # 0) Maksimum oturum süresi emniyet sigortası
            max_hours = float(cfg.get("max_session_hours") or 0)
            if max_hours > 0 and (now - session_start_ts) >= max_hours * 3600:
                self._log(f"Emniyet sigortası: {max_hours} saat doldu, oturum sonlandırılıyor.")
                return "end_with_shutdown"

            # 1) Süre limiti yenileme kontrolü (40 / 60 dk)
            if cfg.get("auto_renew_enabled"):
                limit_sec = max(5, int(cfg.get("auto_renew_limit_min", 60))) * 60
                lead_sec = max(1, int(cfg.get("auto_renew_lead_min", 2))) * 60
                time_warning = self._page_contains_any_text(
                    meet_page, self._selectors(provider, "time_limit_warning_texts")
                )
                if (now - room_start_ts) >= max(60, limit_sec - lead_sec) or time_warning:
                    self._send_meet_chat(
                        meet_page,
                        provider,
                        "Süre limiti yaklaşıyor. Birazdan yeni toplantı bağlantısı paylaşılacak...",
                    )
                    return "renew"

            # 2) Katılımcı onaylama + Katılımcılar panelini geri kapatma
            self._handle_waiting_participants(meet_page, provider, cfg, whitelist, tg)

            # 3) Katılımcı sayısı okuma
            count = self._read_participant_count(meet_page, provider)
            if count is not None:
                self._emit_state(participants=count)
                if count > baseline_count:
                    meeting_had_guests = True
                    empty_since_ts = None

                    if not tiled_applied and (
                        cfg.get("auto_tiled_layout")
                        or cfg.get("meeting_layout_mode") in ("tiled", "spotlight", "sidebar")
                        or cfg.get("hide_tiles_without_video")
                    ):
                        if self._apply_tiled_layout(meet_page, provider):
                            tiled_applied = True

                    if (
                        cfg.get("cloud_recording_enabled")
                        and provider.get("supports_cloud_recording")
                        and not cloud_rec_started
                        and cloud_rec_attempts < 2
                        and cfg.get("cloud_recording_trigger") == "first_participant"
                    ):
                        cloud_rec_attempts += 1
                        cloud_rec_started = self._start_cloud_recording(meet_page, provider, tg)
                        self._cloud_recording_active = cloud_rec_started
                        self._update_recording_badge(
                            cloud_rec_started, bool(recorder_bot and recorder_bot.is_recording)
                        )

                elif (
                    cfg.get("monitor_participant_count")
                    and meeting_had_guests
                    and count <= baseline_count
                ):
                    if empty_since_ts is None:
                        empty_since_ts = now
                        self._log("Odada katılımcı kalmadı, tolerans sayacı başlatıldı...")
                    elif (now - empty_since_ts) >= int(cfg.get("empty_room_grace_sec", 120)):
                        self._log("Boş oda tolerans süresi doldu, toplantı sonlandırılıyor.")
                        return "end_with_shutdown"

            # 4) Kesin komut kontrolü: Telegram + WhatsApp + Meet Sohbeti
            if cfg.get("telegram_enabled") and tg.is_configured():
                for msg in tg.poll_new_messages():
                    low = msg.lower()
                    if keyword in low or "/kapat" in low:
                        self._log(f"Telegram üzerinden kapatma komutu alındı: {msg}")
                        return "end_with_shutdown"
                    if "devam" in low or "continue" in low:
                        webrtc.reset_activity()

            if self._check_whatsapp_command(wa_page, keyword, sent_link):
                self._log("WhatsApp grubundan kapatma komutu alındı.")
                return "end_with_shutdown"

            chat_cmd = self._check_meet_chat(meet_page, provider, keyword)
            if chat_cmd == "shutdown":
                self._log("Toplantı sohbetinden kapatma komutu alındı.")
                return "end_with_shutdown"
            elif chat_cmd == "continue":
                webrtc.reset_activity()

            # 5) WebRTC Medya/Ses akışı takibi
            if cfg.get("monitor_webrtc") and meeting_had_guests:
                stats = webrtc.sample(meet_page)
                self._emit_state(
                    webrtc="status_webrtc_active" if stats.get("active") else "status_webrtc_idle"
                )
                idle_limit = int(cfg.get("webrtc_idle_sec", 600))
                prompt_grace = int(cfg.get("webrtc_prompt_grace_sec", 120))

                if webrtc.seconds_idle() >= idle_limit:
                    if webrtc.prompt_sent_ts == 0.0:
                        webrtc.prompt_sent_ts = now
                        self._log("WebRTC akışı uzun süredir boşta; sohbete aktif yoklama gönderiliyor.")
                        self._send_meet_chat(
                            meet_page,
                            provider,
                            f"QuorumDesk: Aktivite algılanmadı. {prompt_grace} sn içinde kapatılacak; devam etmek için 'devam' yazın.",
                        )
                    elif (now - webrtc.prompt_sent_ts) >= prompt_grace:
                        self._log("Aktif yoklamaya yanıt gelmedi, oturum sonlandırılıyor.")
                        return "end_with_shutdown"

            # 6) Toplantı kendiliğinden kapandıysa
            if self._page_contains_any_text(meet_page, ended_texts):
                self._log("Toplantı ekranının kapandığı algılandı.")
                return "end_with_shutdown"

            for _ in range(3):
                if self._stop_event.is_set() or meet_page.is_closed():
                    return "manual_stop"
                self._safe_wait(meet_page, 1000)

        return "manual_stop"

    # ------------------------------------------------------------------
    # Katılımcı Kabulü + Yan Panel Kapatma + Whitelist
    # ------------------------------------------------------------------
    def _waiting_row_selectors(self, provider: Dict[str, Any]) -> List[str]:
        return list(
            dict.fromkeys(
                self._selectors(provider, "waiting_entry_row") + _FALLBACK_WAITING_ROW_SELECTORS
            )
        )

    def _has_visible_waiting_rows(self, page, provider: Dict[str, Any]) -> bool:
        for row_sel in self._waiting_row_selectors(provider):
            try:
                loc = page.locator(row_sel)
                total = min(loc.count(), 5)
                for idx in range(total):
                    if loc.nth(idx).is_visible(timeout=150):
                        return True
            except Exception:
                continue
        return False

    def _close_people_panel(self, page, provider: Dict[str, Any]) -> bool:
        """Açık kalan Katılımcılar/Kayıt/Sohbet (aside) yan panelini kapatır."""
        if page is None or page.is_closed():
            return False

        close_selectors = [
            "aside button[aria-label*='Kapat' i]",
            "aside button[aria-label*='Close' i]",
            "div[role='complementary'] button[aria-label*='Kapat' i]",
            "div[role='complementary'] button[aria-label*='Close' i]",
            "button[aria-label*='Kullanıcılar' i][aria-pressed='true']",
            "button[aria-label*='Kişiler' i][aria-pressed='true']",
            "button[aria-label*='People' i][aria-pressed='true']",
        ]
        if self._try_click_list(page, close_selectors, timeout=350):
            return True

        try:
            closed = page.evaluate(
                """() => {
                    const panels = Array.from(document.querySelectorAll("aside, [role='complementary']"));
                    for (const panel of panels) {
                        const rect = panel.getBoundingClientRect();
                        if (rect.width < 120 || rect.height < 120) continue;
                        const btns = Array.from(panel.querySelectorAll("button"));
                        for (const b of btns) {
                            const lbl = (b.getAttribute('aria-label') || '').toLowerCase();
                            const txt = (b.innerText || '').trim().toLowerCase();
                            if (lbl.includes('kapat') || lbl.includes('close') || txt === 'close') {
                                b.click();
                                return true;
                            }
                        }
                    }
                    return false;
                }"""
            )
            return bool(closed)
        except Exception:
            return False

    def _click_visible_waiting_pill_dom(self, page) -> Optional[str]:
        """
        Gizli aria-live etiketlerini ve onay sonrası 'check'/'done' şeritlerini atlayarak
        ekranda gerçekten görünür olan bekleme butonunu / 'davetli bekliyor' / 'Görüntüle' öğesini tıklar.
        """
        try:
            clicked_label = page.evaluate(
                """() => {
                    const patterns = [
                        'davetli bekliyor',
                        'kişi bekliyor',
                        'katılmak istiyor',
                        'bekleyen davetli',
                        'bekleyenler',
                        'katılma isteği',
                        'waiting to join',
                        'wants to join',
                        'waiting in lobby'
                    ];
                    const viewPatterns = ['görüntüle', 'view'];

                    const isVisible = (el) => {
                        if (!el) return false;
                        const style = window.getComputedStyle(el);
                        if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') === 0) {
                            return false;
                        }
                        const rect = el.getBoundingClientRect();
                        return rect.width > 12 && rect.height > 12 && rect.bottom > 0 && rect.right > 0;
                    };

                    const isDonePill = (txt) => (
                        (txt.includes('check') || txt.includes('done')) && !txt.includes('person_add')
                    );

                    const candidates = Array.from(document.querySelectorAll("button, [role='button']"));

                    for (const el of candidates) {
                        if (!isVisible(el) || el.disabled) continue;
                        const text = (el.innerText || '').trim().toLowerCase();
                        const label = (el.getAttribute('aria-label') || '').trim().toLowerCase();
                        const combined = text + ' ' + label;
                        if (isDonePill(text)) continue;
                        if (patterns.some((p) => combined.includes(p))) {
                            el.click();
                            return (el.innerText || el.getAttribute('aria-label') || 'Bekleme butonu').trim().slice(0, 60);
                        }
                    }

                    const allDivs = Array.from(document.querySelectorAll('div, span'));
                    for (const node of allDivs) {
                        if (!isVisible(node)) continue;
                        if (node.childElementCount > 4) continue;
                        const txt = (node.innerText || '').trim().toLowerCase();
                        if (!txt || txt.length > 90) continue;
                        if (isDonePill(txt)) continue;
                        if (patterns.some((p) => txt.includes(p))) {
                            const container = node.closest("button, [role='button'], [role='alert'], [role='status'], [role='dialog']") || node.parentElement;
                            if (container) {
                                const containerText = (container.innerText || '').trim().toLowerCase();
                                if (isDonePill(containerText)) continue;
                                const innerBtns = Array.from(container.querySelectorAll("button, [role='button']"));
                                for (const b of innerBtns) {
                                    if (!isVisible(b) || b.disabled) continue;
                                    const bt = (b.innerText || b.getAttribute('aria-label') || '').trim().toLowerCase();
                                    if (viewPatterns.some((v) => bt === v || bt.includes(v))) {
                                        b.click();
                                        return (b.innerText || 'Görüntüle').trim();
                                    }
                                }
                                container.click();
                                return txt.slice(0, 60);
                            }
                        }
                    }

                    return null;
                }"""
            )
            return str(clicked_label) if clicked_label else None
        except Exception:
            return None

    def _open_waiting_panel_if_needed(self, page, provider: Dict[str, Any]) -> bool:
        if self._has_visible_waiting_rows(page, provider):
            return False

        now = time.monotonic()
        if (now - self._last_waiting_panel_open_ts) < 4.0:
            return False

        clicked = self._click_visible_waiting_pill_dom(page)
        if clicked:
            self._last_waiting_panel_open_ts = now
            self._waiting_panel_opened_by_bot = True
            self._log(f"Bekleyenler bildirimi tıklandı ({clicked}).")
            self._safe_wait(page, 650)
            return True

        return False

    def _handle_waiting_participants(
        self,
        page,
        provider: Dict[str, Any],
        cfg: Dict[str, Any],
        whitelist: WhitelistManager,
        tg: TelegramBotClient,
    ) -> None:
        if page is None or page.is_closed():
            return

        admit_selectors = list(
            dict.fromkeys(
                self._selectors(provider, "admit_single_button") + _FALLBACK_ADMIT_SELECTORS
            )
        )
        deny_selectors = list(
            dict.fromkeys(
                self._selectors(provider, "deny_single_button") + _FALLBACK_DENY_SELECTORS
            )
        )

        use_wl = cfg.get("whitelist_enabled") and provider.get("supports_whitelist")
        acted_any = False

        if not use_wl:
            if self._try_click(page, provider, "admit_all_button", timeout=300):
                self._log("Bekleyen tüm katılımcılar kabul edildi.")
                acted_any = True
            elif self._try_click_list(page, admit_selectors, timeout=300):
                self._log("Bekleyen katılımcı kabul edildi.")
                acted_any = True
            elif self._open_waiting_panel_if_needed(page, provider):
                if self._try_click(page, provider, "admit_all_button", timeout=650):
                    self._log("Bekleyen tüm katılımcılar kabul edildi.")
                    acted_any = True
                elif self._try_click_list(page, admit_selectors, timeout=650):
                    self._log("Bekleyen katılımcı kabul edildi.")
                    acted_any = True
                elif self._click_by_text_regex(
                    page, r"^Tümünü kabul et$|^Kabul et$|^İzin ver$|^Admit all$|^Admit$", timeout=650
                ):
                    self._log("Bekleyen katılımcı kabul edildi.")
                    acted_any = True

            if acted_any or self._waiting_panel_opened_by_bot:
                self._safe_wait(page, 400)
                if not self._has_visible_waiting_rows(page, provider):
                    self._close_people_panel(page, provider)
                    self._waiting_panel_opened_by_bot = False
            return

        # Whitelist açık
        self._open_waiting_panel_if_needed(page, provider)

        unknown_action = cfg.get("whitelist_unknown_action", "wait")
        processed_names = set()

        for row_sel in self._waiting_row_selectors(provider):
            try:
                rows = page.locator(row_sel)
                total = rows.count()
                for i in range(total):
                    row = rows.nth(i)
                    if not row.is_visible(timeout=200):
                        continue
                    raw_text = (row.inner_text(timeout=600) or "").strip()
                    lines = [
                        ln.strip()
                        for ln in raw_text.splitlines()
                        if ln.strip()
                        and ln.strip().lower()
                        not in (
                            "kabul et",
                            "izin ver",
                            "reddet",
                            "admit",
                            "deny",
                            "bu görüşmeye katılmak istiyor",
                            "bir kişi bu görüşmeye katılmak istiyor",
                            "wants to join this call",
                        )
                    ]
                    name_guess = lines[0] if lines else ""
                    if not name_guess or name_guess.lower() in processed_names:
                        continue
                    processed_names.add(name_guess.lower())

                    if whitelist.is_allowed(name_guess):
                        for admit_sel in admit_selectors:
                            btn = row.locator(admit_sel).first
                            if btn.is_visible(timeout=350):
                                btn.click()
                                self._log(f"[Whitelist] Kabul edildi: {name_guess}")
                                acted_any = True
                                break
                    else:
                        if unknown_action == "deny":
                            for deny_sel in deny_selectors:
                                btn = row.locator(deny_sel).first
                                if btn.is_visible(timeout=350):
                                    btn.click()
                                    self._log(f"[Whitelist] Reddedildi: {name_guess}")
                                    acted_any = True
                                    break
                        elif unknown_action == "notify_telegram":
                            if whitelist.should_notify_unknown(name_guess):
                                self._log(f"[Whitelist] Bekletiliyor (listede yok): {name_guess}")
                                tg.send_message(
                                    f"⏳ <b>İzinli listede olmayan katılımcı bekliyor:</b> {name_guess}"
                                )
            except Exception:
                continue

        if acted_any or self._waiting_panel_opened_by_bot:
            self._safe_wait(page, 450)
            if not self._has_visible_waiting_rows(page, provider):
                self._close_people_panel(page, provider)
                self._waiting_panel_opened_by_bot = False

    def _read_participant_count(self, page, provider: Dict[str, Any]) -> Optional[int]:
        if page is None or page.is_closed():
            return None
        for sel in self._selectors(provider, "participant_count"):
            try:
                loc = page.locator(sel).first
                if loc.is_visible(timeout=250):
                    txt = (loc.inner_text(timeout=250) or "").strip()
                    digits = re.findall(r"\d+", txt)
                    if digits:
                        return int(digits[0])
            except Exception:
                continue

        # Yedek: Güncel Google Meet sağ üst köşe katılımcı rozeti
        try:
            val = page.evaluate(
                r"""() => {
                    const isVisible = (el) => {
                        if (!el) return false;
                        const st = window.getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') === 0) return false;
                        const r = el.getBoundingClientRect();
                        return r.width > 0 && r.height > 0;
                    };

                    const labeled = Array.from(document.querySelectorAll("button[aria-label], [role='button'][aria-label]"));
                    for (const el of labeled) {
                        if (!isVisible(el)) continue;
                        const lbl = (el.getAttribute('aria-label') || '').toLowerCase();
                        if (
                            lbl.includes('kişi') ||
                            lbl.includes('katılımcı') ||
                            lbl.includes('kullanıcı') ||
                            lbl.includes('people') ||
                            lbl.includes('participant') ||
                            lbl.includes('everyone')
                        ) {
                            const combined = (el.innerText || '') + ' ' + lbl;
                            const m = combined.match(/\b(\d{1,3})\b/);
                            if (m) return parseInt(m[1], 10);
                        }
                    }

                    const topRightEls = Array.from(document.querySelectorAll("button, [role='button'], div, span"));
                    for (const el of topRightEls) {
                        if (!isVisible(el) || el.childElementCount > 1) continue;
                        const r = el.getBoundingClientRect();
                        if (r.top >= 0 && r.top < 120 && r.left > window.innerWidth * 0.65) {
                            const txt = (el.innerText || '').trim();
                            if (/^\d{1,3}$/.test(txt)) {
                                return parseInt(txt, 10);
                            }
                        }
                    }
                    return null;
                }"""
            )
            if isinstance(val, int) and val >= 1:
                return val
        except Exception:
            pass
        return None

    def _apply_tiled_layout(self, page, provider: Dict[str, Any]) -> bool:
        try:
            cfg = self._cfg.all()
            mode = str(cfg.get("meeting_layout_mode") or "").strip().lower()
            if not mode:
                mode = "tiled" if cfg.get("auto_tiled_layout") else "auto"
            hide_no_video = bool(cfg.get("hide_tiles_without_video", False))

            if mode == "auto" and not hide_no_video:
                return True

            if not self._selectors(provider, "more_options_button"):
                if self._try_click(page, provider, "tiled_layout_option", timeout=1200):
                    self._log("Döşemeli görünüm etkinleştirildi.")
                return True

            self._wake_bottom_toolbar(page, press_escape=False)

            if not self._try_click(page, provider, "more_options_button", timeout=1500):
                return True

            self._safe_wait(page, 600)
            opened_view = (
                self._try_click(page, provider, "change_layout_item", timeout=1500)
                or self._click_by_text_regex(
                    page, r"Görünümü ayarla|Adjust view|Düzeni değiştir|Change layout", timeout=1000
                )
            )
            if not opened_view:
                page.keyboard.press("Escape")
                return True

            self._safe_wait(page, 700)

            layout_map = {
                "tiled": ("tiled_layout_option", r"Karo \(eski\)|Tiled \(legacy\)|Döşemeli|Tiled", "Karo (eski)"),
                "spotlight": ("spotlight_layout_option", r"^Odak$|^Spotlight$", "Odak"),
                "sidebar": ("sidebar_layout_option", r"Kenar çubuğu|Sidebar", "Kenar çubuğu"),
                "auto": ("auto_layout_option", r"Otomatik \(dinamik\)|Auto \(dynamic\)", "Otomatik (dinamik)"),
            }
            sel_key, rx_pat, label_tr = layout_map.get(mode, layout_map["tiled"])

            selected = (
                self._try_click(page, provider, sel_key, timeout=1200)
                or self._click_by_text_regex(page, rx_pat, timeout=1000)
            )
            if selected:
                self._log(f"Görünüm düzeni ayarlandı: {label_tr}")
                self._safe_wait(page, 400)

            if hide_no_video:
                if self._enable_hide_non_video_tiles(page, provider):
                    self._log("'Videosu olmayan karoları gizle' etkinleştirildi.")
                    self._safe_wait(page, 300)

            self._try_click_list(
                page,
                [
                    "div[role='dialog'] button[aria-label*='Kapat' i]",
                    "div[role='dialog'] button[aria-label*='Close' i]",
                ],
                timeout=600,
            )
            page.keyboard.press("Escape")
            return True
        except Exception as exc:
            logger.debug("Görünüm düzeni hatası: %s", exc)
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            return True

    def _enable_hide_non_video_tiles(self, page, provider: Dict[str, Any]) -> bool:
        """'Videosu olmayan karoları gizle' anahtarı kapalıysa (aria-checked='false') açar."""
        try:
            res = page.evaluate(
                """() => {
                    const dialog = document.querySelector("div[role='dialog']");
                    if (!dialog) return false;
                    const switches = Array.from(dialog.querySelectorAll("button[role='switch'], input[type='checkbox']"));
                    if (!switches.length) return false;

                    const target = switches.find((sw) => {
                        const lbl = (sw.getAttribute('aria-label') || '').toLowerCase();
                        const rowTxt = (sw.parentElement && sw.parentElement.innerText ? sw.parentElement.innerText : '').toLowerCase();
                        return lbl.includes('video') || lbl.includes('karo') || rowTxt.includes('video') || rowTxt.includes('karo');
                    }) || switches[switches.length - 1];

                    const checked = target.getAttribute('aria-checked');
                    if (checked === 'false' || target.checked === false) {
                        target.click();
                        return true;
                    }
                    return checked === 'true' || target.checked === true;
                }"""
            )
            if res:
                return True
        except Exception:
            pass
        return self._try_click(page, provider, "hide_non_video_tiles_toggle", timeout=800)

    def _send_meet_chat(self, page, provider: Dict[str, Any], text: str) -> None:
        try:
            if self._try_click(page, provider, "chat_panel_button", timeout=1500):
                self._safe_wait(page, 600)
                for sel in self._selectors(provider, "chat_input"):
                    loc = page.locator(sel).first
                    if loc.is_visible(timeout=1200):
                        loc.fill(text)
                        loc.press("Enter")
                        self._safe_wait(page, 300)
                        break
                self._close_people_panel(page, provider)
        except Exception:
            pass

    def _check_meet_chat(self, page, provider: Dict[str, Any], keyword: str) -> Optional[str]:
        if page is None or page.is_closed():
            return None
        for sel in self._selectors(provider, "chat_messages"):
            try:
                nodes = page.locator(sel)
                count = nodes.count()
                if count == 0:
                    continue
                last_text = (nodes.nth(count - 1).inner_text(timeout=400) or "").lower().strip()
                if keyword and keyword in last_text:
                    return "shutdown"
                if last_text in ("devam", "continue"):
                    return "continue"
            except Exception:
                continue
        return None

    # ------------------------------------------------------------------
    # Bulut Kaydı Başlatma / Durdurma ve Kesin Sonlandırma Doğrulaması
    # ------------------------------------------------------------------
    def _is_cloud_recording_badge_visible(self, page, provider: Dict[str, Any]) -> bool:
        if page is None or page.is_closed():
            return False
        for sel in self._selectors(provider, "active_recording_badge"):
            try:
                if page.locator(sel).first.is_visible(timeout=250):
                    return True
            except Exception:
                continue
        try:
            found = page.evaluate(
                r"""() => {
                    const els = Array.from(document.querySelectorAll("button, [role='button']"));
                    for (const el of els) {
                        const r = el.getBoundingClientRect();
                        if (r.width < 20 || r.height < 16 || r.top < 0 || r.top > 130 || r.left < window.innerWidth * 0.5) continue;
                        const txt = (el.innerText || '').toLowerCase();
                        const lbl = (el.getAttribute('aria-label') || '').toLowerCase();
                        if (txt.includes('kayıt') || txt.includes('recording') || lbl.includes('kayıt') || lbl.includes('recording')) {
                            return true;
                        }
                    }
                    return false;
                }"""
            )
            return bool(found)
        except Exception:
            return False

    def _start_cloud_recording(
        self, page, provider: Dict[str, Any], tg: TelegramBotClient
    ) -> bool:
        """
        4 adımlı bulut kaydı başlatma akışı:
        1) Kırmızı kapatma tuşunun yanındaki üç nokta (...) menüsü
        2) Menüdeki 'Kayıt' öğesi
        3) Sağ yan paneldeki 'Kaydı başlat' düğmesi
        4) 'Herkes hazır olduğundan emin olun' penceresinde 'Başlat' onayı
        """
        if page is None or page.is_closed():
            return False

        try:
            self._log("Bulut kaydı başlatılıyor (1/4: Üç nokta menüsü açılıyor)...")
            self._wake_bottom_toolbar(page, press_escape=True)

            opened_menu = self._try_click(page, provider, "more_options_button", timeout=1500)
            if not opened_menu:
                opened_menu = self._click_by_text_regex(
                    page,
                    r"Diğer seçenekler|Daha fazla seçenek|More options",
                    timeout=900,
                )
            if not opened_menu:
                opened_menu = self._try_click(page, provider, "meeting_tools_button", timeout=1200)

            if not opened_menu:
                self._capture_error_to_telegram(page, tg, "Üç nokta / toplantı menüsü bulunamadı.")
                return False

            self._safe_wait(page, 800)

            self._log("Bulut kaydı başlatılıyor (2/4: 'Kayıt' seçiliyor)...")
            clicked_rec_item = False

            # Material ikon metinlerini (örn. 'radio_button_checked\nKayıt') de yakalayan DOM koordinat araması
            try:
                rec_target = page.evaluate(
                    r"""() => {
                        const isVisible = (el) => {
                            if (!el) return false;
                            const st = window.getComputedStyle(el);
                            if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') === 0) {
                                return false;
                            }
                            const r = el.getBoundingClientRect();
                            return r.width > 20 && r.height > 16 && r.bottom > 0 && r.right > 0;
                        };

                        const items = Array.from(document.querySelectorAll(
                            "[role='menuitem'], [role='option'], li, button, [role='button'], div"
                        ));

                        let best = null;
                        for (const el of items) {
                            if (!isVisible(el)) continue;
                            if (el.getAttribute('aria-disabled') === 'true' || el.disabled) continue;
                            if (el.childElementCount > 6) continue;

                            const raw = (el.innerText || el.textContent || '').trim();
                            if (!raw || raw.length > 60) continue;
                            const low = raw.toLowerCase();
                            if (
                                low.includes('kullanılamıyor') ||
                                low.includes('izniniz yok') ||
                                low.includes('unavailable') ||
                                low.includes('durdur') ||
                                low.includes('stop')
                            ) {
                                continue;
                            }

                            const lines = raw.split(/\r?\n/).map((s) => s.trim().toLowerCase()).filter(Boolean);
                            const exactLine = lines.some((ln) => ln === 'kayıt' || ln === 'recording' || ln === 'record');
                            if (!exactLine) continue;

                            const r = el.getBoundingClientRect();
                            const area = r.width * r.height;
                            if (!best || area < best.area) {
                                best = { x: r.left + r.width / 2, y: r.top + r.height / 2, area };
                            }
                        }
                        return best;
                    }"""
                )
                if isinstance(rec_target, dict) and "x" in rec_target and "y" in rec_target:
                    page.mouse.click(float(rec_target["x"]), float(rec_target["y"]))
                    clicked_rec_item = True
            except Exception:
                pass

            if not clicked_rec_item:
                rec_selectors = [
                    "[role='menuitem']:has-text('Kayıt')",
                    "[role='menuitem']:has-text('Recording')",
                    "[role='menuitem']:has-text('Record')",
                ] + self._selectors(provider, "record_menu_item")
                for sel in rec_selectors:
                    try:
                        loc = page.locator(sel)
                        total = min(loc.count(), 5)
                        for idx in range(total):
                            item = loc.nth(idx)
                            if item.is_visible(timeout=500):
                                txt = (item.inner_text(timeout=400) or "").lower()
                                if "kullanılamıyor" in txt or "durdur" in txt or "stop" in txt:
                                    continue
                                item.click(timeout=1500)
                                clicked_rec_item = True
                                break
                        if clicked_rec_item:
                            break
                    except Exception:
                        continue

            if not clicked_rec_item:
                page.keyboard.press("Escape")
                self._log("'Kayıt' menü öğesi bulunamadı (bu hesapta kayıt açık olmayabilir).")
                return False

            self._safe_wait(page, 900)

            self._log("Bulut kaydı başlatılıyor (3/4: 'Kaydı başlat' tıklanıyor)...")
            clicked_start = self._try_click(page, provider, "start_recording_button", timeout=1500)
            if not clicked_start:
                clicked_start = self._click_by_text_regex(
                    page,
                    r"^\s*Kaydı başlat\s*$|^\s*Start recording\s*$",
                    timeout=1200,
                )
            if not clicked_start:
                self._close_people_panel(page, provider)
                self._log("'Kaydı başlat' düğmesi bulunamadı veya pasif.")
                return False

            self._safe_wait(page, 900)

            self._log("Bulut kaydı başlatılıyor (4/4: 'Başlat' onaylanıyor)...")
            confirmed = False
            for sel in (
                "div[role='dialog'] button:has-text('Başlat')",
                "div[role='alertdialog'] button:has-text('Başlat')",
                "div[role='dialog'] button:has-text('Start')",
                "div[role='alertdialog'] button:has-text('Start')",
            ):
                try:
                    btn = page.locator(sel).last
                    if btn.is_visible(timeout=1500):
                        btn.click(timeout=2000)
                        confirmed = True
                        break
                except Exception:
                    continue

            if not confirmed:
                confirmed = self._click_by_text_regex(
                    page,
                    r"^\s*Başlat\s*$|^\s*Start\s*$",
                    timeout=1000,
                )

            self._safe_wait(page, 1400)
            self._close_people_panel(page, provider)

            if confirmed or self._is_cloud_recording_badge_visible(page, provider):
                self._log("Bulut kaydı başlatıldı.")
                return True

            self._log("Bulut kaydı onay penceresi doğrulanamadı.")
            return False
        except Exception as exc:
            self._log(f"Bulut kaydı başlatma hatası: {exc}")
            return False

    def _stop_cloud_recording(self, page, provider: Dict[str, Any]) -> None:
        """
        4 adımlı bulut kaydı durdurma akışı:
        1) Sağ üst kırmızı 'Kayıt' düğmesi -> 2) Açılan balon içindeki 'Kayıt' / kare simgesi
        -> 3) Sağ paneldeki 'Kaydı durdur' -> 4) Onay penceresindeki 'Kaydı durdur'.
        """
        if page is None or page.is_closed():
            return

        if not self._cloud_recording_active and not self._is_cloud_recording_badge_visible(page, provider):
            return

        try:
            self._log("Bulut kaydı durduruluyor (1/4: Sağ üst Kayıt düğmesi)...")
            opened_top = self._try_click(page, provider, "active_recording_badge", timeout=1500)
            if not opened_top:
                try:
                    top_btn = page.evaluate(
                        r"""() => {
                            const els = Array.from(document.querySelectorAll("button, [role='button']"));
                            for (const el of els) {
                                const r = el.getBoundingClientRect();
                                if (r.width < 20 || r.height < 16 || r.top < 0 || r.top > 130 || r.left < window.innerWidth * 0.5) continue;
                                const txt = (el.innerText || '').toLowerCase();
                                const lbl = (el.getAttribute('aria-label') || '').toLowerCase();
                                if (txt.includes('kayıt') || txt.includes('recording') || lbl.includes('kayıt') || lbl.includes('recording')) {
                                    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
                                }
                            }
                            return null;
                        }"""
                    )
                    if isinstance(top_btn, dict) and "x" in top_btn and "y" in top_btn:
                        page.mouse.click(float(top_btn["x"]), float(top_btn["y"]))
                        opened_top = True
                except Exception:
                    pass

            if not opened_top and self._cloud_recording_active:
                if self._try_click(page, provider, "meeting_tools_button", timeout=1200):
                    self._safe_wait(page, 600)
                    opened_top = self._try_click(page, provider, "record_menu_item", timeout=1200)

            if not opened_top:
                self._log("Aktif bulut kaydı düğmesi bulunamadı, durdurma adımı atlandı.")
                self._cloud_recording_active = False
                return

            self._safe_wait(page, 700)

            # Sağ panel zaten açıldıysa doğrudan 3/4'e, açılmadıysa üst balondan (2/4) aç
            panel_stop_clicked = self._try_click(page, provider, "stop_recording_button", timeout=400)
            if not panel_stop_clicked:
                panel_stop_clicked = self._click_by_text_regex(
                    page, r"^\s*Kaydı durdur\s*$|^\s*Stop recording\s*$", timeout=400
                )

            if not panel_stop_clicked:
                self._log("Bulut kaydı durduruluyor (2/4: Kayıt paneli açılıyor)...")
                clicked_popover = False
                for sel in (
                    "button[aria-label*='Kayıt' i]",
                    "button[aria-label*='Durdur' i]",
                    "button[aria-label*='Recording' i]",
                    "button[aria-label*='Stop' i]",
                ):
                    try:
                        loc = page.locator(sel)
                        total = min(loc.count(), 6)
                        for idx in range(total):
                            item = loc.nth(idx)
                            if item.is_visible(timeout=350):
                                box = item.bounding_box()
                                if box and 60 < box.get("y", 0) < 380 and box.get("x", 0) > 600:
                                    item.click(timeout=1200)
                                    clicked_popover = True
                                    break
                        if clicked_popover:
                            break
                    except Exception:
                        continue

                if not clicked_popover:
                    self._click_by_text_regex(
                        page, r"^\s*Kayıt\s*$|^\s*Recording\s*$", timeout=700
                    )

                self._safe_wait(page, 800)

                # Kare durdur simgesi doğrudan onay penceresi açmadıysa sağ paneldeki 'Kaydı durdur'a bas
                dialog_open = False
                for dsel in (
                    "div[role='dialog'] button:has-text('Kaydı durdur')",
                    "div[role='alertdialog'] button:has-text('Kaydı durdur')",
                    "div[role='dialog'] button:has-text('Stop recording')",
                    "div[role='alertdialog'] button:has-text('Stop recording')",
                ):
                    try:
                        if page.locator(dsel).last.is_visible(timeout=250):
                            dialog_open = True
                            break
                    except Exception:
                        continue

                if not dialog_open:
                    self._log("Bulut kaydı durduruluyor (3/4: Paneldeki 'Kaydı durdur' tıklanıyor)...")
                    if not self._try_click(page, provider, "stop_recording_button", timeout=1500):
                        self._click_by_text_regex(
                            page, r"^\s*Kaydı durdur\s*$|^\s*Stop recording\s*$", timeout=1000
                        )

            self._safe_wait(page, 800)

            self._log("Bulut kaydı durduruluyor (4/4: Onay penceresinde 'Kaydı durdur' onaylanıyor)...")
            confirmed = False
            for sel in (
                "div[role='dialog'] button:has-text('Kaydı durdur')",
                "div[role='alertdialog'] button:has-text('Kaydı durdur')",
                "div[role='dialog'] button:has-text('Stop recording')",
                "div[role='alertdialog'] button:has-text('Stop recording')",
            ):
                try:
                    btn = page.locator(sel).last
                    if btn.is_visible(timeout=1500):
                        btn.click(timeout=2000)
                        confirmed = True
                        break
                except Exception:
                    continue

            if not confirmed:
                confirmed = self._click_by_text_regex(
                    page, r"^\s*Kaydı durdur\s*$|^\s*Stop recording\s*$", timeout=1000
                )

            self._cloud_recording_active = False
            if confirmed:
                self._log("Bulut kaydı durduruldu ve onaylandı.")
                self._safe_wait(page, 1800)
            else:
                self._log("Bulut kaydı durdurma onayı doğrulanamadı.")
        except Exception as exc:
            self._log(f"Bulut kaydı durdurma hatası: {exc}")

    def _click_leave_call_button(self, page, provider: Dict[str, Any]) -> bool:
        if self._try_click(page, provider, "leave_call_button", timeout=1500):
            return True
        if self._try_click_list(page, _FALLBACK_LEAVE_SELECTORS, timeout=800):
            return True
        if self._click_by_text_regex(
            page,
            r"Çağrıdan ayrıl|Görüşmeden ayrıl|Aramadan ayrıl|Toplantıdan ayrıl|Leave call|End call",
            timeout=800,
        ):
            return True

        try:
            clicked = page.evaluate(
                """() => {
                    const buttons = Array.from(document.querySelectorAll('button'));
                    for (const btn of buttons) {
                        const rect = btn.getBoundingClientRect();
                        if (rect.width === 0 || rect.height === 0) continue;
                        const label = (btn.getAttribute('aria-label') || '').toLowerCase();
                        const txt = (btn.innerText || '').toLowerCase();
                        const bg = window.getComputedStyle(btn).backgroundColor || '';
                        const isRed = bg.includes('234, 67, 53') || bg.includes('220, 54, 46') || bg.includes('217, 48, 37');
                        if (
                            txt.includes('call_end') ||
                            label.includes('ayrıl') ||
                            label.includes('sonlandır') ||
                            label.includes('leave') ||
                            (isRed && rect.top > (window.innerHeight * 0.65))
                        ) {
                            btn.click();
                            return true;
                        }
                    }
                    return false;
                }"""
            )
            return bool(clicked)
        except Exception:
            return False

    def _graceful_end_meeting(
        self, page, provider: Dict[str, Any], cfg: Dict[str, Any], tg: TelegramBotClient
    ) -> bool:
        """
        1) Toplantı zaten kapandıysa 4 sn bekleyip çıkar.
        2) Aktif bulut kaydını durdurup onaylar.
        3) Kırmızı kapatma tuşuna basıp 'herkes için sonlandır' seçeneğini tıklar.
        4) Çıkış / yükleme ekranı gelince işlemlerin yerleşmesi için 4 sn bekler.
        """
        if page is None or page.is_closed():
            return True

        ended_texts = self._get_ended_texts(provider)

        if self._page_contains_any_text(page, ended_texts):
            self._log("Çıkış / yükleme ekranı algılandı, işlemlerin yerleşmesi için bekleniyor...")
            self._safe_wait(page, 4000)
            return True

        if cfg.get("cloud_recording_enabled") and cfg.get("stop_cloud_recording_before_end"):
            self._stop_cloud_recording(page, provider)

        for attempt in range(1, 3):
            if page.is_closed():
                return True
            self._log(f"Toplantı sonlandırılıyor (Deneme {attempt}/2)...")

            self._wake_bottom_toolbar(page, press_escape=True)

            if not self._click_leave_call_button(page, provider):
                self._log("Kırmızı kapatma butonu bulunamadı.")
                continue

            self._safe_wait(page, 1000)

            if not self._page_contains_any_text(page, ended_texts):
                clicked_end_all = self._try_click(page, provider, "end_for_everyone_button", timeout=1500)
                if not clicked_end_all:
                    self._click_by_text_regex(
                        page,
                        r"herkes için sonlandır|for everyone",
                        timeout=1500,
                    )

            verify_deadline = time.monotonic() + 7.0
            while time.monotonic() < verify_deadline:
                if page.is_closed():
                    return True
                if self._page_contains_any_text(page, ended_texts):
                    self._log("Çıkış / yükleme ekranı algılandı, 4 sn bekleniyor...")
                    self._safe_wait(page, 4000)
                    return True
                self._safe_wait(page, 700)

        self._capture_error_to_telegram(page, tg, "Toplantı sonlandırma ekranı doğrulanamadı.")
        return False

    def _update_recording_badge(self, cloud_on: bool, local_on: bool) -> None:
        if cloud_on and local_on:
            self._emit_state(recording="status_rec_both")
        elif cloud_on:
            self._emit_state(recording="status_rec_cloud")
        elif local_on:
            self._emit_state(recording="status_rec_local")
        else:
            self._emit_state(recording="status_rec_off")


def open_account_setup_browser(
    urls: List[str],
    profile_name: str = "main",
    on_log=None,
    on_finished=None,
) -> None:
    """
    Google'ın 'Bu tarayıcı güvenli olmayabilir' engelini aşmak için Playwright yerine
    sistemdeki gerçek Chrome/Edge'i doğrudan ilgili kalıcı profille açar.
    """
    profile_dir = str(get_profile_dir(profile_name))
    exe_path = _find_browser_executable()

    try:
        if exe_path:
            if on_log:
                on_log(f"Hesap kurulumu için doğal tarayıcı açılıyor ({profile_name})...")
            cmd = [
                exe_path,
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--new-window",
                "--start-maximized",
                *urls,
            ]
            proc = subprocess.Popen(cmd)
            proc.wait()
            return

        with sync_playwright() as pw:
            if on_log:
                on_log(f"Hesap kurulum tarayıcısı açılıyor ({profile_name})...")
            context = pw.chromium.launch_persistent_context(
                user_data_dir=profile_dir,
                headless=False,
                args=["--no-first-run", "--no-default-browser-check", "--start-maximized"],
                chromium_sandbox=True,
                ignore_default_args=["--enable-automation", "--no-sandbox"],
                no_viewport=True,
            )
            context.add_init_script(_STEALTH_JS)
            closed_flag = {"closed": False}
            context.on("close", lambda *_: closed_flag.__setitem__("closed", True))

            for idx, url in enumerate(urls):
                page = context.pages[0] if (idx == 0 and context.pages) else context.new_page()
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=30000)
                except Exception:
                    pass

            while not closed_flag["closed"]:
                try:
                    pages = context.pages
                    if not pages:
                        break
                    pages[0].wait_for_timeout(500)
                except Exception:
                    break

            try:
                context.close()
            except Exception:
                pass
    except Exception as exc:
        if on_log:
            on_log(f"Kurulum tarayıcısı hatası: {exc}")
    finally:
        if on_finished:
            on_finished()