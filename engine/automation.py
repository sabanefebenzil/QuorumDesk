import base64
import html
import logging
import os
import queue
import re
import secrets
import subprocess
import sys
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
    get_log_file,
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

_FALLBACK_JOIN_ERROR_TEXTS = [
    "Bu video görüşmesine katılamazsınız",
    "You can't join this video call",
    "You cannot join this video call",
]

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

_FALLBACK_CHAT_BUTTON_SELECTORS = [
    "button[aria-label*='Herkesle sohbet' i]",
    "button[aria-label*='Sohbet' i]",
    "button[aria-label*='Chat with everyone' i]",
    "button[aria-label*='Chat' i]",
    "button[data-tooltip*='sohbet' i]",
    "button[data-tooltip*='chat' i]",
    "button:has(i:text-is('chat'))",
    "button:has(span:text-is('chat'))",
    "button:has(i:text-is('chat_bubble'))",
    "button:has(span:text-is('chat_bubble'))",
]

_FALLBACK_CHAT_INPUT_SELECTORS = [
    "textarea[aria-label*='mesaj' i]",
    "textarea[aria-label*='message' i]",
    "textarea[placeholder*='mesaj' i]",
    "textarea[placeholder*='message' i]",
    "textarea[name='chatTextInput']",
    "aside textarea",
    "div[role='complementary'] textarea",
    "aside div[contenteditable='true']",
    "div[role='complementary'] div[contenteditable='true']",
]

_CONTINUE_REPLY_RE = re.compile(r"\b(devam|continue)\b", re.IGNORECASE)
_TR_I_TABLE = str.maketrans({"İ": "i", "I": "i", "ı": "i"})

_TELEGRAM_HELP_TEXT = (
    "🤖 <b>QuorumDesk Uzaktan Kontrol Komutları</b>\n\n"
    "<b>Oturum Yönetimi:</b>\n"
    "• <code>/baslat</code> — Toplantı otomasyonunu başlatır\n"
    "• <code>/kapat</code> — Kaydı durdurup toplantıyı kapatır\n"
    "• <code>/yenile</code> — Yeni toplantı odasına geçer\n"
    "• <code>/link</code> — Aktif toplantı bağlantısını gönderir\n\n"
    "<b>Durum &amp; Teşhis:</b>\n"
    "• <code>/durum</code> — Canlı durum özeti\n"
    "• <code>/ss</code> — Toplantı ekran görüntüsü alır\n"
    "• <code>/log</code> — Son 20 günlük kaydını gönderir\n\n"
    "<b>Toplantı İçi Kontrol:</b>\n"
    "• <code>/kayit_baslat</code> | <code>/kayit_durdur</code>\n"
    "• <code>/karo</code> — Karo görünümüne geçirir\n"
    "• <code>/ses_ac</code> | <code>/ses_kapat</code>\n"
    "• <code>/kamera_ac</code> | <code>/kamera_kapat</code>\n"
    "• <code>/sohbet mesaj</code> — Toplantı sohbetine yazar\n"
    "• <code>devam</code> — WebRTC boşta sayacını sıfırlar\n\n"
    "<b>İzin Listesi &amp; Bilgisayar:</b>\n"
    "• <code>/izin Ad Soyad</code> | <code>/izin_sil Ad Soyad</code>\n"
    "• <code>/whitelist_ac</code> | <code>/whitelist_kapat</code>\n"
    "• <code>/pc_kapat</code> — Kaydı ve toplantıyı kapatıp PC'yi kapatır\n"
    "• <code>/pc_kapat_iptal</code> — Planlı kapatmayı iptal eder"
)


def _tr_fold(text: str) -> str:
    """Türkçe İ/I/ı büyük-küçük harf farkını güvenli biçimde normalize eder."""
    s = (text or "").translate(_TR_I_TABLE)
    return " ".join(s.lower().replace("\u0307", "").split())


