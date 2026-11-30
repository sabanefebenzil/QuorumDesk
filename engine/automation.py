import html
import logging
import os
import re
import secrets
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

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
    "You ended the meeting for everyone",
    "You ended the call for everyone",
    "You left the meeting",
    "Return to home screen",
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

_IGNORED_WAITING_LINES = frozenset(
    {
        "kabul et",
        "izin ver",
        "reddet",
        "admit",
        "deny",
        "bu görüşmeye katılmak istiyor",
        "bir kişi bu görüşmeye katılmak istiyor",
        "wants to join this call",
    }
)

_CONTINUE_REPLY_RE = re.compile(r"\b(devam|continue)\b", re.IGNORECASE)


def _find_browser_executable() -> Optional[str]:
    """Playwright olmadan doğrudan açmak için sistemdeki gerçek Chrome/Edge .exe yolunu bulur."""
    if os.name != "nt":
        return None
    roots = [
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    for rel in (
        Path("Google") / "Chrome" / "Application" / "chrome.exe",
        Path("Microsoft") / "Edge" / "Application" / "msedge.exe",
    ):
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
    # Seçici & Etkileşim Yardımcıları
    # ------------------------------------------------------------------
    def _selectors(self, provider: Dict[str, Any], key: str) -> List[str]:
        return list(provider.get("selectors", {}).get(key, []))

    def _merge_selectors(self, provider: Dict[str, Any], key: str, fallbacks: List[str]) -> List[str]:
        return list(dict.fromkeys(self._selectors(provider, key) + fallbacks))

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
            dims = page.evaluate("() => ({ w: window.innerWidth || 1280, h: window.innerHeight || 720 })")
            cx = int(dims.get("w", 1280) / 2)
            cy = max(100, int(dims.get("h", 720) - 60))
            page.mouse.move(cx, cy - 80)
            self._safe_wait(page, 180)
            page.mouse.move(cx, cy)
            self._safe_wait(page, 320)
        except Exception:
            pass

    def _first_visible(self, page, selectors: List[str], timeout: int = 1200):
        if page is None or page.is_closed():
            return None
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                if loc.is_visible(timeout=timeout):
                    return loc
            except Exception:
                continue
        return None

    def _try_click(self, page, provider: Dict[str, Any], key: str, timeout: int = 2000) -> bool:
        return self._try_click_list(page, self._selectors(provider, key), timeout=timeout)

    def _try_click_list(self, page, selectors: List[str], timeout: int = 1200) -> bool:
        if page is None or page.is_closed():
            return False
        for sel in selectors:
            try:
                loc = page.locator(sel)
                for idx in range(min(loc.count(), 5)):
                    item = loc.nth(idx)
                    if item.is_visible(timeout=timeout):
                        item.click(timeout=timeout)
                        return True
            except Exception:
                continue
        return False

    def _click_dialog_button(self, page, labels: Tuple[str, ...], timeout: int = 1500) -> bool:
        """Açık dialog/alertdialog penceresindeki onay düğmesine tıklar."""
        if page is None or page.is_closed():
            return False
        for role in ("dialog", "alertdialog"):
            for label in labels:
                try:
                    btn = page.locator(f"div[role='{role}'] button:has-text('{label}')").last
                    if btn.is_visible(timeout=timeout):
                        btn.click(timeout=2000)
                        return True
                except Exception:
                    continue
        return False

    def _click_by_text_regex(self, page, pattern: str, timeout: int = 500) -> bool:
        if page is None or page.is_closed():
            return False
        rx = re.compile(pattern, re.IGNORECASE)
        for loc in (page.get_by_role("button", name=rx), page.get_by_text(rx)):
            try:
                for idx in range(min(loc.count(), 8)):
                    item = loc.nth(idx)
                    if item.is_visible(timeout=timeout) and not item.is_disabled():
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

    def _find_matching_text(self, page, texts: List[str]) -> Optional[str]:
        if not texts or page is None or page.is_closed():
            return None
        try:
            body_text = (page.inner_text("body", timeout=2000) or "").lower()
            for t in texts:
                if t.lower() in body_text:
                    return t
        except Exception:
            pass
        return None

    def _has_active_call_controls(self, page, provider: Dict[str, Any]) -> bool:
        """Ayrılma düğmesi DOM'da aktif duruyorsa toplantı hâlâ devam ediyordur."""
        if page is None or page.is_closed():
            return False
        leave_sels = self._merge_selectors(provider, "leave_call_button", _FALLBACK_LEAVE_SELECTORS)
        try:
            return bool(
                page.evaluate(
                    """(sels) => {
                        for (const s of sels) {
                            try {
                                const el = document.querySelector(s);
                                if (el && window.getComputedStyle(el).display !== 'none') return true;
                            } catch (_) {}
                        }
                        return false;
                    }""",
                    [s for s in leave_sels if ":has(" not in s and ":text-is(" not in s],
                )
            )
        except Exception:
            return False

    def _capture_error_to_telegram(self, page, tg: TelegramBotClient, caption: str) -> None:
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
                "--start-fullscreen" if cfg.get("fullscreen_mode") else "--start-maximized",
            ]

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
                context.grant_permissions(["microphone", "camera"], origin="https://meet.google.com")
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

                    outcome, end_reason = self._monitor_room(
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

                    if recorder_bot:
                        recorder_bot.stop()
                        recorder_bot = None
                    self._update_recording_badge(False, False)

                    if outcome == "renew":
                        self._emit_state(status="status_renewing")
                        self._log(f"Oda yenileniyor: {end_reason}")
                        self._graceful_end_meeting(meet_page, provider, cfg, tg)
                        part_number += 1
                        continue

                    verified = self._graceful_end_meeting(meet_page, provider, cfg, tg)
                    self._log(
                        "Toplantının kesin olarak sonlandığı doğrulandı."
                        if verified
                        else "Sonlandırma ekranı doğrulanamadı, tarayıcı güvenli kapatılıyor."
                    )

                    if cfg.get("portal_enabled") and portal.is_configured():
                        portal.mark_meeting_ended()
                        self._emit_state(portal="status_disconnected")

                    if cfg.get("telegram_enabled") and tg.is_configured():
                        safe_reason = html.escape(end_reason or "Bilinmeyen neden.")
                        tg.send_message(
                            f"🔴 <b>Toplantı sonlandırıldı.</b>\n"
                            f"📌 <b>Sebep:</b> {safe_reason}"
                        )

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
                    self._log("Oturum giriş sayfasına düştü! 'Hesap Bağlantıları' sekmesinden giriş yapın.")
                    self._capture_error_to_telegram(page, tg, "Google/Platform oturumu düşmüş, giriş gerekiyor.")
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
        self._try_click(page, provider, "dismiss_ready_popup", timeout=2000)

        if cfg.get("mute_mic_on_join"):
            self._try_click(page, provider, "mic_button", timeout=2000)
        if cfg.get("mute_cam_on_join"):
            self._try_click(page, provider, "cam_button", timeout=2000)

        return meeting_url

    # ------------------------------------------------------------------
    # WhatsApp Web Link Paylaşımı & Komut İzleme
    # ------------------------------------------------------------------
    def _send_whatsapp_link(
        self, context, existing_wa_page, cfg: Dict[str, Any], link: str, keep_open: bool
    ):
        group_name = cfg.get("whatsapp_group_name", "").strip()
        message = cfg.get("whatsapp_message_template", "{link}").replace("{link}", link)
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
                if self._first_visible(wa_page, ["#pane-side"], timeout=500):
                    chat_list_ready = True
                    break
                if not qr_warned and self._first_visible(
                    wa_page, ["canvas[aria-label*='QR']", "canvas", "div[data-ref]"], timeout=300
                ):
                    self._log(
                        "WhatsApp Web oturumu açık değil (QR ekranı görünüyor). "
                        "QR kodu okutabilir veya 'Hesap Bağlantıları'ndan giriş yapabilirsiniz."
                    )
                    qr_warned = True
                self._safe_wait(wa_page, 1000)

            if self._stop_event.is_set():
                self._log("Durdurma istendi, WhatsApp gönderimi iptal edildi.")
                return wa_page

            if not chat_list_ready:
                self._log("WhatsApp Web sohbet listesi zamanında yüklenemedi.")
                return wa_page

            self._safe_wait(wa_page, 800)

            search_box = self._first_visible(
                wa_page,
                [
                    "#side div[contenteditable='true'][role='textbox']",
                    "div[contenteditable='true'][data-tab='3']",
                    "#side input[type='text']",
                    "#side input",
                    "div[aria-label*='Arama'][contenteditable='true']",
                    "div[aria-label*='Search'][contenteditable='true']",
                ],
                timeout=1500,
            )
            if search_box is None:
                wa_page.keyboard.press("Control+Alt+/")
                self._safe_wait(wa_page, 500)
            else:
                search_box.click()
                self._safe_wait(wa_page, 250)

            wa_page.keyboard.press("Control+A")
            wa_page.keyboard.press("Backspace")
            self._type_unicode(wa_page, group_name)
            self._safe_wait(wa_page, 1400)

            opened_chat = False
            for candidate in (
                wa_page.locator("#pane-side").get_by_title(group_name, exact=True).first,
                wa_page.locator("#pane-side").get_by_title(group_name, exact=False).first,
                wa_page.locator("#side").get_by_title(group_name, exact=False).first,
                wa_page.locator("#pane-side").get_by_text(group_name, exact=False).first,
            ):
                try:
                    if candidate.is_visible(timeout=1800):
                        candidate.click(timeout=4000)
                        opened_chat = True
                        break
                except Exception:
                    continue

            if not opened_chat:
                wa_page.keyboard.press("Enter")

            self._safe_wait(wa_page, 900)

            msg_box = self._first_visible(
                wa_page,
                [
                    "footer div[contenteditable='true'][role='textbox']",
                    "footer div[contenteditable='true'][data-tab='10']",
                    "footer div[contenteditable='true']",
                    "div[aria-placeholder*='mesaj'][contenteditable='true']",
                    "div[aria-placeholder*='message'][contenteditable='true']",
                ],
                timeout=2500,
            )
            if msg_box is None:
                self._log(f"WhatsApp mesaj kutusu bulunamadı (grup eşleşmemiş olabilir: '{group_name}').")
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
                "() => Array.from(document.querySelectorAll('span.selectable-text')).slice(-12).map(e => e.innerText || '')"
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
    ) -> Tuple[str, str]:
        webrtc = WebRTCMonitor()
        seen_webrtc_pc = False
        webrtc_hook_warned = False
        cloud_rec_started = False
        cloud_rec_attempts = 0
        layout_attempted = False
        meeting_had_guests = False
        empty_since_ts: Optional[float] = None
        ended_confirm_hits = 0
        seen_chat_count = 0

        keyword = (cfg.get("shutdown_keyword") or "!kapat").strip().lower()
        sent_link = self._get_live_url(meet_page).split("?")[0]
        ended_texts = self._merge_selectors(provider, "ended_verification_texts", _FALLBACK_ENDED_TEXTS)
        time_limit_texts = self._selectors(provider, "time_limit_warning_texts")
        admit_selectors = self._merge_selectors(provider, "admit_single_button", _FALLBACK_ADMIT_SELECTORS)
        deny_selectors = self._merge_selectors(provider, "deny_single_button", _FALLBACK_DENY_SELECTORS)
        waiting_row_selectors = self._merge_selectors(provider, "waiting_entry_row", _FALLBACK_WAITING_ROW_SELECTORS)
        is_google_meet = provider.get("id") == "google_meet"

        if (
            cfg.get("cloud_recording_enabled")
            and provider.get("supports_cloud_recording")
            and cfg.get("cloud_recording_trigger") == "immediate"
        ):
            cloud_rec_attempts += 1
            cloud_rec_started = self._start_cloud_recording(meet_page, provider, tg)
            self._cloud_recording_active = cloud_rec_started

        self._update_recording_badge(cloud_rec_started, bool(recorder_bot and recorder_bot.is_recording))

        while not self._stop_event.is_set():
            if meet_page.is_closed():
                reason = "Toplantı tarayıcı penceresi kapatıldı."
                self._log(reason)
                return "manual_stop", reason

            now = time.monotonic()

            if recorder_bot:
                recorder_bot.check_health()

            # 0) Maksimum oturum süresi emniyet sigortası
            max_hours = float(cfg.get("max_session_hours") or 0)
            if max_hours > 0 and (now - session_start_ts) >= max_hours * 3600:
                reason = f"Emniyet sigortası: Maksimum oturum süresi ({max_hours:g} saat) doldu."
                self._log(reason)
                return "end_with_shutdown", reason

            # 1) Süre limiti yenileme kontrolü (40 / 60 dk)
            if cfg.get("auto_renew_enabled"):
                limit_sec = max(5, int(cfg.get("auto_renew_limit_min", 60))) * 60
                lead_sec = max(1, int(cfg.get("auto_renew_lead_min", 2))) * 60
                matched_warn = self._find_matching_text(meet_page, time_limit_texts)
                if (now - room_start_ts) >= max(60, limit_sec - lead_sec) or matched_warn:
                    self._send_meet_chat(
                        meet_page,
                        provider,
                        "Süre limiti yaklaşıyor. Birazdan yeni toplantı bağlantısı paylaşılacak...",
                    )
                    detail = f"uyarı metni: '{matched_warn}'" if matched_warn else f"süre limiti ({limit_sec // 60} dk)"
                    return "renew", f"Süre limiti yenilemesi tetiklendi ({detail})."

            # 2) Bekleyen katılımcıları onayla / whitelist uygula
            self._handle_waiting_participants(
                meet_page, provider, cfg, whitelist, tg, admit_selectors, deny_selectors, waiting_row_selectors
            )

            # 3) Katılımcı sayısı okuma (rozet + karo çapraz doğrulama)
            count, badge_cnt, tile_cnt = self._read_participant_info(meet_page, provider)
            if count is not None:
                self._emit_state(participants=count)
                if count > baseline_count:
                    if not meeting_had_guests:
                        meeting_had_guests = True
                        webrtc.reset_activity()
                        self._log(f"İlk katılımcı algılandı (toplam: {count}, rozet: {badge_cnt}, karo: {tile_cnt}).")
                    if empty_since_ts is not None:
                        self._log(f"Katılımcı geri geldi ({count} kişi), boş oda sayacı iptal edildi.")
                        empty_since_ts = None

                    if not layout_attempted:
                        layout_attempted = True
                        self._apply_tiled_layout(meet_page, provider, cfg)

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
                    # Google Meet'te 'videosu olmayan karoları gizle' açıkken rozet okunamadıysa
                    # yalnızca karo sayısına bakarak odayı boş sanma.
                    reliable_empty = (
                        not is_google_meet
                        or (badge_cnt is not None and badge_cnt <= baseline_count and tile_cnt <= baseline_count)
                        or (not cfg.get("hide_tiles_without_video") and tile_cnt <= baseline_count)
                    )
                    if reliable_empty:
                        grace_sec = int(cfg.get("empty_room_grace_sec", 120))
                        if empty_since_ts is None:
                            empty_since_ts = now
                            self._log(
                                f"Odada katılımcı kalmadı (okunan: {count}, rozet: {badge_cnt}, "
                                f"karo: {tile_cnt}, taban: {baseline_count}); {grace_sec} sn tolerans başlatıldı..."
                            )
                        elif (now - empty_since_ts) >= grace_sec:
                            reason = (
                                f"Boş oda tolerans süresi ({grace_sec} sn) doldu "
                                f"(okunan: {count}, rozet: {badge_cnt}, karo: {tile_cnt}, taban: {baseline_count})."
                            )
                            self._log(reason)
                            return "end_with_shutdown", reason

            # 4) Kesin komut kontrolü: Telegram + WhatsApp + Meet Sohbeti
            if cfg.get("telegram_enabled") and tg.is_configured():
                for msg in tg.poll_new_messages():
                    low = msg.lower()
                    if (keyword and keyword in low) or "/kapat" in low:
                        reason = f"Telegram üzerinden kapatma komutu alındı: {msg[:60]}"
                        self._log(reason)
                        return "end_with_shutdown", reason
                    if _CONTINUE_REPLY_RE.search(low):
                        webrtc.reset_activity()
                        self._log("Telegram üzerinden 'devam' onayı alındı; WebRTC sayacı sıfırlandı.")

            if self._check_whatsapp_command(wa_page, keyword, sent_link):
                reason = f"WhatsApp grubundan kapatma komutu alındı ({keyword})."
                self._log(reason)
                return "end_with_shutdown", reason

            chat_cmd, seen_chat_count = self._check_meet_chat(meet_page, provider, keyword, seen_chat_count)
            if chat_cmd == "shutdown":
                reason = f"Toplantı sohbetinden kapatma komutu alındı ({keyword})."
                self._log(reason)
                return "end_with_shutdown", reason
            if chat_cmd == "continue":
                if webrtc.prompt_sent_ts > 0.0:
                    self._close_people_panel(meet_page, provider)
                webrtc.reset_activity()
                self._log("Toplantı sohbetinden 'devam' yanıtı alındı; WebRTC sayacı sıfırlandı.")

            # 5) WebRTC Medya/Ses akışı takibi (hem gelen hem giden akış)
            if cfg.get("monitor_webrtc") and meeting_had_guests:
                stats = webrtc.sample(meet_page)
                open_conns = int(stats.get("openConnections", 0))
                if open_conns > 0:
                    seen_webrtc_pc = True
                self._emit_state(
                    webrtc="status_webrtc_active" if stats.get("active") else "status_webrtc_idle"
                )

                if not seen_webrtc_pc:
                    if not webrtc_hook_warned and (now - room_start_ts) > 30:
                        self._log(
                            "WebRTC bağlantısı algılanamadı (openConnections=0); "
                            "yanlış kapatmayı önlemek için WebRTC sonlandırması bekletiliyor."
                        )
                        webrtc_hook_warned = True
                else:
                    idle_limit = int(cfg.get("webrtc_idle_sec", 600))
                    prompt_grace = int(cfg.get("webrtc_prompt_grace_sec", 120))

                    if webrtc.seconds_idle() >= idle_limit:
                        if webrtc.prompt_sent_ts == 0.0:
                            webrtc.prompt_sent_ts = now
                            self._log(
                                f"WebRTC akışı {idle_limit} sn boyunca boşta "
                                f"(delta={stats.get('bytesDelta', 0)} B, ses={stats.get('maxAudioLevel', 0.0):.3f}); "
                                "sohbete aktif yoklama gönderiliyor."
                            )
                            # Katılımcıların 'devam' yanıtını okuyabilmek için sohbet panelini açık tut
                            self._send_meet_chat(
                                meet_page,
                                provider,
                                f"QuorumDesk: Aktivite algılanmadı. {prompt_grace} sn içinde kapatılacak; devam etmek için 'devam' yazın.",
                                keep_panel_open=True,
                            )
                        elif (now - webrtc.prompt_sent_ts) >= prompt_grace:
                            reason = (
                                f"WebRTC medya/ses akışı {idle_limit} sn boyunca boşta kaldı ve "
                                f"{prompt_grace} sn içinde sohbet yoklamasına yanıt gelmedi "
                                f"(son delta: {stats.get('bytesDelta', 0)} B, ses: {stats.get('maxAudioLevel', 0.0):.3f})."
                            )
                            self._log(reason)
                            return "end_with_shutdown", reason

            # 6) Toplantı kendiliğinden kapandıysa (aktif çağrı düğmesi yok + 2 ardışık doğrulama)
            ended_match = None
            if not self._has_active_call_controls(meet_page, provider):
                ended_match = self._find_matching_text(meet_page, ended_texts)

            if ended_match:
                ended_confirm_hits += 1
                if ended_confirm_hits >= 2:
                    reason = f"Toplantı ekranının kapandığı algılandı (eşleşen metin: '{ended_match}')."
                    self._log(reason)
                    return "end_with_shutdown", reason
            else:
                ended_confirm_hits = 0

            for _ in range(3):
                if self._stop_event.is_set():
                    return "manual_stop", "Uygulama üzerinden kullanıcı tarafından durduruldu."
                if meet_page.is_closed():
                    return "manual_stop", "Toplantı tarayıcı penceresi kapatıldı."
                self._safe_wait(meet_page, 1000)

        return "manual_stop", "Uygulama üzerinden kullanıcı tarafından durduruldu."

    # ------------------------------------------------------------------
    # Katılımcı Kabulü + Yan Panel Kapatma + Whitelist
    # ------------------------------------------------------------------
    def _has_visible_waiting_rows(self, page, row_selectors: List[str]) -> bool:
        return self._first_visible(page, row_selectors, timeout=150) is not None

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
            return bool(
                page.evaluate(
                    """() => {
                        for (const panel of document.querySelectorAll("aside, [role='complementary']")) {
                            const rect = panel.getBoundingClientRect();
                            if (rect.width < 120 || rect.height < 120) continue;
                            for (const b of panel.querySelectorAll("button")) {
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
            )
        except Exception:
            return False

    def _click_visible_waiting_pill_dom(self, page) -> Optional[str]:
        """Ekranda görünür bekleme bildirimini / 'Görüntüle' butonunu tıklar."""
        try:
            clicked_label = page.evaluate(
                """() => {
                    const patterns = [
                        'davetli bekliyor', 'kişi bekliyor', 'katılmak istiyor',
                        'bekleyen davetli', 'bekleyenler', 'katılma isteği',
                        'waiting to join', 'wants to join', 'waiting in lobby'
                    ];
                    const viewPatterns = ['görüntüle', 'view'];

                    const isVisible = (el) => {
                        if (!el) return false;
                        const st = window.getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') === 0) return false;
                        const r = el.getBoundingClientRect();
                        return r.width > 12 && r.height > 12 && r.bottom > 0 && r.right > 0;
                    };
                    const isDonePill = (txt) => (txt.includes('check') || txt.includes('done')) && !txt.includes('person_add');

                    for (const el of document.querySelectorAll("button, [role='button']")) {
                        if (!isVisible(el) || el.disabled) continue;
                        const text = (el.innerText || '').trim().toLowerCase();
                        const combined = text + ' ' + (el.getAttribute('aria-label') || '').trim().toLowerCase();
                        if (isDonePill(text)) continue;
                        if (patterns.some((p) => combined.includes(p))) {
                            el.click();
                            return (el.innerText || el.getAttribute('aria-label') || 'Bekleme butonu').trim().slice(0, 60);
                        }
                    }

                    for (const node of document.querySelectorAll('div, span')) {
                        if (!isVisible(node) || node.childElementCount > 4) continue;
                        const txt = (node.innerText || '').trim().toLowerCase();
                        if (!txt || txt.length > 90 || isDonePill(txt)) continue;
                        if (!patterns.some((p) => txt.includes(p))) continue;

                        const container = node.closest("button, [role='button'], [role='alert'], [role='status'], [role='dialog']") || node.parentElement;
                        if (!container) continue;
                        const cTxt = (container.innerText || '').trim().toLowerCase();
                        if (isDonePill(cTxt)) continue;

                        for (const b of container.querySelectorAll("button, [role='button']")) {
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
                    return null;
                }"""
            )
            return str(clicked_label) if clicked_label else None
        except Exception:
            return None

    def _open_waiting_panel_if_needed(self, page, row_selectors: List[str]) -> bool:
        if self._has_visible_waiting_rows(page, row_selectors):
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

    def _try_admit_visible(
        self, page, provider: Dict[str, Any], admit_selectors: List[str], timeout: int, allow_regex: bool = False
    ) -> bool:
        if self._try_click(page, provider, "admit_all_button", timeout=timeout):
            self._log("Bekleyen tüm katılımcılar kabul edildi.")
            return True
        if self._try_click_list(page, admit_selectors, timeout=timeout):
            self._log("Bekleyen katılımcı kabul edildi.")
            return True
        if allow_regex and self._click_by_text_regex(
            page, r"^Tümünü kabul et$|^Kabul et$|^İzin ver$|^Admit all$|^Admit$", timeout=timeout
        ):
            self._log("Bekleyen katılımcı kabul edildi.")
            return True
        return False

    def _handle_waiting_participants(
        self,
        page,
        provider: Dict[str, Any],
        cfg: Dict[str, Any],
        whitelist: WhitelistManager,
        tg: TelegramBotClient,
        admit_selectors: List[str],
        deny_selectors: List[str],
        row_selectors: List[str],
    ) -> None:
        if page is None or page.is_closed():
            return

        use_wl = cfg.get("whitelist_enabled") and provider.get("supports_whitelist")
        acted_any = False

        if not use_wl:
            acted_any = self._try_admit_visible(page, provider, admit_selectors, timeout=300)
            if not acted_any and self._open_waiting_panel_if_needed(page, row_selectors):
                acted_any = self._try_admit_visible(page, provider, admit_selectors, timeout=650, allow_regex=True)
        else:
            self._open_waiting_panel_if_needed(page, row_selectors)
            unknown_action = cfg.get("whitelist_unknown_action", "wait")
            processed_names = set()

            for row_sel in row_selectors:
                try:
                    rows = page.locator(row_sel)
                    for i in range(rows.count()):
                        row = rows.nth(i)
                        if not row.is_visible(timeout=200):
                            continue
                        raw_text = (row.inner_text(timeout=600) or "").strip()
                        lines = [
                            ln.strip()
                            for ln in raw_text.splitlines()
                            if ln.strip() and ln.strip().lower() not in _IGNORED_WAITING_LINES
                        ]
                        name_guess = lines[0] if lines else ""
                        if not name_guess or name_guess.lower() in processed_names:
                            continue
                        processed_names.add(name_guess.lower())

                        if whitelist.is_allowed(name_guess):
                            btn = self._first_visible(row, admit_selectors, timeout=350)
                            if btn:
                                btn.click()
                                self._log(f"[Whitelist] Kabul edildi: {name_guess}")
                                acted_any = True
                        elif unknown_action == "deny":
                            btn = self._first_visible(row, deny_selectors, timeout=350)
                            if btn:
                                btn.click()
                                self._log(f"[Whitelist] Reddedildi: {name_guess}")
                                acted_any = True
                        elif unknown_action == "notify_telegram" and whitelist.should_notify_unknown(name_guess):
                            self._log(f"[Whitelist] Bekletiliyor (listede yok): {name_guess}")
                            tg.send_message(
                                f"⏳ <b>İzinli listede olmayan katılımcı bekliyor:</b> {html.escape(name_guess)}"
                            )
                except Exception:
                    continue

        if acted_any or self._waiting_panel_opened_by_bot:
            self._safe_wait(page, 400)
            if not self._has_visible_waiting_rows(page, row_selectors):
                self._close_people_panel(page, provider)
                self._waiting_panel_opened_by_bot = False

    def _read_participant_info(
        self, page, provider: Dict[str, Any]
    ) -> Tuple[Optional[int], Optional[int], int]:
        """
        Katılımcı sayısını iki bağımsız kaynaktan okur:
        1) Kişiler/Kullanıcılar butonundaki rozet (alt çubuk tam ekranda soluklaşsa bile okunur)
        2) Toplantı sahnesindeki gerçek katılımcı karoları ([data-participant-id])
        Dönüş: (en_yüksek_sayı, rozet_sayısı, karo_sayısı)
        """
        if page is None or page.is_closed():
            return None, None, 0

        badge_count: Optional[int] = None
        tile_count = 0

        try:
            res = page.evaluate(
                r"""() => {
                    const includeWords = ['kişiler', 'kullanıcılar', 'herkesi göster', 'katılımcılar', 'people', 'show everyone', 'participants'];
                    const excludeWords = ['bekliyor', 'waiting', 'sohbet', 'chat', 'kayıt', 'record', 'etkinlik', 'activit', 'araç', 'tool', 'el ', 'hand', 'kabul', 'admit'];

                    let badge = null;
                    for (const el of document.querySelectorAll("button[aria-label], [role='button'][aria-label]")) {
                        const st = window.getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden') continue;
                        const lbl = (el.getAttribute('aria-label') || '').toLowerCase();
                        if (!includeWords.some((w) => lbl.includes(w))) continue;
                        if (excludeWords.some((w) => lbl.includes(w))) continue;

                        const ownText = ((el.innerText || '') + ' ' + lbl).trim();
                        let m = ownText.match(/\b(\d{1,3})\b/);
                        if (!m && el.parentElement) {
                            const badgeEl = el.parentElement.querySelector(".uGOf1d, [class*='badge'], div, span");
                            const siblingText = el.parentElement.innerText || (badgeEl ? badgeEl.innerText : '') || '';
                            m = siblingText.match(/\b(\d{1,3})\b/);
                        }
                        if (m) {
                            const n = parseInt(m[1], 10);
                            if (n >= 1 && (badge === null || n > badge)) badge = n;
                        }
                    }

                    const ids = new Set();
                    for (const el of document.querySelectorAll("[data-participant-id], [data-requested-participant-id]")) {
                        const st = window.getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden') continue;
                        const pid = el.getAttribute('data-participant-id') || el.getAttribute('data-requested-participant-id');
                        if (pid) ids.add(pid);
                    }

                    return { badge, tiles: ids.size };
                }"""
            )
            if isinstance(res, dict):
                if isinstance(res.get("badge"), int) and res["badge"] >= 1:
                    badge_count = res["badge"]
                if isinstance(res.get("tiles"), int) and res["tiles"] >= 0:
                    tile_count = res["tiles"]
        except Exception:
            pass

        if badge_count is None:
            for sel in self._selectors(provider, "participant_count"):
                try:
                    loc = page.locator(sel).first
                    if loc.is_visible(timeout=200):
                        txt = (loc.inner_text(timeout=200) or "").strip()
                        digits = re.findall(r"\b\d{1,3}\b", txt)
                        if digits:
                            val = int(digits[0])
                            if val >= 1:
                                badge_count = val
                                break
                except Exception:
                    continue

        candidates = [v for v in (badge_count, tile_count if tile_count >= 1 else None) if v is not None]
        best = max(candidates) if candidates else None
        return best, badge_count, tile_count

    def _apply_tiled_layout(self, page, provider: Dict[str, Any], cfg: Dict[str, Any]) -> None:
        try:
            mode = str(cfg.get("meeting_layout_mode") or "").strip().lower()
            if not mode:
                mode = "tiled" if cfg.get("auto_tiled_layout") else "auto"
            hide_no_video = bool(cfg.get("hide_tiles_without_video", False))

            if mode == "auto" and not hide_no_video:
                return

            if not self._selectors(provider, "more_options_button"):
                if self._try_click(page, provider, "tiled_layout_option", timeout=1200):
                    self._log("Döşemeli görünüm etkinleştirildi.")
                return

            self._wake_bottom_toolbar(page, press_escape=False)
            if not self._try_click(page, provider, "more_options_button", timeout=1500):
                return

            self._safe_wait(page, 600)
            opened_view = (
                self._try_click(page, provider, "change_layout_item", timeout=1500)
                or self._click_by_text_regex(
                    page, r"Görünümü ayarla|Adjust view|Düzeni değiştir|Change layout", timeout=1000
                )
            )
            if not opened_view:
                page.keyboard.press("Escape")
                return

            self._safe_wait(page, 700)

            layout_map = {
                "tiled": ("tiled_layout_option", r"Karo \(eski\)|Tiled \(legacy\)|Döşemeli|Tiled", "Karo (eski)"),
                "spotlight": ("spotlight_layout_option", r"^Odak$|^Spotlight$", "Odak"),
                "sidebar": ("sidebar_layout_option", r"Kenar çubuğu|Sidebar", "Kenar çubuğu"),
                "auto": ("auto_layout_option", r"Otomatik \(dinamik\)|Auto \(dynamic\)", "Otomatik (dinamik)"),
            }
            sel_key, rx_pat, label_tr = layout_map.get(mode, layout_map["tiled"])

            if self._try_click(page, provider, sel_key, timeout=1200) or self._click_by_text_regex(
                page, rx_pat, timeout=1000
            ):
                self._log(f"Görünüm düzeni ayarlandı: {label_tr}")
                self._safe_wait(page, 400)

            if hide_no_video and self._enable_hide_non_video_tiles(page, provider):
                self._log("'Videosu olmayan karoları gizle' etkinleştirildi.")
                self._safe_wait(page, 300)

            self._try_click_list(
                page,
                ["div[role='dialog'] button[aria-label*='Kapat' i]", "div[role='dialog'] button[aria-label*='Close' i]"],
                timeout=600,
            )
            page.keyboard.press("Escape")
        except Exception as exc:
            logger.debug("Görünüm düzeni hatası: %s", exc)
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass

    def _enable_hide_non_video_tiles(self, page, provider: Dict[str, Any]) -> bool:
        try:
            res = page.evaluate(
                """() => {
                    const dialog = document.querySelector("div[role='dialog']");
                    if (!dialog) return false;
                    const switches = Array.from(dialog.querySelectorAll("button[role='switch'], input[type='checkbox']"));
                    const target = switches.find((sw) => {
                        const lbl = (sw.getAttribute('aria-label') || '').toLowerCase();
                        const rowTxt = (sw.parentElement ? sw.parentElement.innerText : '').toLowerCase();
                        return lbl.includes('video') || lbl.includes('karo') || rowTxt.includes('video') || rowTxt.includes('karo');
                    });
                    if (!target) return false;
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

    def _send_meet_chat(
        self, page, provider: Dict[str, Any], text: str, keep_panel_open: bool = False
    ) -> None:
        try:
            chat_input = self._first_visible(page, self._selectors(provider, "chat_input"), timeout=350)
            if chat_input is None:
                if not self._try_click(page, provider, "chat_panel_button", timeout=1500):
                    return
                self._safe_wait(page, 600)
                chat_input = self._first_visible(page, self._selectors(provider, "chat_input"), timeout=1200)

            if chat_input is not None:
                chat_input.fill(text)
                chat_input.press("Enter")
                self._safe_wait(page, 300)

            if not keep_panel_open:
                self._close_people_panel(page, provider)
        except Exception:
            pass

    def _check_meet_chat(
        self, page, provider: Dict[str, Any], keyword: str, seen_count: int
    ) -> Tuple[Optional[str], int]:
        if page is None or page.is_closed():
            return None, seen_count

        for sel in self._selectors(provider, "chat_messages"):
            try:
                nodes = page.locator(sel)
                count = nodes.count()
                if count == 0:
                    continue
                if count < seen_count:
                    seen_count = 0
                if count == seen_count:
                    return None, seen_count

                start_idx = max(seen_count, count - 6)
                cmd: Optional[str] = None
                for idx in range(start_idx, count):
                    raw = (nodes.nth(idx).inner_text(timeout=300) or "").lower().strip()
                    if not raw or raw.startswith("quorumdesk:"):
                        continue
                    if keyword and keyword in raw:
                        return "shutdown", count
                    if _CONTINUE_REPLY_RE.search(raw):
                        cmd = "continue"
                return cmd, count
            except Exception:
                continue
        return None, seen_count

    # ------------------------------------------------------------------
    # Bulut Kaydı Başlatma / Durdurma ve Kesin Sonlandırma Doğrulaması
    # ------------------------------------------------------------------
    def _find_top_right_recording_badge(self, page) -> Optional[Dict[str, float]]:
        if page is None or page.is_closed():
            return None
        try:
            res = page.evaluate(
                r"""() => {
                    for (const el of document.querySelectorAll("button, [role='button']")) {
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
            return res if isinstance(res, dict) and "x" in res and "y" in res else None
        except Exception:
            return None

    def _is_cloud_recording_badge_visible(self, page, provider: Dict[str, Any]) -> bool:
        if self._first_visible(page, self._selectors(provider, "active_recording_badge"), timeout=250):
            return True
        return self._find_top_right_recording_badge(page) is not None

    def _start_cloud_recording(
        self, page, provider: Dict[str, Any], tg: TelegramBotClient
    ) -> bool:
        if page is None or page.is_closed():
            return False

        try:
            self._log("Bulut kaydı başlatılıyor (1/4: Üç nokta menüsü açılıyor)...")
            self._wake_bottom_toolbar(page, press_escape=True)

            opened_menu = (
                self._try_click(page, provider, "more_options_button", timeout=1500)
                or self._click_by_text_regex(page, r"Diğer seçenekler|Daha fazla seçenek|More options", timeout=900)
                or self._try_click(page, provider, "meeting_tools_button", timeout=1200)
            )
            if not opened_menu:
                self._capture_error_to_telegram(page, tg, "Üç nokta / toplantı menüsü bulunamadı.")
                return False

            self._safe_wait(page, 800)
            self._log("Bulut kaydı başlatılıyor (2/4: 'Kayıt' seçiliyor)...")

            clicked_rec_item = False
            try:
                rec_target = page.evaluate(
                    r"""() => {
                        let best = null;
                        for (const el of document.querySelectorAll("[role='menuitem'], [role='option'], li, button, [role='button'], div")) {
                            const st = window.getComputedStyle(el);
                            if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') === 0) continue;
                            if (el.getAttribute('aria-disabled') === 'true' || el.disabled || el.childElementCount > 6) continue;
                            const r = el.getBoundingClientRect();
                            if (r.width <= 20 || r.height <= 16 || r.bottom <= 0 || r.right <= 0) continue;

                            const raw = (el.innerText || el.textContent || '').trim();
                            if (!raw || raw.length > 60) continue;
                            const low = raw.toLowerCase();
                            if (/kullanılamıyor|izniniz yok|unavailable|durdur|stop/.test(low)) continue;

                            const lines = raw.split(/\r?\n/).map((s) => s.trim().toLowerCase()).filter(Boolean);
                            if (!lines.some((ln) => ln === 'kayıt' || ln === 'recording' || ln === 'record')) continue;

                            const area = r.width * r.height;
                            if (!best || area < best.area) {
                                best = { x: r.left + r.width / 2, y: r.top + r.height / 2, area };
                            }
                        }
                        return best;
                    }"""
                )
                if isinstance(rec_target, dict) and "x" in rec_target:
                    page.mouse.click(float(rec_target["x"]), float(rec_target["y"]))
                    clicked_rec_item = True
            except Exception:
                pass

            if not clicked_rec_item:
                rec_sels = self._merge_selectors(
                    provider,
                    "record_menu_item",
                    ["[role='menuitem']:has-text('Kayıt')", "[role='menuitem']:has-text('Recording')"],
                )
                for sel in rec_sels:
                    try:
                        loc = page.locator(sel)
                        for idx in range(min(loc.count(), 5)):
                            item = loc.nth(idx)
                            if item.is_visible(timeout=450):
                                txt = (item.inner_text(timeout=350) or "").lower()
                                if any(w in txt for w in ("kullanılamıyor", "durdur", "stop")):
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

            clicked_start = self._try_click(
                page, provider, "start_recording_button", timeout=1500
            ) or self._click_by_text_regex(page, r"^\s*Kaydı başlat\s*$|^\s*Start recording\s*$", timeout=1200)
            if not clicked_start:
                self._close_people_panel(page, provider)
                self._log("'Kaydı başlat' düğmesi bulunamadı veya pasif.")
                return False

            self._safe_wait(page, 900)
            self._log("Bulut kaydı başlatılıyor (4/4: 'Başlat' onaylanıyor)...")

            confirmed = self._click_dialog_button(page, ("Başlat", "Start"), timeout=1500) or self._click_by_text_regex(
                page, r"^\s*Başlat\s*$|^\s*Start\s*$", timeout=1000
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
        if page is None or page.is_closed():
            return
        if not self._cloud_recording_active and not self._is_cloud_recording_badge_visible(page, provider):
            return

        try:
            self._log("Bulut kaydı durduruluyor (1/4: Sağ üst Kayıt düğmesi)...")
            opened_top = self._try_click(page, provider, "active_recording_badge", timeout=1500)
            if not opened_top:
                pos = self._find_top_right_recording_badge(page)
                if pos:
                    page.mouse.click(float(pos["x"]), float(pos["y"]))
                    opened_top = True
            if not opened_top and self._cloud_recording_active:
                if self._try_click(page, provider, "meeting_tools_button", timeout=1200):
                    self._safe_wait(page, 600)
                    opened_top = self._try_click(page, provider, "record_menu_item", timeout=1200)

            if not opened_top:
                self._log("Aktif bulut kaydı düğmesi bulunamadı, durdurma adımı atlandı.")
                self._cloud_recording_active = False
                return

            self._safe_wait(page, 700)

            stop_rx = r"^\s*Kaydı durdur\s*$|^\s*Stop recording\s*$"
            panel_stop_clicked = self._try_click(
                page, provider, "stop_recording_button", timeout=400
            ) or self._click_by_text_regex(page, stop_rx, timeout=400)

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
                        for idx in range(min(loc.count(), 6)):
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
                    self._click_by_text_regex(page, r"^\s*Kayıt\s*$|^\s*Recording\s*$", timeout=700)

                self._safe_wait(page, 800)

                if not self._first_visible(
                    page,
                    [
                        "div[role='dialog'] button:has-text('Kaydı durdur')",
                        "div[role='alertdialog'] button:has-text('Kaydı durdur')",
                        "div[role='dialog'] button:has-text('Stop recording')",
                        "div[role='alertdialog'] button:has-text('Stop recording')",
                    ],
                    timeout=250,
                ):
                    self._log("Bulut kaydı durduruluyor (3/4: Paneldeki 'Kaydı durdur' tıklanıyor)...")
                    if not self._try_click(page, provider, "stop_recording_button", timeout=1500):
                        self._click_by_text_regex(page, stop_rx, timeout=1000)

            self._safe_wait(page, 800)
            self._log("Bulut kaydı durduruluyor (4/4: Onay penceresinde 'Kaydı durdur' onaylanıyor)...")

            confirmed = self._click_dialog_button(
                page, ("Kaydı durdur", "Stop recording"), timeout=1500
            ) or self._click_by_text_regex(page, stop_rx, timeout=1000)

            self._cloud_recording_active = False
            if confirmed:
                self._log("Bulut kaydı durduruldu ve onaylandı.")
                self._safe_wait(page, 1800)
            else:
                self._log("Bulut kaydı durdurma onayı doğrulanamadı.")
        except Exception as exc:
            self._log(f"Bulut kaydı durdurma hatası: {exc}")

    def _click_leave_call_button(self, page, provider: Dict[str, Any]) -> bool:
        if (
            self._try_click(page, provider, "leave_call_button", timeout=1500)
            or self._try_click_list(page, _FALLBACK_LEAVE_SELECTORS, timeout=800)
            or self._click_by_text_regex(
                page,
                r"Çağrıdan ayrıl|Görüşmeden ayrıl|Aramadan ayrıl|Toplantıdan ayrıl|Leave call|End call",
                timeout=800,
            )
        ):
            return True

        try:
            return bool(
                page.evaluate(
                    """() => {
                        for (const btn of document.querySelectorAll('button')) {
                            const r = btn.getBoundingClientRect();
                            if (r.width === 0 || r.height === 0) continue;
                            const lbl = (btn.getAttribute('aria-label') || '').toLowerCase();
                            const txt = (btn.innerText || '').toLowerCase();
                            const bg = window.getComputedStyle(btn).backgroundColor || '';
                            const isRed = bg.includes('234, 67, 53') || bg.includes('220, 54, 46') || bg.includes('217, 48, 37');
                            if (
                                txt.includes('call_end') ||
                                lbl.includes('ayrıl') ||
                                lbl.includes('sonlandır') ||
                                lbl.includes('leave') ||
                                (isRed && r.top > window.innerHeight * 0.65)
                            ) {
                                btn.click();
                                return true;
                            }
                        }
                        return false;
                    }"""
                )
            )
        except Exception:
            return False

    def _graceful_end_meeting(
        self, page, provider: Dict[str, Any], cfg: Dict[str, Any], tg: TelegramBotClient
    ) -> bool:
        if page is None or page.is_closed():
            return True

        ended_texts = self._merge_selectors(provider, "ended_verification_texts", _FALLBACK_ENDED_TEXTS)

        if not self._has_active_call_controls(page, provider) and self._find_matching_text(page, ended_texts):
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

            if not self._find_matching_text(page, ended_texts):
                if not self._try_click(page, provider, "end_for_everyone_button", timeout=1500):
                    self._click_by_text_regex(page, r"herkes için sonlandır|for everyone", timeout=1500)

            verify_deadline = time.monotonic() + 7.0
            while time.monotonic() < verify_deadline:
                if page.is_closed():
                    return True
                if self._find_matching_text(page, ended_texts):
                    self._log("Çıkış / yükleme ekranı algılandı, 4 sn bekleniyor...")
                    self._safe_wait(page, 4000)
                    return True
                self._safe_wait(page, 700)

        self._capture_error_to_telegram(page, tg, "Toplantı sonlandırma ekranı doğrulanamadı.")
        return False

    def _update_recording_badge(self, cloud_on: bool, local_on: bool) -> None:
        if cloud_on and local_on:
            status = "status_rec_both"
        elif cloud_on:
            status = "status_rec_cloud"
        elif local_on:
            status = "status_rec_local"
        else:
            status = "status_rec_off"
        self._emit_state(recording=status)


def open_account_setup_browser(
    urls: List[str],
    profile_name: str = "main",
    on_log=None,
    on_finished=None,
) -> None:
    """Google giriş engelini aşmak için sistemdeki gerçek Chrome/Edge'i kalıcı profille açar."""
    profile_dir = str(get_profile_dir(profile_name))
    exe_path = _find_browser_executable()

    try:
        if exe_path:
            if on_log:
                on_log(f"Hesap kurulumu için doğal tarayıcı açılıyor ({profile_name})...")
            subprocess.Popen(
                [
                    exe_path,
                    f"--user-data-dir={profile_dir}",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--new-window",
                    "--start-maximized",
                    *urls,
                ]
            ).wait()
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