def _cleanup_old_screenshots(max_keep: int = 20) -> None:
    """Biriken err_*.png ve live_*.png ekran görüntülerinin eskilerini temizler."""
    try:
        shots = sorted(
            get_screenshots_dir().glob("*.png"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old_shot in shots[max_keep:]:
            try:
                old_shot.unlink()
            except Exception:
                pass
    except Exception:
        pass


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


class TelegramRemoteController:
    """
    Uygulama açık olduğu sürece arka planda Telegram komutlarını dinler.
    Boştayken otomasyonu başlatabilir; toplantı sırasında ise tarayıcı komutlarını
    güvenli kuyruk üzerinden AutomationEngine'e iletir.
    """

    def __init__(
        self,
        config: ConfigManager,
        engine: "AutomationEngine",
        on_log: Optional[Callable[[str], None]] = None,
        on_config_changed: Optional[Callable[[], None]] = None,
    ) -> None:
        self._cfg = config
        self._engine = engine
        self._on_log = on_log
        self._on_config_changed = on_config_changed
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._client: Optional[TelegramBotClient] = None
        self._client_sig: Tuple[str, str] = ("", "")
        self._last_status_note: str = ""

    def _log(self, msg: str) -> None:
        logger.info(msg)
        if self._on_log:
            try:
                self._on_log(msg)
            except Exception:
                pass

    def _set_status_once(self, note: str) -> None:
        if note != self._last_status_note:
            self._last_status_note = note
            self._log(note)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="TelegramRemoteCtrl", daemon=True)
        self._thread.start()

    def stop(self, wait: bool = False) -> None:
        self._stop_event.set()
        if (
            wait
            and self._thread
            and self._thread.is_alive()
            and threading.current_thread() is not self._thread
        ):
            self._thread.join(timeout=10.0)

    def _get_client(self, cfg: Dict[str, Any]) -> Optional[TelegramBotClient]:
        if not cfg.get("telegram_enabled"):
            self._set_status_once("[Telegram] Uzaktan kontrol pasif (Entegrasyonlar'da Telegram kapalı).")
            return None
        token = str(cfg.get("telegram_bot_token") or "").strip()
        chat_id = str(cfg.get("telegram_chat_id") or "").strip()
        if not token or not chat_id:
            self._set_status_once("[Telegram] Uzaktan kontrol pasif (Bot Token veya Chat ID boş).")
            return None
        if (token, chat_id) != self._client_sig or self._client is None:
            self._client = TelegramBotClient(token, chat_id)
            self._client_sig = (token, chat_id)
            self._client.flush_old_updates()
            self._set_status_once(f"[Telegram] Uzaktan kontrol dinleniyor (Chat ID: {chat_id}).")
        return self._client

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                cfg = self._cfg.all()
                tg = self._get_client(cfg)
                if tg is None:
                    self._stop_event.wait(3.0)
                    continue

                for raw_msg in tg.poll_new_messages():
                    try:
                        self._handle_message(raw_msg.strip(), cfg, tg)
                    except Exception:
                        logger.exception("Telegram komutu işlenemedi: %r", raw_msg)
            except Exception:
                logger.exception("Telegram uzaktan kontrol döngü hatası")

            self._stop_event.wait(2.0)

    def _handle_message(self, raw_msg: str, cfg: Dict[str, Any], tg: TelegramBotClient) -> None:
        if not raw_msg:
            return
        self._log(f"[Telegram] Gelen mesaj: {raw_msg}")
        normalized_raw = re.sub(r"^(/[a-zA-Z0-9_]+)@[a-zA-Z0-9_]+(?=\s|$)", r"\1", raw_msg.strip())
        low = _tr_fold(normalized_raw)
        keyword = _tr_fold(cfg.get("shutdown_keyword") or "!kapat")
        full_ctrl = bool(cfg.get("telegram_full_control", True))

        # Kapatma ve devam komutları her zaman aktiftir.
        # '/' ile başlayan diğer komutlarda (örn. /ses_kapat, /sohbet !kapat)
        # alt-dize eşleşmesinin yanlışlıkla kapatma tetiklemesini önle.
        is_shutdown_cmd = low in ("/kapat", "!kapat", "/stop") or (
            bool(keyword)
            and ((low == keyword) if low.startswith("/") else (keyword in low))
        )
        if is_shutdown_cmd:
            if self._engine.is_running:
                self._log(f"[Telegram] Kapatma komutu alındı: {normalized_raw}")
                tg.send_message("⏳ Kapatma komutu alındı, toplantı sonlandırılıyor...")
                self._engine.request_remote_shutdown(normalized_raw)
            else:
                tg.send_message("ℹ️ Şu anda aktif bir toplantı yok.")
            return

        if _CONTINUE_REPLY_RE.search(low) and low in ("devam", "continue", "/devam"):
            if self._engine.is_running:
                self._engine.enqueue_remote_command("continue", normalized_raw)
                tg.send_message("✅ Aktivite onaylandı, boşta kalma sayacı sıfırlandı.")
            return

        if not full_ctrl:
            return

        if low in ("/yardim", "/help", "/start"):
            tg.send_message(_TELEGRAM_HELP_TEXT)
            return

        if low in ("/durum", "/status"):
            tg.send_message(self._engine.format_status_report())
            return

        if low in ("/log", "/logs"):
            self._send_recent_logs(tg)
            return

        if low in ("/baslat", "!baslat"):
            if self._engine.is_running:
                tg.send_message("⚠️ Toplantı otomasyonu zaten çalışıyor.")
            else:
                started, err = self._engine.start()
                if started:
                    self._log("[Telegram] Toplantı başlatma komutu alındı.")
                    tg.send_message("🚀 <b>QuorumDesk başlatılıyor...</b>")
                else:
                    tg.send_message(
                        f"⚠️ Otomasyon başlatılamadı: {html.escape(err or 'Bilinmeyen durum')}"
                    )
            return

        if low in ("/pc_kapat", "!pc_kapat"):
            self._log("[Telegram] Uzaktan PC kapatma komutu alındı.")
            if self._engine.is_running:
                tg.send_message("💻 Kayıt durdurulup toplantı kapatıldıktan sonra bilgisayar kapatılacak...")
                self._engine.request_force_pc_shutdown(normalized_raw)
            else:
                tg.send_message("💻 Bilgisayar 10 saniye içinde kapatılıyor...")
                shutdown_pc(10)
            return

        if low in ("/pc_kapat_iptal", "!pc_kapat_iptal"):
            self._engine.cancel_force_pc_shutdown()
            if os.name == "nt":
                subprocess.run(
                    ["shutdown", "/a"],
                    capture_output=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            tg.send_message("✅ Bekleyen bilgisayar kapatma komutu iptal edildi.")
            return

        if low.startswith("/izin_sil "):
            name = normalized_raw.split(" ", 1)[1].strip()
            if name:
                target_folded = _tr_fold(name)
                names = [n for n in self._cfg.get("whitelist_names", []) if _tr_fold(n) != target_folded]
                self._cfg.set("whitelist_names", names)
                self._engine.reload_whitelist()
                if self._on_config_changed:
                    try:
                        self._on_config_changed()
                    except Exception:
                        pass
                tg.send_message(f"🗑️ <b>{html.escape(name)}</b> izinli listeden çıkarıldı.")
            return

        if low.startswith("/izin "):
            name = normalized_raw.split(" ", 1)[1].strip()
            if name:
                target_folded = _tr_fold(name)
                names = list(self._cfg.get("whitelist_names", []))
                if not any(_tr_fold(n) == target_folded for n in names):
                    names.append(name)
                    self._cfg.set("whitelist_names", names)
                self._engine.reload_whitelist()
                if self._on_config_changed:
                    try:
                        self._on_config_changed()
                    except Exception:
                        pass
                tg.send_message(f"✅ <b>{html.escape(name)}</b> izinli listeye eklendi.")
            return

        if low == "/whitelist_ac":
            self._cfg.set("whitelist_enabled", True)
            if self._on_config_changed:
                try:
                    self._on_config_changed()
                except Exception:
                    pass
            tg.send_message("🛡️ İzinli katılımcı listesi (Whitelist) <b>etkinleştirildi</b>.")
            return

        if low == "/whitelist_kapat":
            self._cfg.set("whitelist_enabled", False)
            if self._on_config_changed:
                try:
                    self._on_config_changed()
                except Exception:
                    pass
            tg.send_message("🔓 İzinli katılımcı listesi (Whitelist) <b>devre dışı bırakıldı</b>.")
            return

        # Aşağıdaki komutlar aktif toplantı gerektirir
        if not self._engine.is_running:
            if low.startswith("/"):
                tg.send_message("⚠️ Bu komut için aktif bir toplantı olmalı. Başlatmak için: <code>/baslat</code>")
            return

        if low in ("/yenile", "!yenile"):
            self._engine.enqueue_remote_command("renew", normalized_raw)
            tg.send_message("🔄 Mevcut oda kapatılıp yeni toplantı bağlantısı açılıyor...")
        elif low in ("/link", "!link"):
            self._engine.enqueue_remote_command("send_link", normalized_raw)
        elif low in ("/ss", "/ekran", "!ss"):
            self._engine.enqueue_remote_command("screenshot", normalized_raw)
        elif low in ("/kayit_baslat", "!kayit_baslat"):
            self._engine.enqueue_remote_command("rec_start", normalized_raw)
        elif low in ("/kayit_durdur", "!kayit_durdur"):
            self._engine.enqueue_remote_command("rec_stop", normalized_raw)
        elif low in ("/karo", "!karo"):
            self._engine.enqueue_remote_command("layout_tiled", normalized_raw)
        elif low in ("/ses_ac", "/ses_kapat"):
            self._engine.enqueue_remote_command("toggle_mic", low)
        elif low in ("/kamera_ac", "/kamera_kapat"):
            self._engine.enqueue_remote_command("toggle_cam", low)
        elif low.startswith("/sohbet "):
            chat_text = normalized_raw.split(" ", 1)[1].strip()
            if chat_text:
                self._engine.enqueue_remote_command("chat", chat_text)

    def _send_recent_logs(self, tg: TelegramBotClient) -> None:
        log_path = get_log_file()
        if not log_path.exists():
            tg.send_message("ℹ️ Henüz günlük dosyası oluşmamış.")
            return
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-20:]
            snippet = "\n".join(lines)
            if len(snippet) > 3500:
                snippet = snippet[-3500:]
            tg.send_message(f"📋 <b>Son Günlük Kayıtları:</b>\n<pre>{html.escape(snippet)}</pre>")
        except Exception as exc:
            tg.send_message(f"⚠️ Günlük okunamadı: {exc}")


class AutomationEngine:
    def __init__(
        self,
        config: ConfigManager,
        providers: ProviderManager,
        on_log: Callable[[str], None],
        on_state: Callable[[Dict[str, Any]], None],
        can_start_cb: Optional[Callable[[], Tuple[bool, str]]] = None,
    ) -> None:
        self._cfg = config
        self._providers = providers
        self._on_log = on_log
        self._on_state = on_state
        self._can_start_cb = can_start_cb

        self._start_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._os_shutdown_event = threading.Event()
        self._remote_shutdown_event = threading.Event()
        self._force_pc_shutdown_event = threading.Event()
        self._remote_shutdown_reason: str = ""
        self._remote_cmd_queue: "queue.Queue[Tuple[str, str]]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._is_running = False
        self._last_waiting_panel_open_ts: float = 0.0
        self._last_noname_log_ts: float = 0.0
        self._waiting_panel_opened_by_bot: bool = False
        self._cloud_recording_active: bool = False

        # Canlı telemetri ve izin listesi durumu
        self._live_link: str = ""
        self._live_participants: int = 0
        self._live_webrtc: str = "kapalı"
        self._live_session_start_ts: float = 0.0
        self._portal_wl_names: List[str] = []
        self._whitelist_ref: Optional[WhitelistManager] = None
        self._last_chat_tail: Tuple[str, ...] = ()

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
        with self._state_lock:
            if "link" in kwargs:
                self._live_link = str(kwargs["link"] or "")
            if "participants" in kwargs:
                self._live_participants = int(kwargs["participants"] or 0)
            if "webrtc" in kwargs:
                self._live_webrtc = str(kwargs["webrtc"] or "")
        try:
            self._on_state(kwargs)
        except Exception:
            pass

    def enqueue_remote_command(self, action: str, payload: str = "") -> None:
        self._remote_cmd_queue.put((action, payload))

    def request_remote_shutdown(self, payload: str = "") -> None:
        self._remote_shutdown_reason = f"Telegram üzerinden kapatma komutu alındı: {payload[:60]}"
        self._remote_shutdown_event.set()
        self._stop_event.set()
        self._remote_cmd_queue.put(("shutdown", payload))

    def request_force_pc_shutdown(self, payload: str = "") -> None:
        self._force_pc_shutdown_event.set()
        self._stop_event.set()
        self._remote_cmd_queue.put(("pc_shutdown", payload))

    def cancel_force_pc_shutdown(self) -> None:
        self._force_pc_shutdown_event.clear()

    def _drain_remote_queue(self) -> None:
        while not self._remote_cmd_queue.empty():
            try:
                self._remote_cmd_queue.get_nowait()
            except queue.Empty:
                break

    def reload_whitelist(self) -> None:
        wl = self._whitelist_ref
        if wl is None:
            return
        cfg = self._cfg.all()
        extra = [cfg.get("recorder_bot_name", "QuorumDesk Recorder")] if cfg.get("recorder_bot_enabled") else []
        merged = list(dict.fromkeys(list(cfg.get("whitelist_names", [])) + self._portal_wl_names))
        wl.update_names(merged, extra_system_names=extra)

    def format_status_report(self) -> str:
        cfg = self._cfg.all()
        if not self._is_running:
            return (
                "📊 <b>QuorumDesk Durum: Boşta</b>\n"
                f"• <b>Platform:</b> {html.escape(str(cfg.get('provider_id', 'google_meet')))}\n"
                f"• <b>Whitelist:</b> {'Açık' if cfg.get('whitelist_enabled') else 'Kapalı'} "
                f"({len(cfg.get('whitelist_names', []))} kişi)\n"
                f"• <b>Toplantı Sonu PC Kapat:</b> {'Açık' if cfg.get('shutdown_pc_on_end') else 'Kapalı'}\n"
                "Başlatmak için <code>/baslat</code> yazabilirsiniz."
            )

        with self._state_lock:
            start_ts = self._live_session_start_ts
            live_link = self._live_link
            live_participants = self._live_participants
            cloud_active = self._cloud_recording_active
            live_webrtc = self._live_webrtc

        elapsed_min = int((time.monotonic() - start_ts) // 60) if start_ts else 0
        link_txt = html.escape(live_link) if live_link else "Hazırlanıyor..."
        return (
            "📊 <b>QuorumDesk Durum: Aktif</b>\n"
            f"• <b>Bağlantı:</b> {link_txt}\n"
            f"• <b>Katılımcı Sayısı:</b> {live_participants}\n"
            f"• <b>Bulut Kaydı:</b> {'Açık 🔴' if cloud_active else 'Kapalı'}\n"
            f"• <b>WebRTC:</b> {html.escape(live_webrtc)}\n"
            f"• <b>Çalışma Süresi:</b> {elapsed_min} dk"
        )

    def start(self) -> Tuple[bool, str]:
        with self._start_lock:
            if self._is_running:
                return False, "Toplantı otomasyonu zaten çalışıyor."
            if self._can_start_cb:
                try:
                    ok, reason = self._can_start_cb()
                    if not ok:
                        return False, reason
                except Exception as exc:
                    logger.warning("can_start_cb kontrol hatası: %s", exc)
            self._stop_event.clear()
            self._os_shutdown_event.clear()
            self._remote_shutdown_event.clear()
            self._force_pc_shutdown_event.clear()
            self._remote_shutdown_reason = ""
            self._drain_remote_queue()
            self._is_running = True
            self._thread = threading.Thread(target=self._run_safe, daemon=True)
            self._thread.start()
            return True, ""

    def stop(self) -> None:
        self._stop_event.set()
        self._emit_state(status="status_stopping")

    def stop_for_os_shutdown(self) -> None:
        """Windows kapanırken kaydı durdurup toplantıyı kapatır; PC kapatmayı OS'a bırakır."""
        self._os_shutdown_event.set()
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
            _cleanup_old_screenshots(max_keep=20)
            self._live_session_start_ts = 0.0
            self._cloud_recording_active = False
            self._whitelist_ref = None
            self._portal_wl_names = []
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
        """Playwright >= 1.33 ile gerçek görünürlük beklemesi yapar."""
        if page is None or (hasattr(page, "is_closed") and page.is_closed()) or not selectors:
            return None

        def _scan():
            for sel in selectors:
                try:
                    loc = page.locator(sel).first
                    if loc.is_visible():
                        return loc
                except Exception:
                    continue
            return None

        hit = _scan()
        if hit is not None or timeout <= 300:
            return hit

        try:
            combined = page.locator(selectors[0])
            for sel in selectors[1:]:
                combined = combined.or_(page.locator(sel))
            combined.first.wait_for(state="visible", timeout=timeout)
        except Exception:
            return None
        return _scan()

    def _try_click(self, page, provider: Dict[str, Any], key: str, timeout: int = 2000) -> bool:
        return self._try_click_list(page, self._selectors(provider, key), timeout=timeout)

    def _try_click_list(self, page, selectors: List[str], timeout: int = 1200) -> bool:
        if page is None or page.is_closed() or not selectors:
            return False

        target = self._first_visible(page, selectors, timeout=timeout)
        if target is not None:
            try:
                target.click(timeout=max(timeout, 1000))
                return True
            except Exception:
                pass

        for sel in selectors:
            try:
                loc = page.locator(sel)
                for idx in range(min(loc.count(), 5)):
                    item = loc.nth(idx)
                    if item.is_visible():
                        item.click(timeout=max(timeout, 1000))
                        return True
            except Exception:
                continue
        return False

    def _click_dialog_button(self, page, labels: Tuple[str, ...], timeout: int = 1500) -> bool:
        if page is None or page.is_closed():
            return False
        sels = [
            f"div[role='{role}'] button:has-text('{label}')"
            for role in ("dialog", "alertdialog")
            for label in labels
        ]
        target = self._first_visible(page, sels, timeout=timeout)
        if target is None:
            return False
        for role in ("dialog", "alertdialog"):
            for label in labels:
                try:
                    btn = page.locator(f"div[role='{role}'] button:has-text('{label}')").last
                    if btn.is_visible():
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
                if timeout > 300:
                    try:
                        loc.first.wait_for(state="visible", timeout=timeout)
                    except Exception:
                        pass
                for idx in range(min(loc.count(), 8)):
                    item = loc.nth(idx)
                    if item.is_visible() and not item.is_disabled():
                        item.click(timeout=max(timeout, 1000))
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
            body_text = _tr_fold(page.inner_text("body", timeout=2000) or "")
            for t in texts:
                if _tr_fold(t) in body_text:
                    return t
        except Exception:
            pass
        return None

    def _has_active_call_controls(self, page, provider: Dict[str, Any]) -> bool:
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
        except Exception as exc:
            logger.debug("Aktif çağrı kontrolü hatası: %s", exc)
            return False

    # ------------------------------------------------------------------
    # Ekran Görüntüsü (Playwright + CDP Yedekli)
    # ------------------------------------------------------------------
    def _capture_page_png(self, page, shot_path: Path) -> bool:
        """Sayfanın PNG görüntüsünü alır; Playwright screenshot hata verirse CDP'ye düşer."""
        if page is None or page.is_closed():
            return False

        try:
            png_bytes = page.screenshot(type="png", full_page=False)
            shot_path.write_bytes(png_bytes)
            return True
        except Exception:
            logger.exception("page.screenshot başarısız oldu, CDP Page.captureScreenshot deneniyor")

        cdp = None
        try:
            cdp = page.context.new_cdp_session(page)
            result = cdp.send("Page.captureScreenshot", {"format": "png"})
            raw_b64 = result.get("data", "") if isinstance(result, dict) else ""
            if not raw_b64:
                return False
            shot_path.write_bytes(base64.b64decode(raw_b64))
            return True
        except Exception:
            logger.exception("CDP ekran görüntüsü alma hatası")
            return False
        finally:
            if cdp is not None:
                try:
                    cdp.detach()
                except Exception:
                    pass

    def _capture_error_to_telegram(self, page, tg: TelegramBotClient, caption: str) -> None:
        if not (self._cfg.get("telegram_enabled") and self._cfg.get("telegram_send_error_screenshots")):
            return
        if not tg.is_configured() or page is None or page.is_closed():
            return
        try:
            shot = get_screenshots_dir() / f"err_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
            if self._capture_page_png(page, shot):
                tg.send_photo(shot, caption=f"⚠️ QuorumDesk Hata Bildirimi:\n{caption}")
        except Exception as exc:
            logger.debug("Hata ekran görüntüsü alınamadı: %s", exc)

    def _send_live_screenshot_to_telegram(self, page, tg: TelegramBotClient) -> None:
        if not tg.is_configured() or page is None or page.is_closed():
            return
        try:
            shot = get_screenshots_dir() / f"live_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
            if not self._capture_page_png(page, shot):
                tg.send_message("⚠️ Ekran görüntüsü alınamadı (detay için /log yazın).")
                return
            sent = tg.send_photo(
                shot,
                caption=f"📸 Anlık Toplantı Görüntüsü ({datetime.now().strftime('%H:%M:%S')})",
            )
            if not sent:
                tg.send_message("⚠️ Ekran görüntüsü alındı ancak Telegram'a gönderilemedi (detay için /log).")
        except Exception as exc:
            logger.exception("Canlı ekran görüntüsü akış hatası")
            tg.send_message(f"⚠️ Ekran görüntüsü alınamadı: {exc}")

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

        tg = TelegramBotClient(
            cfg.get("telegram_bot_token", ""),
            cfg.get("telegram_chat_id", ""),
        )

        channel = _find_browser_channel()
        if not channel and getattr(sys, "frozen", False):
            err_msg = "Chrome veya Edge bulunamadı; paketli sürümde yerleşik Chromium yoktur. Chrome/Edge kurun."
            self._log(err_msg)
            if cfg.get("telegram_enabled") and tg.is_configured():
                tg.send_message(f"⚠️ <b>{html.escape(err_msg)}</b>")
            return

        self._emit_state(status="status_starting", platform=provider.get("name", provider_id))
        prevent_sleep(True)

        portal = PortalClient(
            cfg.get("portal_api_url", ""),
            cfg.get("portal_api_token", ""),
        )

        self._portal_wl_names = []
        wl_names = list(cfg.get("whitelist_names", []))
        if cfg.get("portal_enabled") and cfg.get("portal_sync_whitelist") and portal.is_configured():
            ok, remote_names = portal.fetch_whitelist()
            if ok:
                self._portal_wl_names = list(remote_names)
                wl_names = list(dict.fromkeys(wl_names + self._portal_wl_names))
                self._log(f"Portaldan {len(remote_names)} izinli katılımcı senkronize edildi.")

        extra_bot_names = (
            [cfg.get("recorder_bot_name", "QuorumDesk Recorder")]
            if cfg.get("recorder_bot_enabled")
            else []
        )
        whitelist = WhitelistManager(wl_names, extra_system_names=extra_bot_names)
        self._whitelist_ref = whitelist

        session_start_ts = time.monotonic()
        self._live_session_start_ts = session_start_ts
        part_number = 1
        should_shutdown_pc = False

        with sync_playwright() as pw:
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
                    cfg = self._cfg.all()
                    if meet_page.is_closed():
                        meet_page = context.new_page()

                    self._last_waiting_panel_open_ts = 0.0
                    self._last_noname_log_ts = 0.0
                    self._waiting_panel_opened_by_bot = False
                    self._cloud_recording_active = False
                    room_start_ts = time.monotonic()

                    meeting_url = self._open_new_room(meet_page, provider, cfg, tg)
                    if not meeting_url or self._stop_event.is_set():
                        if not self._stop_event.is_set():
                            self._log("Oda bağlantısı alınamadı (_open_new_room boş döndü).")
                            if cfg.get("telegram_enabled") and tg.is_configured():
                                tg.send_message(
                                    "⚠️ <b>Yeni oda açılamadı</b>, otomasyon sonlandırıldı "
                                    "(oturum düşmüş veya katılım engellenmiş olabilir; detay: <code>/log</code>)."
                                )
                            if part_number > 1 and cfg.get("portal_enabled") and portal.is_configured():
                                portal.mark_meeting_ended()
                                self._emit_state(portal="status_disconnected")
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

                    if cfg.get("whatsapp_enabled"):
                        if str(cfg.get("whatsapp_group_name") or "").strip():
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
                        elif part_number == 1:
                            self._log("WhatsApp Web etkin ancak grup adı boş; WhatsApp gönderimi atlandı.")
                    elif wa_page is not None and not wa_page.is_closed():
                        try:
                            wa_page.close()
                        except Exception:
                            pass
                        wa_page = None

                    if self._stop_event.is_set():
                        self._graceful_end_meeting(meet_page, provider, cfg, tg, force_stop_recording=True)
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

                    if outcome == "renew":
                        self._update_recording_badge(False, False)
                        self._emit_state(status="status_renewing")
                        self._log(f"Oda yenileniyor: {end_reason}")
                        self._graceful_end_meeting(meet_page, provider, cfg, tg, force_stop_recording=True)
                        self._drain_remote_queue()
                        part_number += 1
                        continue

                    self._update_recording_badge(self._cloud_recording_active, False)
                    verified = self._graceful_end_meeting(
                        meet_page,
                        provider,
                        cfg,
                        tg,
                        force_stop_recording=(outcome in ("os_shutdown", "force_pc_shutdown")),
                    )
                    self._update_recording_badge(False, False)
                    self._log(
                        "Toplantının kesin olarak sonlandığı doğrulandı."
                        if verified
                        else "Sonlandırma ekranı doğrulanamadı, tarayıcı güvenli kapatılıyor."
                    )

                    cfg = self._cfg.all()
                    if cfg.get("portal_enabled") and portal.is_configured():
                        portal.mark_meeting_ended()
                        self._emit_state(portal="status_disconnected")

                    if cfg.get("telegram_enabled") and tg.is_configured():
                        safe_reason = html.escape(end_reason or "Bilinmeyen neden.")
                        tg.send_message(
                            f"🔴 <b>Toplantı sonlandırıldı.</b>\n"
                            f"📌 <b>Sebep:</b> {safe_reason}"
                        )

                    if outcome == "force_pc_shutdown" or self._force_pc_shutdown_event.is_set():
                        should_shutdown_pc = True
                    elif (
                        (outcome == "end_with_shutdown" or self._remote_shutdown_event.is_set())
                        and cfg.get("shutdown_pc_on_end")
                        and not self._os_shutdown_event.is_set()
                    ):
                        should_shutdown_pc = True
                    break
            finally:
                if recorder_bot:
                    recorder_bot.stop()
                try:
                    context.close()
                except Exception:
                    pass

        latest_cfg = self._cfg.all()
        if not self._os_shutdown_event.is_set() and (
            should_shutdown_pc
            or self._force_pc_shutdown_event.is_set()
            or (self._remote_shutdown_event.is_set() and latest_cfg.get("shutdown_pc_on_end"))
        ):
            self._log("Bilgisayar 10 saniye içinde kapatılıyor...")
            shutdown_pc(10)

    # ------------------------------------------------------------------
    # Oda Açma ve Katılım Doğrulaması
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

        join_err = self._find_matching_text(page, _FALLBACK_JOIN_ERROR_TEXTS)
        if join_err:
            self._log(f"Odaya katılım engellendi ('{join_err}').")
            self._capture_error_to_telegram(page, tg, f"Google Meet engeli: {join_err}")
            return None

        mic_muted = False
        cam_muted = False
        joined = self._has_active_call_controls(page, provider)
        join_deadline = time.monotonic() + 14.0

        while not joined and time.monotonic() < join_deadline:
            if self._stop_event.is_set() or page.is_closed():
                return None

            if cfg.get("mute_mic_on_join") and not mic_muted:
                if self._try_click(page, provider, "mic_button", timeout=350):
                    mic_muted = True
            if cfg.get("mute_cam_on_join") and not cam_muted:
                if self._try_click(page, provider, "cam_button", timeout=350):
                    cam_muted = True

            if self._try_click(page, provider, "join_now_button", timeout=800):
                self._safe_wait(page, 2200)
                if self._find_matching_text(page, _FALLBACK_JOIN_ERROR_TEXTS):
                    self._log("Odaya katılım sırasında erişim engeli ekranı çıktı.")
                    self._capture_error_to_telegram(page, tg, "Odaya katılamadı (erişim engeli).")
                    return None
                if self._has_active_call_controls(page, provider):
                    joined = True
                    break
            else:
                if self._has_active_call_controls(page, provider):
                    joined = True
                    break
                self._safe_wait(page, 600)

        if not joined:
            self._log("Odaya katılım doğrulanamadı (lobide kalmış olabilir).")
            self._capture_error_to_telegram(page, tg, "'Şimdi katıl' doğrulanamadı.")

        popup_sels = self._selectors(provider, "dismiss_ready_popup")
        scoped_popup_sels = [s for s in popup_sels if "dialog" in s]
        if scoped_popup_sels:
            self._try_click_list(page, scoped_popup_sels, timeout=1200)
        elif popup_sels:
            self._try_click_list(page, popup_sels, timeout=1200)

        if cfg.get("mute_mic_on_join") and not mic_muted:
            self._try_click(page, provider, "mic_button", timeout=1200)
        if cfg.get("mute_cam_on_join") and not cam_muted:
            self._try_click(page, provider, "cam_button", timeout=1200)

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
                    candidate.wait_for(state="visible", timeout=1800)
                    candidate.click(timeout=4000)
                    opened_chat = True
                    break
                except Exception:
                    continue

            if not opened_chat:
                self._log(f"WhatsApp'ta '{group_name}' grubu bulunamadı; yanlış sohbete gönderimi önlemek için iptal edildi.")
                return wa_page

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
        if wa_page is None or wa_page.is_closed() or not keyword or not sent_link:
            return False
        try:
            texts = wa_page.evaluate(
                "() => Array.from(document.querySelectorAll('span.selectable-text')).slice(-100).map(e => e.innerText || '')"
            )
            seen_link = False
            kw = _tr_fold(keyword)
            for t in texts:
                if sent_link in t:
                    seen_link = True
                    continue
                if seen_link and kw in _tr_fold(t):
                    return True
        except Exception as exc:
            logger.debug("WhatsApp komut tarama hatası: %s", exc)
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
        layout_applied = False
        layout_attempts = 0
        meeting_had_guests = False
        empty_since_ts: Optional[float] = None
        ended_confirm_hits = 0
        seen_chat_count = 0
        self._last_chat_tail = ()
        last_badge_wake_ts = 0.0
        badge_missing_warned = False
        prev_inbound_bytes: Optional[int] = None
        last_inbound_active_ts: Optional[float] = None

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
            cfg = self._cfg.all()
            keyword = _tr_fold(cfg.get("shutdown_keyword") or "!kapat")

            if self._force_pc_shutdown_event.is_set():
                return "force_pc_shutdown", "Telegram üzerinden bilgisayar kapatma komutu (/pc_kapat) alındı."
            if self._remote_shutdown_event.is_set():
                return "end_with_shutdown", self._remote_shutdown_reason or "Telegram üzerinden kapatma komutu alındı."

            if meet_page.is_closed():
                reason = "Toplantı tarayıcı penceresi kapatıldı."
                self._log(reason)
                return "manual_stop", reason

            now = time.monotonic()

            # 0) Telegram Uzaktan Kontrol Kuyruğu (Playwright iş parçacığında güvenli çalışır)
            while not self._remote_cmd_queue.empty():
                try:
                    cmd_action, cmd_payload = self._remote_cmd_queue.get_nowait()
                except queue.Empty:
                    break

                if cmd_action == "shutdown":
                    reason = f"Telegram üzerinden kapatma komutu alındı: {cmd_payload[:60]}"
                    self._log(reason)
                    return "end_with_shutdown", reason
                if cmd_action == "pc_shutdown":
                    reason = "Telegram üzerinden bilgisayar kapatma komutu (/pc_kapat) alındı."
                    self._log(reason)
                    return "force_pc_shutdown", reason
                if cmd_action == "renew":
                    return "renew", "Telegram üzerinden oda yenileme komutu (/yenile) alındı."
                if cmd_action == "continue":
                    if webrtc.prompt_sent_ts > 0.0:
                        self._close_people_panel(meet_page, provider)
                    webrtc.reset_activity()
                elif cmd_action == "send_link":
                    tg.send_message(f"🔗 <b>Aktif Toplantı Bağlantısı:</b>\n{html.escape(sent_link)}")
                elif cmd_action == "screenshot":
                    self._send_live_screenshot_to_telegram(meet_page, tg)
                elif cmd_action == "rec_start":
                    if self._cloud_recording_active or self._is_cloud_recording_badge_visible(meet_page, provider):
                        tg.send_message("ℹ️ Bulut kaydı zaten aktif.")
                    else:
                        started = self._start_cloud_recording(meet_page, provider, tg)
                        self._cloud_recording_active = started
                        self._update_recording_badge(started, bool(recorder_bot and recorder_bot.is_recording))
                        tg.send_message("🔴 Bulut kaydı başlatıldı." if started else "⚠️ Bulut kaydı başlatılamadı.")
                elif cmd_action == "rec_stop":
                    stopped_ok = self._stop_cloud_recording(meet_page, provider)
                    self._update_recording_badge(
                        self._cloud_recording_active,
                        bool(recorder_bot and recorder_bot.is_recording),
                    )
                    tg.send_message(
                        "⏹️ Bulut kaydı durduruldu."
                        if stopped_ok
                        else "⚠️ Bulut kaydı durdurulamadı veya aktif kayıt bulunamadı."
                    )
                elif cmd_action == "layout_tiled":
                    forced_cfg = dict(cfg)
                    forced_cfg["auto_tiled_layout"] = True
                    forced_cfg["meeting_layout_mode"] = "tiled"
                    ok_layout = self._apply_tiled_layout(meet_page, provider, forced_cfg)
                    tg.send_message(
                        "⊞ Görünüm 'Karo içinde göster' düzenine geçirildi."
                        if ok_layout
                        else "⚠️ Görünüm düzeni değiştirilemedi."
                    )
                elif cmd_action == "toggle_mic":
                    self._wake_bottom_toolbar(meet_page, press_escape=False)
                    self._toggle_media_device(meet_page, "mic", want_on=(cmd_payload == "/ses_ac"), tg=tg)
                elif cmd_action == "toggle_cam":
                    self._wake_bottom_toolbar(meet_page, press_escape=False)
                    self._toggle_media_device(meet_page, "cam", want_on=(cmd_payload == "/kamera_ac"), tg=tg)
                elif cmd_action == "chat":
                    ok_chat = self._send_meet_chat(meet_page, provider, cmd_payload, keep_panel_open=False)
                    if ok_chat:
                        tg.send_message(f"💬 Sohbete gönderildi: <i>{html.escape(cmd_payload)}</i>")
                    else:
                        tg.send_message("⚠️ Toplantı sohbetine mesaj gönderilemedi (sohbet paneli açılamadı).")

            if recorder_bot:
                recorder_bot.check_health()

            effective_baseline = (
                2
                if (
                    recorder_bot
                    and recorder_bot.is_separate_participant
                    and not getattr(recorder_bot, "_drop_reported", False)
                )
                else 1
            )

            # 1) Maksimum oturum süresi emniyet sigortası
            max_hours = float(cfg.get("max_session_hours") or 0)
            if max_hours > 0 and (now - session_start_ts) >= max_hours * 3600:
                reason = f"Emniyet sigortası: Maksimum oturum süresi ({max_hours:g} saat) doldu."
                self._log(reason)
                return "end_with_shutdown", reason

            # 2) Süre limiti yenileme kontrolü (40 / 60 dk)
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

            # 3) Bekleyen katılımcıları onayla / whitelist uygula
            self._handle_waiting_participants(
                meet_page, provider, cfg, whitelist, tg, admit_selectors, deny_selectors, waiting_row_selectors
            )

            # 4) Katılımcı sayısı okuma (rozet + karo + gelen WebRTC çapraz doğrulama)
            count, badge_cnt, tile_cnt = self._read_participant_info(meet_page, provider)
            if (
                is_google_meet
                and meeting_had_guests
                and badge_cnt is None
                and (now - last_badge_wake_ts) >= 30.0
            ):
                last_badge_wake_ts = now
                self._wake_bottom_toolbar(meet_page, press_escape=False)
                count, badge_cnt, tile_cnt = self._read_participant_info(meet_page, provider)

            if badge_cnt is not None:
                badge_missing_warned = False

            if count is not None:
                self._emit_state(participants=count)
                if count > effective_baseline:
                    if not meeting_had_guests:
                        meeting_had_guests = True
                        webrtc.reset_activity()
                        self._log(f"İlk katılımcı algılandı (toplam: {count}, rozet: {badge_cnt}, karo: {tile_cnt}).")
                    if empty_since_ts is not None:
                        self._log(f"Katılımcı geri geldi ({count} kişi), boş oda sayacı iptal edildi.")
                        empty_since_ts = None

                    if not layout_applied and layout_attempts < 3:
                        layout_attempts += 1
                        if self._apply_tiled_layout(meet_page, provider, cfg):
                            layout_applied = True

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
                    and count <= effective_baseline
                ):
                    has_recent_inbound = (
                        last_inbound_active_ts is not None
                        and (now - last_inbound_active_ts) <= 15.0
                    )
                    if has_recent_inbound:
                        if empty_since_ts is not None:
                            self._log("Gelen WebRTC akışı aktif, boş oda sayacı iptal edildi.")
                            empty_since_ts = None
                    elif is_google_meet and badge_cnt is None:
                        if not badge_missing_warned:
                            self._log(
                                f"Katılımcı rozeti okunamadı (rozet=None, karo={tile_cnt}); "
                                "yanlış kapatmayı önlemek için boş oda sayacı başlatılmadı."
                            )
                            badge_missing_warned = True
                        empty_since_ts = None
                    else:
                        grace_sec = int(cfg.get("empty_room_grace_sec", 120))
                        if empty_since_ts is None:
                            empty_since_ts = now
                            self._log(
                                f"Odada katılımcı kalmadı (okunan: {count}, rozet: {badge_cnt}, "
                                f"karo: {tile_cnt}, taban: {effective_baseline}); {grace_sec} sn tolerans başlatıldı..."
                            )
                        elif (now - empty_since_ts) >= grace_sec:
                            confirmed_empty = True
                            if is_google_meet:
                                self._wake_bottom_toolbar(meet_page, press_escape=False)
                                count, badge_cnt, tile_cnt = self._read_participant_info(meet_page, provider)
                                if badge_cnt is None or count is None or count > effective_baseline:
                                    self._log(
                                        f"Son kontrolde oda boş doğrulanamadı "
                                        f"(okunan: {count}, rozet: {badge_cnt}, karo: {tile_cnt}); kapatma iptal edildi."
                                    )
                                    empty_since_ts = None
                                    confirmed_empty = False

                            if confirmed_empty:
                                reason = (
                                    f"Boş oda tolerans süresi ({grace_sec} sn) doldu "
                                    f"(okunan: {count}, rozet: {badge_cnt}, karo: {tile_cnt}, taban: {effective_baseline})."
                                )
                                self._log(reason)
                                return "end_with_shutdown", reason

            # 5) WhatsApp (isteğe bağlı) & Meet Sohbet komut kontrolü
            if cfg.get("whatsapp_enabled") and self._check_whatsapp_command(wa_page, keyword, sent_link):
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

            # 6) WebRTC Medya/Ses akışı takibi (hem gelen hem giden akış)
            if cfg.get("monitor_webrtc") and meeting_had_guests:
                stats = webrtc.sample(meet_page)
                inbound_now = int(stats.get("inboundBytes", 0))
                if prev_inbound_bytes is not None and (inbound_now - prev_inbound_bytes) >= 2000:
                    last_inbound_active_ts = now
                prev_inbound_bytes = inbound_now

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

            # 7) Toplantı kendiliğinden kapandıysa (aktif çağrı düğmesi yok + 2 ardışık doğrulama)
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
                    if self._os_shutdown_event.is_set():
                        return "os_shutdown", "Windows kapatma komutu nedeniyle toplantı sonlandırıldı."
                    if self._force_pc_shutdown_event.is_set():
                        return "force_pc_shutdown", "Telegram üzerinden bilgisayar kapatma komutu (/pc_kapat) alındı."
                    if self._remote_shutdown_event.is_set():
                        return "end_with_shutdown", self._remote_shutdown_reason or "Telegram üzerinden kapatma komutu alındı."
                    return "manual_stop", "Uygulama üzerinden kullanıcı tarafından durduruldu."
                if meet_page.is_closed():
                    return "manual_stop", "Toplantı tarayıcı penceresi kapatıldı."
                self._safe_wait(meet_page, 1000)

        if self._os_shutdown_event.is_set():
            return "os_shutdown", "Windows kapatma komutu nedeniyle toplantı sonlandırıldı."
        if self._force_pc_shutdown_event.is_set():
            return "force_pc_shutdown", "Telegram üzerinden bilgisayar kapatma komutu (/pc_kapat) alındı."
        if self._remote_shutdown_event.is_set():
            return "end_with_shutdown", self._remote_shutdown_reason or "Telegram üzerinden kapatma komutu alındı."
        return "manual_stop", "Uygulama üzerinden kullanıcı tarafından durduruldu."

    def _toggle_media_device(
        self, page, kind: str, want_on: bool, tg: TelegramBotClient
    ) -> None:
        if kind == "mic":
            selectors = (
                [
                    "button[aria-label*='Mikrofonu aç' i]",
                    "button[aria-label*='Turn on microphone' i]",
                ]
                if want_on
                else [
                    "button[aria-label*='Mikrofonu kapat' i]",
                    "button[aria-label*='Turn off microphone' i]",
                ]
            )
            label_ok = "🎙️ Mikrofon açıldı." if want_on else "🔇 Mikrofon kapatıldı."
            label_same = "ℹ️ Mikrofon zaten açık." if want_on else "ℹ️ Mikrofon zaten kapalı."
        else:
            selectors = (
                [
                    "button[aria-label*='Kamerayı aç' i]",
                    "button[aria-label*='Turn on camera' i]",
                ]
                if want_on
                else [
                    "button[aria-label*='Kamerayı kapat' i]",
                    "button[aria-label*='Turn off camera' i]",
                ]
            )
            label_ok = "📹 Kamera açıldı." if want_on else "🚫 Kamera kapatıldı."
            label_same = "ℹ️ Kamera zaten açık." if want_on else "ℹ️ Kamera zaten kapalı."

        if self._try_click_list(page, selectors, timeout=1200):
            tg.send_message(label_ok)
        else:
            tg.send_message(label_same)

    # ------------------------------------------------------------------
    # Katılımcı Kabulü (Yeni Kullanıcılar Yan Paneli) + Stabil Koordinat + Whitelist
    # ------------------------------------------------------------------
    def _scan_waiting_entries(self, page) -> List[Dict[str, Any]]:
        """Yan panelde veya açılır pencerede görünür tüm 'Kabul et' satırlarını doğrudan DOM'dan tarar."""
        if page is None or page.is_closed():
            return []
        try:
            res = page.evaluate(
                r"""() => {
                    const lc = (s) => (s || '').toLowerCase().replace(/i\u0307/g, 'i');
                    const admitExact = new Set(['kabul et', 'izin ver', 'admit']);
                    const admitAllExact = new Set(['tümünü kabul et', 'hepsini kabul et', 'admit all']);
                    const denyExact = new Set(['reddet', 'deny']);
                    const ignored = new Set([
                        'kabul et', 'izin ver', 'reddet', 'admit', 'deny',
                        'tümünü kabul et', 'hepsini kabul et', 'admit all',
                        'more_vert', 'person', 'person_add', 'close', 'done', 'check',
                        'diğer seçenekler', 'daha fazla seçenek', 'more options',
                        'bu görüşmeye katılmak istiyor', 'bir kişi bu görüşmeye katılmak istiyor',
                        'wants to join this call', 'katılmayı bekleyenler',
                        'kabul edilmeyi bekleyenler', 'waiting to be admitted', 'waiting in lobby'
                    ]);
                    const isIconToken = (s) => /^[a-z]+(_[a-z]+)+$/.test(s);

                    const isVisible = (el) => {
                        if (!el) return false;
                        const st = window.getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') === 0) return false;
                        if (el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
                        const r = el.getBoundingClientRect();
                        return r.width >= 16 && r.height >= 14 && r.bottom > 0 && r.right > 0;
                    };

                    const entries = [];
                    const seenBtns = new Set();

                    for (const el of document.querySelectorAll("button, [role='button'], span, a")) {
                        if (!isVisible(el) || el.childElementCount > 4) continue;
                        const txt = lc((el.innerText || el.textContent || '').trim());
                        if (!txt || txt.length > 30) continue;

                        const isAll = admitAllExact.has(txt);
                        const isSingle = admitExact.has(txt);
                        if (!isAll && !isSingle) continue;

                        const btn = el.closest("button, [role='button']") || el;
                        if (!isVisible(btn) || seenBtns.has(btn)) continue;
                        seenBtns.add(btn);

                        const br = btn.getBoundingClientRect();
                        let name = '';
                        let denyPos = null;
                        let menuPos = null;

                        if (!isAll) {
                            let row = btn.parentElement;
                            for (let depth = 0; depth < 6 && row && row !== document.body; depth++) {
                                const rr = row.getBoundingClientRect();
                                if (rr.height >= 32 && rr.height <= 220 && rr.width >= 140) {
                                    const lines = (row.innerText || '')
                                        .split(/\r?\n/)
                                        .map((s) => s.trim())
                                        .filter((s) => {
                                            const lowS = lc(s);
                                            return s && !ignored.has(lowS) && !isIconToken(lowS) && !/^\d+$/.test(s);
                                        });
                                    if (lines.length > 0) {
                                        name = lines[0];
                                        for (const b of row.querySelectorAll("button, [role='button']")) {
                                            if (b === btn || !isVisible(b)) continue;
                                            const bt = lc((b.innerText || '').trim());
                                            const bl = lc(b.getAttribute('aria-label') || '');
                                            const r2 = b.getBoundingClientRect();
                                            if (denyExact.has(bt) || bl.includes('reddet') || bl.includes('deny')) {
                                                denyPos = { x: r2.left + r2.width / 2, y: r2.top + r2.height / 2 };
                                            } else if (bt === 'more_vert' || bl.includes('seçenek') || bl.includes('option')) {
                                                menuPos = { x: r2.left + r2.width / 2, y: r2.top + r2.height / 2 };
                                            }
                                        }
                                        break;
                                    }
                                }
                                row = row.parentElement;
                            }
                        }

                        entries.push({
                            name,
                            isAll,
                            x: br.left + br.width / 2,
                            y: br.top + br.height / 2,
                            deny: denyPos,
                            menu: menuPos,
                        });
                    }
                    return entries;
                }"""
            )
            return res if isinstance(res, list) else []
        except Exception as exc:
            logger.debug("Bekleyen satır tarama hatası: %s", exc)
            return []

    def _stable_entry(
        self, page, match: Callable[[Dict[str, Any]], bool]
    ) -> Optional[Dict[str, Any]]:
        """Liste kayması/animasyon sırasında yanlış kişiye tıklamamak için konumu iki kez doğrular."""
        first = next((e for e in self._scan_waiting_entries(page) if match(e)), None)
        if not first:
            return None
        self._safe_wait(page, 180)
        second = next(
            (
                e
                for e in self._scan_waiting_entries(page)
                if match(e)
                and e.get("name") == first.get("name")
                and bool(e.get("isAll")) == bool(first.get("isAll"))
            ),
            None,
        )
        if not second:
            return None
        if (
            abs(float(second["x"]) - float(first["x"])) > 3.0
            or abs(float(second["y"]) - float(first["y"])) > 3.0
        ):
            return None
        return second

    def _close_people_panel(self, page, provider: Dict[str, Any]) -> bool:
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
        except Exception as exc:
            logger.debug("Kişiler paneli kapatma hatası: %s", exc)
            return False

    def _click_visible_waiting_pill_dom(self, page) -> Optional[str]:
        try:
            clicked_label = page.evaluate(
                """() => {
                    const lc = (s) => (s || '').toLowerCase().replace(/i\\u0307/g, 'i');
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
                        const text = lc((el.innerText || '').trim());
                        const combined = text + ' ' + lc((el.getAttribute('aria-label') || '').trim());
                        if (isDonePill(text)) continue;
                        if (patterns.some((p) => combined.includes(p))) {
                            el.click();
                            return (el.innerText || el.getAttribute('aria-label') || 'Bekleme butonu').trim().slice(0, 60);
                        }
                    }

                    for (const node of document.querySelectorAll('div, span')) {
                        if (!isVisible(node) || node.childElementCount > 4) continue;
                        const txt = lc((node.innerText || '').trim());
                        if (!txt || txt.length > 90 || isDonePill(txt)) continue;
                        if (!patterns.some((p) => txt.includes(p))) continue;

                        const container = node.closest("button, [role='button'], [role='alert'], [role='status'], [role='dialog']") || node.parentElement;
                        if (!container) continue;
                        const cTxt = lc((container.innerText || '').trim());
                        if (isDonePill(cTxt)) continue;

                        for (const b of container.querySelectorAll("button, [role='button']")) {
                            if (!isVisible(b) || b.disabled) continue;
                            const bt = lc((b.innerText || b.getAttribute('aria-label') || '').trim());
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
        except Exception as exc:
            logger.debug("Bekleme bildirimi tıklama hatası: %s", exc)
            return None

    def _open_waiting_panel_if_needed(
        self, page, cooldown_sec: float = 6.0, force: bool = False
    ) -> bool:
        if not force and self._scan_waiting_entries(page):
            return False
        now = time.monotonic()
        if (now - self._last_waiting_panel_open_ts) < cooldown_sec:
            return False

        clicked = self._click_visible_waiting_pill_dom(page)
        if clicked:
            self._last_waiting_panel_open_ts = now
            self._waiting_panel_opened_by_bot = True
            self._log(f"Bekleyenler bildirimi tıklandı ({clicked}).")
            self._safe_wait(page, 850)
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

        use_wl = bool(cfg.get("whitelist_enabled") and provider.get("supports_whitelist"))
        entries = self._scan_waiting_entries(page)
        has_named = any(not e.get("isAll") and str(e.get("name") or "").strip() for e in entries)
        if (not entries or (use_wl and not has_named)) and self._open_waiting_panel_if_needed(
            page,
            cooldown_sec=10.0 if use_wl else 5.0,
            force=(use_wl and not has_named),
        ):
            entries = self._scan_waiting_entries(page)

        acted_any = False
        has_pending_unknown = False

        if entries:
            if not use_wl:
                admit_all = self._stable_entry(page, lambda e: bool(e.get("isAll")))
                if admit_all:
                    page.mouse.click(float(admit_all["x"]), float(admit_all["y"]))
                    self._log("Bekleyen tüm katılımcılar kabul edildi.")
                    acted_any = True
                    self._safe_wait(page, 600)
                else:
                    for _ in range(10):
                        target = self._stable_entry(page, lambda e: not e.get("isAll"))
                        if target is None:
                            break
                        page.mouse.click(float(target["x"]), float(target["y"]))
                        guest_name = target.get("name") or "Katılımcı"
                        self._log(f"Bekleyen katılımcı kabul edildi: {guest_name}")
                        acted_any = True
                        self._safe_wait(page, 600)
            else:
                # Önce izinli listedekileri her tıklamada taze + stabil koordinatla kabul et
                for _ in range(10):
                    target = self._stable_entry(
                        page,
                        lambda e: (
                            not e.get("isAll")
                            and bool(str(e.get("name") or "").strip())
                            and whitelist.is_allowed(str(e.get("name") or "").strip())
                        ),
                    )
                    if target is None:
                        break
                    page.mouse.click(float(target["x"]), float(target["y"]))
                    self._log(f"[Whitelist] Kabul edildi: {target['name']}")
                    acted_any = True
                    self._safe_wait(page, 600)

                # Kalan bekleyenler için taze liste al
                remaining_entries = self._scan_waiting_entries(page)
                unknown_action = cfg.get("whitelist_unknown_action", "wait")
                for entry in remaining_entries:
                    if entry.get("isAll"):
                        continue
                    name_guess = str(entry.get("name") or "").strip()
                    if not name_guess:
                        has_pending_unknown = True
                        if time.monotonic() - self._last_noname_log_ts >= 30.0:
                            self._last_noname_log_ts = time.monotonic()
                            self._log(
                                "[Whitelist] Bekleyen katılımcının adı okunamadı; kabul edilemedi (DOM değişmiş olabilir)."
                            )
                            self._capture_error_to_telegram(page, tg, "Whitelist: bekleyen adı okunamadı.")
                        continue

                    if whitelist.is_allowed(name_guess):
                        continue

                    if unknown_action == "deny":
                        stable_deny = self._stable_entry(
                            page, lambda e, nm=name_guess: not e.get("isAll") and e.get("name") == nm
                        )
                        if stable_deny is None:
                            continue
                        deny_pos = stable_deny.get("deny")
                        menu_pos = stable_deny.get("menu")
                        denied = False
                        if isinstance(deny_pos, dict):
                            page.mouse.click(float(deny_pos["x"]), float(deny_pos["y"]))
                            denied = True
                        elif isinstance(menu_pos, dict):
                            page.mouse.click(float(menu_pos["x"]), float(menu_pos["y"]))
                            self._safe_wait(page, 350)
                            denied = self._click_by_text_regex(page, r"Reddet|Deny|Kaldır", timeout=800)
                        if denied:
                            self._log(f"[Whitelist] Reddedildi: {name_guess}")
                            acted_any = True
                            self._safe_wait(page, 500)
                            break  # Liste kaydığı için sonraki döngüde taze koordinatla devam et
                    else:
                        has_pending_unknown = True
                        if whitelist.should_notify_unknown(name_guess):
                            self._log(f"[Whitelist] Listede olmadığı için bekletiliyor: {name_guess}")
                            if unknown_action == "notify_telegram":
                                tg.send_message(
                                    f"⏳ <b>İzinli listede olmayan katılımcı bekliyor:</b> {html.escape(name_guess)}"
                                )

        if acted_any or self._waiting_panel_opened_by_bot:
            self._safe_wait(page, 450)
            remaining = self._scan_waiting_entries(page)
            if not remaining or has_pending_unknown:
                self._close_people_panel(page, provider)
                self._waiting_panel_opened_by_bot = False

    def _read_participant_info(
        self, page, provider: Dict[str, Any]
    ) -> Tuple[Optional[int], Optional[int], int]:
        if page is None or page.is_closed():
            return None, None, 0

        badge_count: Optional[int] = None
        tile_count = 0

        try:
            res = page.evaluate(
                r"""() => {
                    const lc = (s) => (s || '').toLowerCase().replace(/i\u0307/g, 'i');
                    const w = window.innerWidth || 1280;
                    const includeWords = ['kişi', 'kullanıcı', 'herkes', 'katılımcı', 'people', 'everyone', 'participant'];
                    const excludeWords = ['bekliyor', 'bekleyen', 'waiting', 'sohbet', 'chat', 'kayıt', 'record', 'etkinlik', 'activit', 'araç', 'tool', 'el ', 'hand', 'kabul', 'admit', 'ekle', 'add', 'yükselt', 'upgrade'];

                    const extractPureDigit = (root) => {
                        if (!root) return null;
                        const explicit = root.querySelector('.uGOf1d');
                        if (explicit) {
                            const t = (explicit.textContent || '').trim();
                            if (/^\d{1,3}$/.test(t)) return parseInt(t, 10);
                        }
                        for (const node of root.querySelectorAll('div, span')) {
                            if (node.childElementCount > 0) continue;
                            const t = (node.textContent || '').trim();
                            if (/^\d{1,3}$/.test(t)) return parseInt(t, 10);
                        }
                        const whole = (root.textContent || '').trim();
                        if (/^\d{1,3}$/.test(whole)) return parseInt(whole, 10);
                        return null;
                    };

                    let badge = null;

                    // 1) Klasik data-panel-id="1" ve aria-label rozet kontrolü
                    const candidates = Array.from(
                        document.querySelectorAll("button[data-panel-id='1'], [role='button'][data-panel-id='1'], button[aria-label], [role='button'][aria-label], button[data-tooltip]")
                    );
                    for (const el of candidates) {
                        const st = window.getComputedStyle(el);
                        if (st.display === 'none') continue;
                        if (el.closest("aside, [role='complementary']")) continue;

                        const isPanelOne = el.getAttribute('data-panel-id') === '1';
                        const lbl = lc(
                            (el.getAttribute('aria-label') || '') + ' ' +
                            (el.getAttribute('data-tooltip') || '')
                        );

                        if (!isPanelOne) {
                            if (!includeWords.some((kw) => lbl.includes(kw))) continue;
                            if (excludeWords.some((kw) => lbl.includes(kw))) continue;
                        }

                        const own = ((el.textContent || '') + ' ' + lbl).trim();
                        let n = null;
                        const m = own.match(/\b(\d{1,3})\b/);
                        if (m) {
                            n = parseInt(m[1], 10);
                        } else {
                            n = extractPureDigit(el.parentElement) ?? extractPureDigit(el.parentElement && el.parentElement.parentElement);
                        }
                        if (n !== null && n >= 1 && (badge === null || n > badge)) badge = n;
                    }

                    // 2) Yeni Google Meet sağ üst köşedeki [avatar + sayı] katılımcı hapı
                    if (badge === null) {
                        for (const el of document.querySelectorAll("button, [role='button']")) {
                            const st = window.getComputedStyle(el);
                            if (st.display === 'none') continue;
                            if (el.closest("aside, [role='complementary']")) continue;
                            const r = el.getBoundingClientRect();
                            if (r.top < 0 || r.top > 110 || r.left < w * 0.65) continue;
                            if (r.width < 28 || r.width > 160 || r.height < 24 || r.height > 64) continue;

                            const combined = lc(
                                (el.textContent || '') + ' ' +
                                (el.getAttribute('aria-label') || '') + ' ' +
                                (el.getAttribute('data-tooltip') || '')
                            );
                            if (excludeWords.some((kw) => combined.includes(kw))) continue;

                            const n = extractPureDigit(el);
                            if (n !== null && n >= 1 && (badge === null || n > badge)) badge = n;
                        }
                    }

                    // 3) Kullanıcılar yan paneli açıksa 'Katılımcılar' başlığındaki sayıyı oku
                    if (badge === null) {
                        for (const panel of document.querySelectorAll("aside, [role='complementary']")) {
                            for (const el of panel.querySelectorAll("button, [role='button'], div")) {
                                if (el.childElementCount > 4) continue;
                                const t = lc((el.innerText || '').trim());
                                if (!t || t.length > 40) continue;
                                if ((t.includes('katılımcılar') || t.includes('in call') || t.includes('participants')) && !t.includes('bekleyen')) {
                                    const m = t.match(/\b(\d{1,3})\b/);
                                    if (m) {
                                        const n = parseInt(m[1], 10);
                                        if (n >= 1) badge = n;
                                    }
                                }
                            }
                        }
                    }

                    // Sadece sahnedeki gerçek katılımcı karolarını say (yan paneldeki bekleyenleri hariç tut)
                    const ids = new Set();
                    for (const el of document.querySelectorAll("[data-participant-id]")) {
                        if (el.closest("aside, [role='complementary'], [role='dialog'], [role='alertdialog']")) continue;
                        const st = window.getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden') continue;
                        const pid = el.getAttribute('data-participant-id');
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
        except Exception as exc:
            logger.debug("Katılımcı rozeti okuma hatası: %s", exc)

        if badge_count is None:
            for sel in self._selectors(provider, "participant_count"):
                try:
                    loc = page.locator(sel).first
                    if loc.count() > 0:
                        txt = (loc.text_content(timeout=250) or "").strip()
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

    # ------------------------------------------------------------------
    # Alt Üç Nokta Menüsü & Görünüm Düzeni
    # ------------------------------------------------------------------
    def _open_more_options_menu(self, page, provider: Dict[str, Any]) -> bool:
        """Video karolarına veya kırmızı çıkış düğmesine dokunmadan alt çubuktaki üç nokta (⋮) menüsünü açar."""
        if page is None or page.is_closed():
            return False

        for attempt in range(2):
            self._wake_bottom_toolbar(page, press_escape=(attempt == 0))
            pos = None
            try:
                pos = page.evaluate(
                    """() => {
                        const lc = (s) => (s || '').toLowerCase().replace(/i\\u0307/g, 'i');
                        const h = window.innerHeight || 720;
                        const isVisible = (el) => {
                            if (!el) return false;
                            const st = window.getComputedStyle(el);
                            if (st.display === 'none' || st.visibility === 'hidden' || el.disabled) return false;
                            const r = el.getBoundingClientRect();
                            return r.width >= 24 && r.height >= 24;
                        };
                        const isLeaveBtn = (btn) => {
                            const lbl = lc(
                                (btn.getAttribute('aria-label') || '') + ' ' +
                                (btn.getAttribute('data-tooltip') || '')
                            );
                            const txt = lc(btn.innerText || btn.textContent || '');
                            const bg = window.getComputedStyle(btn).backgroundColor || '';
                            const isRed = bg.includes('234, 67, 53') || bg.includes('220, 54, 46') || bg.includes('217, 48, 37');
                            return (
                                isRed ||
                                txt.includes('call_end') ||
                                lbl.includes('ayrıl') ||
                                lbl.includes('sonlandır') ||
                                lbl.includes('leave') ||
                                lbl.includes('end call') ||
                                lbl.includes('end meeting')
                            );
                        };

                        let leaveBtn = null;
                        let leaveRect = null;
                        for (const btn of document.querySelectorAll("button, [role='button']")) {
                            if (!isVisible(btn)) continue;
                            const r = btn.getBoundingClientRect();
                            if (r.top < h - 130) continue;
                            if (isLeaveBtn(btn)) {
                                leaveBtn = btn;
                                leaveRect = r;
                                break;
                            }
                        }

                        const excludeLbl = [
                            'mikrofon', 'kamera', 'mic', 'camera', 'ses', 'video', 'audio',
                            'ekran', 'present', 'tepki', 'react', 'el ', 'hand', 'sohbet', 'chat',
                            'altyazı', 'caption'
                        ];
                        const candidates = [];
                        for (const btn of document.querySelectorAll("button, [role='button']")) {
                            if (!isVisible(btn) || btn === leaveBtn || isLeaveBtn(btn)) continue;
                            if (btn.closest("[data-participant-id], [data-requested-participant-id]")) continue;

                            const r = btn.getBoundingClientRect();
                            if (r.top < h - 120) continue;
                            if (leaveRect && r.right > leaveRect.left + 2) continue;

                            const txt = lc((btn.innerText || btn.textContent || '').trim());
                            const lbl = lc(
                                (btn.getAttribute('aria-label') || '') + ' ' +
                                (btn.getAttribute('data-tooltip') || '')
                            );
                            if (excludeLbl.some((w) => lbl.includes(w))) continue;

                            const isMore =
                                txt === 'more_vert' ||
                                lbl.includes('diğer seçenek') ||
                                lbl.includes('daha fazla seçenek') ||
                                lbl.includes('more option');

                            if (isMore) {
                                candidates.push({
                                    x: r.left + r.width / 2,
                                    y: r.top + r.height / 2,
                                    top: r.top,
                                });
                            }
                        }

                        // Etiket eşleşmezse yalnızca kırmızı düğmenin hemen solundaki güvenli düğmeyi seç
                        if (!candidates.length && leaveRect) {
                            const leaveCy = leaveRect.top + leaveRect.height / 2;
                            for (const btn of document.querySelectorAll("button, [role='button']")) {
                                if (!isVisible(btn) || btn === leaveBtn || isLeaveBtn(btn)) continue;
                                if (btn.closest("[data-participant-id], [data-requested-participant-id]")) continue;
                                const r = btn.getBoundingClientRect();
                                const cy = r.top + r.height / 2;
                                const gap = leaveRect.left - r.right;
                                if (Math.abs(cy - leaveCy) > 28 || gap < 0 || gap > 32) continue;
                                const lbl = lc((btn.getAttribute('aria-label') || '') + ' ' + (btn.getAttribute('data-tooltip') || ''));
                                if (excludeLbl.some((w) => lbl.includes(w))) continue;
                                candidates.push({ x: r.left + r.width / 2, y: cy, top: r.top });
                            }
                        }

                        if (!candidates.length) return null;

                        if (leaveRect) {
                            const leaveCy = leaveRect.top + leaveRect.height / 2;
                            const leaveCx = leaveRect.left + leaveRect.width / 2;
                            const sameBar = candidates.filter((c) => Math.abs(c.y - leaveCy) <= 36);
                            if (sameBar.length) {
                                sameBar.sort((a, b) => Math.abs(a.x - leaveCx) - Math.abs(b.x - leaveCx));
                                return { x: sameBar[0].x, y: sameBar[0].y };
                            }
                        }

                        candidates.sort((a, b) => b.top - a.top);
                        return { x: candidates[0].x, y: candidates[0].y };
                    }"""
                )
            except Exception:
                pos = None

            if isinstance(pos, dict) and "x" in pos and "y" in pos:
                page.mouse.click(float(pos["x"]), float(pos["y"]))
                self._safe_wait(page, 600)
                if self._first_visible(page, ["[role='menu']", "[role='menuitem']"], timeout=800):
                    return True

        return False

    def _apply_tiled_layout(self, page, provider: Dict[str, Any], cfg: Dict[str, Any]) -> bool:
        try:
            mode = str(cfg.get("meeting_layout_mode") or "").strip().lower()
            if not mode or (mode == "tiled" and not cfg.get("auto_tiled_layout", True)):
                mode = "tiled" if cfg.get("auto_tiled_layout") else "auto"
            hide_no_video = bool(cfg.get("hide_tiles_without_video", False))

            if mode == "auto" and not hide_no_video:
                return True

            if not self._open_more_options_menu(page, provider):
                self._log("Görünüm ayarı için alt üç nokta menüsü açılamadı.")
                return False

            opened_view = (
                self._try_click(page, provider, "change_layout_item", timeout=1500)
                or self._click_by_text_regex(
                    page, r"Görünümü ayarla|Düzeni değiştir|Adjust view|Change layout", timeout=1000
                )
            )
            if not opened_view:
                page.keyboard.press("Escape")
                return False

            self._safe_wait(page, 700)

            layout_map = {
                "tiled": (
                    "tiled_layout_option",
                    r"Karo içinde göster|Show in tile|Karo \(eski\)|Tiled \(legacy\)|Döşemeli|Tiled",
                    "Karo içinde göster",
                ),
                "spotlight": ("spotlight_layout_option", r"^Odak$|^Spotlight$", "Odak"),
                "sidebar": ("sidebar_layout_option", r"Kenar çubuğu|Sidebar", "Kenar çubuğu"),
                "auto": ("auto_layout_option", r"Otomatik \(dinamik\)|Auto \(dynamic\)", "Otomatik (dinamik)"),
            }
            sel_key, rx_pat, label_tr = layout_map.get(mode, layout_map["tiled"])

            selected = (
                self._try_click(page, provider, sel_key, timeout=1200)
                or self._click_by_text_regex(page, rx_pat, timeout=1000)
            )

            if not selected and mode == "tiled":
                try:
                    selected = bool(
                        page.evaluate(
                            """() => {
                                const lc = (s) => (s || '').toLowerCase().replace(/i\\u0307/g, 'i');
                                const root = document.querySelector("div[role='dialog'], aside, [role='complementary']") || document.body;
                                for (const el of root.querySelectorAll("label, [role='radio'], li, div")) {
                                    const st = window.getComputedStyle(el);
                                    if (st.display === 'none' || st.visibility === 'hidden') continue;
                                    const r = el.getBoundingClientRect();
                                    if (r.width < 40 || r.height < 18 || r.height > 120) continue;
                                    const txt = lc((el.innerText || el.getAttribute('aria-label') || '').trim());
                                    if (!txt || txt.length > 80) continue;
                                    if (txt.includes('gizle') || txt.includes('olmayan') || txt.includes('hide') || txt.includes('without')) continue;

                                    const isTileOpt =
                                        txt.includes('karo içinde göster') ||
                                        txt.includes('show in tile') ||
                                        txt.includes('karo (eski)') ||
                                        txt.includes('döşemeli') ||
                                        txt === 'karo' ||
                                        txt === 'tiled';
                                    if (!isTileOpt) continue;

                                    const radio = el.querySelector("input[type='radio'], [role='radio']") || el;
                                    radio.click();
                                    return true;
                                }
                                return false;
                            }"""
                        )
                    )
                except Exception:
                    selected = False

            if selected:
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
            return selected
        except Exception as exc:
            logger.debug("Görünüm düzeni hatası: %s", exc)
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            return False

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

    # ------------------------------------------------------------------
    # Toplantı Sohbeti Okuma / Gönderme
    # ------------------------------------------------------------------
    def _open_chat_panel(self, page, provider: Dict[str, Any]) -> bool:
        if page is None or page.is_closed():
            return False

        self._wake_bottom_toolbar(page, press_escape=False)
        chat_sels = self._merge_selectors(provider, "chat_panel_button", _FALLBACK_CHAT_BUTTON_SELECTORS)
        if self._try_click_list(page, chat_sels, timeout=600):
            return True

        try:
            pos = page.evaluate(
                """() => {
                    const h = window.innerHeight || 720;
                    for (const btn of document.querySelectorAll("button, [role='button']")) {
                        const st = window.getComputedStyle(btn);
                        if (st.display === 'none' || st.visibility === 'hidden' || btn.disabled) continue;
                        if (btn.closest("[data-participant-id], [data-requested-participant-id]")) continue;
                        const r = btn.getBoundingClientRect();
                        if (r.width < 20 || r.height < 20 || r.top < h - 140) continue;
                        const lbl = (
                            btn.getAttribute('aria-label') ||
                            btn.getAttribute('data-tooltip') ||
                            ''
                        ).toLowerCase();
                        const txt = (btn.innerText || '').trim().toLowerCase();
                        if (
                            lbl.includes('sohbet') ||
                            lbl.includes('chat') ||
                            txt === 'chat' ||
                            txt === 'chat_bubble' ||
                            txt === 'chat_bubble_outline'
                        ) {
                            return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
                        }
                    }
                    return null;
                }"""
            )
            if isinstance(pos, dict) and "x" in pos and "y" in pos:
                page.mouse.click(float(pos["x"]), float(pos["y"]))
                return True
        except Exception:
            pass
        return False

    def _send_meet_chat(
        self, page, provider: Dict[str, Any], text: str, keep_panel_open: bool = False
    ) -> bool:
        if page is None or page.is_closed() or not text:
            return False
        try:
            input_sels = self._merge_selectors(provider, "chat_input", _FALLBACK_CHAT_INPUT_SELECTORS)
            chat_input = self._first_visible(page, input_sels, timeout=300)
            if chat_input is None:
                if not self._open_chat_panel(page, provider):
                    self._log("Toplantı sohbet düğmesi bulunamadı.")
                    return False
                self._safe_wait(page, 700)
                chat_input = self._first_visible(page, input_sels, timeout=1500)

            if chat_input is None:
                self._log("Toplantı sohbet mesaj kutusu bulunamadı (sohbet kapalı olabilir).")
                return False

            chat_input.click(timeout=1500)
            self._safe_wait(page, 150)
            try:
                chat_input.fill(text, timeout=1500)
            except Exception:
                self._type_unicode(page, text)

            self._safe_wait(page, 150)
            chat_input.press("Enter")
            self._safe_wait(page, 300)

            send_btn = self._first_visible(
                page,
                [
                    "aside button[aria-label*='gönder' i]:not([disabled])",
                    "aside button[aria-label*='send' i]:not([disabled])",
                    "div[role='complementary'] button[aria-label*='gönder' i]:not([disabled])",
                    "div[role='complementary'] button[aria-label*='send' i]:not([disabled])",
                ],
                timeout=300,
            )
            if send_btn is not None:
                try:
                    if not send_btn.is_disabled():
                        send_btn.click(timeout=800)
                except Exception:
                    pass

            self._safe_wait(page, 400)
            if not keep_panel_open:
                self._close_people_panel(page, provider)
            return True
        except Exception as exc:
            self._log(f"Toplantı sohbet mesajı gönderme hatası: {exc}")
            return False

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
                if count == seen_count:
                    return None, seen_count

                if count > seen_count:
                    start_idx = max(seen_count, count - 6)
                else:
                    # Panel açılıp kapandığında veya sanallaştırıldığında önceki mesajları tekrar işleme
                    recent_start = max(0, count - 6)
                    recent_msgs = [
                        _tr_fold(nodes.nth(i).inner_text(timeout=300) or "")
                        for i in range(recent_start, count)
                    ]
                    tail = list(self._last_chat_tail)
                    overlap = 0
                    max_k = min(len(tail), len(recent_msgs))
                    for k in range(max_k, 0, -1):
                        if tail[-k:] == recent_msgs[:k]:
                            overlap = k
                            break
                    if overlap == len(recent_msgs) or (tail and recent_msgs == tail[-len(recent_msgs):]):
                        self._last_chat_tail = tuple(recent_msgs)
                        return None, count
                    start_idx = recent_start + overlap

                cmd: Optional[str] = None
                snapshot_start = max(0, count - 6)
                snapshot: List[str] = []
                for idx in range(snapshot_start, count):
                    raw = _tr_fold(nodes.nth(idx).inner_text(timeout=300) or "")
                    snapshot.append(raw)
                    if idx < start_idx:
                        continue
                    if (
                        not raw
                        or "quorumdesk:" in raw
                        or "aktivite algilanmadi" in raw
                        or "süre limiti yaklaşiyor" in raw
                    ):
                        continue
                    if keyword and keyword in raw:
                        self._last_chat_tail = tuple(snapshot)
                        return "shutdown", count
                    if _CONTINUE_REPLY_RE.search(raw):
                        cmd = "continue"
                self._last_chat_tail = tuple(snapshot)
                return cmd, count
            except Exception as exc:
                logger.debug("Sohbet okuma hatası (%s): %s", sel, exc)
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
        if self._find_top_right_recording_badge(page) is not None:
            return True
        if provider.get("id") == "google_meet":
            for sel in self._selectors(provider, "active_recording_badge"):
                try:
                    loc = page.locator(sel)
                    for idx in range(min(loc.count(), 4)):
                        item = loc.nth(idx)
                        if item.is_visible():
                            box = item.bounding_box()
                            if box and box.get("y", 999) < 160:
                                return True
                except Exception:
                    continue
            return False
        return self._first_visible(page, self._selectors(provider, "active_recording_badge"), timeout=250) is not None

    def _start_cloud_recording(
        self, page, provider: Dict[str, Any], tg: TelegramBotClient
    ) -> bool:
        if page is None or page.is_closed():
            return False

        try:
            self._log("Bulut kaydı başlatılıyor (1/4: Alt üç nokta menüsü açılıyor)...")
            opened_menu = self._open_more_options_menu(page, provider) or self._try_click(
                page, provider, "meeting_tools_button", timeout=1200
            )
            if not opened_menu:
                self._capture_error_to_telegram(page, tg, "Alt üç nokta / toplantı menüsü bulunamadı.")
                return False

            self._safe_wait(page, 600)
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
                            if item.is_visible():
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

    def _stop_cloud_recording(self, page, provider: Dict[str, Any]) -> bool:
        if page is None or page.is_closed():
            return False
        if not self._cloud_recording_active and not self._is_cloud_recording_badge_visible(page, provider):
            return False

        try:
            self._log("Bulut kaydı durduruluyor (1/4: Sağ üst Kayıt düğmesi)...")
            opened_top = False
            pos = self._find_top_right_recording_badge(page)
            if pos:
                page.mouse.click(float(pos["x"]), float(pos["y"]))
                opened_top = True
            if not opened_top:
                opened_top = self._try_click(page, provider, "active_recording_badge", timeout=1200)
            if not opened_top and self._cloud_recording_active:
                if self._open_more_options_menu(page, provider):
                    self._safe_wait(page, 600)
                    opened_top = self._try_click(page, provider, "record_menu_item", timeout=1200)
                if not opened_top and self._try_click(page, provider, "meeting_tools_button", timeout=1200):
                    self._safe_wait(page, 600)
                    opened_top = self._try_click(page, provider, "record_menu_item", timeout=1200)

            if not opened_top:
                self._log("Aktif bulut kaydı düğmesi bulunamadı, durdurma adımı atlandı.")
                self._cloud_recording_active = False
                return False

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
                            if item.is_visible():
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

            if confirmed or not self._is_cloud_recording_badge_visible(page, provider):
                self._cloud_recording_active = False
            if confirmed:
                self._log("Bulut kaydı durduruldu ve onaylandı.")
                self._safe_wait(page, 1800)
                return True
            self._log("Bulut kaydı durdurma onayı doğrulanamadı.")
            return False
        except Exception as exc:
            self._log(f"Bulut kaydı durdurma hatası: {exc}")
            return False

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
        except Exception as exc:
            logger.debug("Görüşmeden ayrıl butonu tıklama hatası: %s", exc)
            return False

    def _graceful_end_meeting(
        self,
        page,
        provider: Dict[str, Any],
        cfg: Dict[str, Any],
        tg: TelegramBotClient,
        force_stop_recording: bool = False,
    ) -> bool:
        if page is None or page.is_closed():
            return True

        ended_texts = self._merge_selectors(provider, "ended_verification_texts", _FALLBACK_ENDED_TEXTS)

        if not self._has_active_call_controls(page, provider) and self._find_matching_text(page, ended_texts):
            self._log("Çıkış / yükleme ekranı algılandı, işlemlerin yerleşmesi için bekleniyor...")
            self._safe_wait(page, 4000)
            return True

        if (
            force_stop_recording
            or self._cloud_recording_active
            or (cfg.get("cloud_recording_enabled") and cfg.get("stop_cloud_recording_before_end"))
        ):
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