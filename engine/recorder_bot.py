import base64
import logging
import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.paths import APP_NAME, get_data_dir, get_profile_dir

logger = logging.getLogger(APP_NAME)

RECORDER_TAB_TITLE = "QuorumDesk_Recorder_Tab"

_RECORDER_INIT_JS = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
(() => {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
    const origGetUserMedia = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = async (constraints) => {
        const stream = await origGetUserMedia(constraints);
        try {
            stream.getTracks().forEach((t) => { t.enabled = false; });
        } catch (e) {}
        return stream;
    };
})();
"""

_ACTIVE_CHUNK_WRITER: Optional[Callable[[str], None]] = None


def _dispatch_chunk(b64_data: str) -> None:
    if _ACTIVE_CHUNK_WRITER is not None:
        _ACTIVE_CHUNK_WRITER(b64_data)


def _find_browser_channel() -> Optional[str]:
    """Sistemde kurulu Chrome veya Edge varsa Playwright channel adını döndürür."""
    if os.name != "nt":
        return None

    roots = [
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    chrome_rel = Path("Google") / "Chrome" / "Application" / "chrome.exe"
    edge_rel = Path("Microsoft") / "Edge" / "Application" / "msedge.exe"

    for root in roots:
        if root and (Path(root) / chrome_rel).exists():
            return "chrome"
    for root in roots:
        if root and (Path(root) / edge_rel).exists():
            return "msedge"
    return None


def _find_ffmpeg() -> Optional[str]:
    """Sistemdeki veya imageio-ffmpeg paketindeki FFmpeg çalıştırılabilirini bulur."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    return None


def _send_window_to_back(title_substring: str) -> bool:
    """
    Recorder penceresini simge durumuna küçültmeden (GPU kare üretimini durdurmadan)
    Win32 Z-sırasında en arkaya gönderir.
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        HWND_BOTTOM = 1
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOACTIVATE = 0x0010

        matched: List[int] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _enum_cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if title_substring.lower() in buf.value.lower():
                    matched.append(hwnd)
            return True

        user32.EnumWindows(_enum_cb, 0)
        for hwnd in matched:
            user32.SetWindowPos(
                hwnd,
                HWND_BOTTOM,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )
        return bool(matched)
    except Exception:
        return False


class LocalRecorderBot:
    """
    İzole ikinci profilde Meet sekmesini mikrofonu ve kamerası kapalı olarak kaydeder;
    misafir engeli çıkarsa ana Meet sekmesine düşer ve kaydı standart MP4'e dönüştürür.
    """

    def __init__(
        self,
        playwright,
        provider: Dict[str, Any],
        output_dir: str = "",
        send_disclaimer: bool = True,
        disclaimer_text: str = "",
        log_cb: Optional[Callable[[str], None]] = None,
        bot_name: str = "QuorumDesk Recorder",
    ) -> None:
        self._pw = playwright
        self._provider = provider
        self._output_dir = Path(output_dir) if output_dir else (get_data_dir() / "recordings")
        self._send_disclaimer = send_disclaimer
        self._disclaimer_text = disclaimer_text or (
            "QuorumDesk: Bu toplantı yerel arşiv amacıyla kaydedilmektedir."
        )
        self._log_cb = log_cb
        self._bot_name = (bot_name or "QuorumDesk Recorder").strip()

        self._context = None
        self._page = None
        self._using_host_page = False
        self._file_handle = None
        self._raw_path: Optional[Path] = None
        self._final_path: Optional[Path] = None
        self._is_recording = False
        self._bytes_written = 0
        self._drop_reported = False

    @property
    def is_recording(self) -> bool:
        return self._is_recording

    @property
    def is_separate_participant(self) -> bool:
        return self._is_recording and not self._using_host_page

    def _log(self, msg: str) -> None:
        full = f"[Recorder Bot] {msg}"
        logger.info(full)
        if self._log_cb:
            try:
                self._log_cb(full)
            except Exception:
                pass

    def _selectors(self, key: str) -> List[str]:
        return list(self._provider.get("selectors", {}).get(key, []))

    def _try_click_any(self, page, selectors: List[str], timeout: int = 1200) -> bool:
        if page is None or page.is_closed():
            return False
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                if loc.is_visible(timeout=timeout):
                    loc.click(timeout=timeout)
                    return True
            except Exception:
                continue
        return False

    def _click_by_text_regex(self, page, pattern: str, timeout: int = 800) -> bool:
        if page is None or page.is_closed():
            return False
        rx = re.compile(pattern, re.IGNORECASE)
        for locator in (
            page.get_by_role("button", name=rx),
            page.get_by_text(rx),
        ):
            try:
                total = min(locator.count(), 6)
                for idx in range(total):
                    item = locator.nth(idx)
                    if item.is_visible(timeout=timeout):
                        if item.is_disabled():
                            continue
                        item.click(timeout=timeout)
                        return True
            except Exception:
                continue
        return False

    def _safe_wait(self, page, ms: int) -> None:
        try:
            if page is not None and not page.is_closed():
                page.wait_for_timeout(ms)
                return
        except Exception:
            pass
        time.sleep(ms / 1000.0)

    def _write_chunk(self, b64_data: str) -> None:
        if not self._file_handle or not b64_data:
            return
        try:
            raw = base64.b64decode(b64_data, validate=True)
            self._file_handle.write(raw)
            self._bytes_written += len(raw)
        except Exception as exc:
            logger.debug("Recorder chunk yazma hatası: %s", exc)

    def _close_recorder_context(self) -> None:
        if self._context is not None:
            try:
                self._context.close()
            except Exception:
                pass
            self._context = None
        if not self._using_host_page:
            self._page = None

    def _ensure_mic_cam_muted(self, page) -> bool:
        """
        Yalnızca AÇIK olan (data-is-muted='false') mikrofon ve kamera butonlarını kapatır;
        zaten kapalı olanlara dokunmaz.
        """
        if page is None or page.is_closed():
            return False

        clicked_any = False
        try:
            clicked = page.evaluate(
                """() => {
                    let count = 0;
                    const buttons = Array.from(
                        document.querySelectorAll("button[data-is-muted='false'], [role='button'][data-is-muted='false']")
                    );
                    for (const btn of buttons) {
                        const rect = btn.getBoundingClientRect();
                        if (rect.width === 0 || rect.height === 0) continue;
                        const label = (btn.getAttribute('aria-label') || '').toLowerCase();
                        const isMicOrCam =
                            label.includes('mikrofon') ||
                            label.includes('microphone') ||
                            label.includes('kamera') ||
                            label.includes('camera') ||
                            label.includes('ctrl + d') ||
                            label.includes('ctrl + e') ||
                            label.includes('ctrl+d') ||
                            label.includes('ctrl+e');
                        const isMenu =
                            label.includes('ayar') ||
                            label.includes('setting') ||
                            label.includes('seçenek') ||
                            label.includes('option') ||
                            label.includes('efekt') ||
                            label.includes('effect');
                        if (isMicOrCam && !isMenu) {
                            btn.click();
                            count++;
                        }
                    }
                    return count;
                }"""
            )
            if clicked:
                clicked_any = True
                self._safe_wait(page, 300)
        except Exception:
            pass

        if self._try_click_any(page, self._selectors("mic_button"), timeout=250):
            clicked_any = True
        if self._try_click_any(page, self._selectors("cam_button"), timeout=250):
            clicked_any = True

        return clicked_any

    def check_health(self) -> None:
        """Bot arka planda çalışırken odadan düşerse tam sebebini günlüğe yazar."""
        if not self._is_recording or self._using_host_page or self._drop_reported:
            return
        if self._page is None or self._page.is_closed():
            self._drop_reported = True
            self._log("Uyarı: Kayıt sekmesi beklenmedik şekilde kapandı.")
            return
        try:
            body = (self._page.inner_text("body", timeout=500) or "").strip()
            low = body.lower()
            drop_markers = (
                "toplantıdan ayrıldınız",
                "çağrıdan ayrıldınız",
                "görüşmeden ayrıldınız",
                "görüşmeden çıkarıldınız",
                "toplantıdan çıkarıldınız",
                "bağlantı koptu",
                "yeniden katıl",
                "ana ekrana dön",
                "you left the meeting",
                "you were removed",
                "connection lost",
                "rejoin",
            )
            if any(m in low for m in drop_markers):
                self._drop_reported = True
                snippet = " | ".join(line.strip() for line in body.splitlines() if line.strip())[:160]
                self._log(f"Uyarı: Kayıt kullanıcısı odadan ayrıldı -> {snippet}")
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Başlatma Akışı
    # ------------------------------------------------------------------
    def start(self, meeting_url: str, part_number: int = 1, host_page=None) -> bool:
        try:
            self._output_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            self._raw_path = self._output_dir / f"{stamp}_Part{part_number}.raw.webm"
            self._final_path = self._output_dir / f"{stamp}_Part{part_number}.mp4"
            self._using_host_page = False
            self._drop_reported = False

            channel = _find_browser_channel()
            launch_args = [
                "--no-first-run",
                "--no-default-browser-check",
                "--use-fake-device-for-media-stream",
                "--autoplay-policy=no-user-gesture-required",
                "--enable-usermedia-screen-capturing",
                "--allow-http-screen-capture",
                "--auto-accept-this-tab-capture",
                f"--auto-select-tab-capture-source-by-title={RECORDER_TAB_TITLE}",
                "--disable-background-timer-throttling",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
                "--disable-features=CalculateNativeWinOcclusion,IntensiveWakeUpThrottling",
                "--window-size=1280,720",
            ]
            ctx_kwargs: Dict[str, Any] = {
                "user_data_dir": str(get_profile_dir("recorder")),
                "headless": False,
                "args": launch_args,
                "chromium_sandbox": True,
                "ignore_default_args": ["--enable-automation", "--no-sandbox"],
                "no_viewport": True,
            }
            if channel:
                ctx_kwargs["channel"] = channel

            self._log(f"İkinci profil başlatılıyor (Part {part_number})...")
            self._context = self._pw.chromium.launch_persistent_context(**ctx_kwargs)
            try:
                self._context.grant_permissions(
                    ["microphone", "camera"], origin="https://meet.google.com"
                )
            except Exception:
                pass
            self._context.add_init_script(_RECORDER_INIT_JS)
            self._page = (
                self._context.pages[0] if self._context.pages else self._context.new_page()
            )
            self._page.on("crash", lambda *_: self._log("Uyarı: Kayıt sekmesi çöktü (tab crash)."))
            self._page.goto(meeting_url, wait_until="domcontentloaded", timeout=45000)

            self._join_as_guest_or_member(self._page)

            status = self._wait_for_admission(self._page, host_page=host_page, timeout_sec=25)

            if status == "joined":
                self._log("Recorder Bot toplantıya katıldı.")
                self._safe_wait(self._page, 1000)
                if self._ensure_mic_cam_muted(self._page):
                    self._log("Recorder Bot mikrofonu ve kamerası kapatıldı.")

                if self._send_disclaimer:
                    self._send_disclaimer_message(self._page)

                self._start_tab_media_recorder(self._page, lock_title=True)

                self._safe_wait(self._page, 400)
                _send_window_to_back(RECORDER_TAB_TITLE)
                if host_page is not None and not host_page.is_closed():
                    try:
                        host_page.bring_to_front()
                    except Exception:
                        pass
                return self._is_recording

            if status == "rejected":
                self._log(
                    "Google Meet misafir girişini engelledi. Ana toplantı sekmesinden kayda geçiliyor..."
                )
            elif status == "closed":
                self._log("Kayıt tarayıcısı kapandı; ana toplantı sekmesinden kayda geçiliyor...")
            else:
                self._log("İkinci profil odaya alınamadı; ana toplantı sekmesinden kayda geçiliyor...")

            self._close_recorder_context()

            if host_page is not None and not host_page.is_closed():
                self._using_host_page = True
                self._page = host_page
                try:
                    host_page.bring_to_front()
                except Exception:
                    pass
                if self._send_disclaimer:
                    self._send_disclaimer_message(host_page)
                self._start_tab_media_recorder(host_page, lock_title=False)
                return self._is_recording

            return False
        except Exception as exc:
            self._log(f"Başlatma hatası: {exc}")
            self.stop()
            return False

    def _is_inside_meeting(self, page) -> bool:
        if page is None or page.is_closed():
            return False
        leave_selectors = self._selectors("leave_call_button") + [
            "button[aria-label*='Çağrıdan ayrıl' i]",
            "button[aria-label*='Görüşmeden ayrıl' i]",
            "button[aria-label*='Aramadan ayrıl' i]",
            "button[aria-label*='Toplantıdan ayrıl' i]",
            "button[aria-label*='Leave call' i]",
            "button[jsname='CQylAd']",
        ]
        for sel in leave_selectors:
            try:
                if page.locator(sel).first.is_visible(timeout=200):
                    return True
            except Exception:
                continue
        return False

    def _is_rejected_screen(self, page) -> bool:
        if page is None or page.is_closed():
            return False
        try:
            body = (page.inner_text("body", timeout=400) or "").lower()
            markers = (
                "bu video görüşmesine katılamazsınız",
                "you can't join this video call",
                "ana ekrana dönülüyor",
                "returning to home screen",
                "katılma isteğiniz reddedildi",
                "your request to join was denied",
            )
            return any(m in body for m in markers)
        except Exception:
            return False

    def _join_as_guest_or_member(self, page) -> None:
        deadline = time.monotonic() + 25.0
        guest_clicked = False
        name_filled = False

        while time.monotonic() < deadline:
            if page.is_closed() or self._is_inside_meeting(page) or self._is_rejected_screen(page):
                return

            if not guest_clicked:
                if self._click_by_text_regex(
                    page,
                    r"Misafir olarak devam et|Continue as guest|Oturum açmadan devam et|Use without an account",
                    timeout=500,
                ):
                    guest_clicked = True
                    self._log("Misafir olarak devam et tıklandı.")
                    self._safe_wait(page, 1200)
                    continue

            if not name_filled:
                name_locators = [
                    page.get_by_placeholder(re.compile(r"Adınızı girin|Your name", re.IGNORECASE)).first,
                    page.get_by_label(re.compile(r"Adınızı girin|Your name", re.IGNORECASE)).first,
                    page.locator("input[type='text']").first,
                ]
                for loc in name_locators:
                    try:
                        if loc.is_visible(timeout=400):
                            loc.click(timeout=1000)
                            self._safe_wait(page, 150)
                            page.keyboard.press("Control+A")
                            page.keyboard.press("Backspace")
                            page.keyboard.type(self._bot_name, delay=30)
                            name_filled = True
                            self._log(f"Misafir adı yazıldı: {self._bot_name}")
                            self._safe_wait(page, 600)
                            break
                    except Exception:
                        continue

            self._ensure_mic_cam_muted(page)

            if self._click_by_text_regex(
                page,
                r"Katılma isteği|Hemen katıl|Ask to join|Join now",
                timeout=600,
            ):
                self._log("Toplantıya katılım isteği gönderildi, onay bekleniyor...")
                self._safe_wait(page, 1000)
                return

            self._safe_wait(page, 700)

        self._log("Ön-katılım adımı zaman aşımına uğradı.")

    def _admit_on_host_page(self, host_page) -> bool:
        if host_page is None or host_page.is_closed():
            return False
        try:
            if self._click_by_text_regex(
                host_page,
                r"^Tümünü kabul et$|^Kabul et$|^İzin ver$|^Admit all$|^Admit$",
                timeout=350,
            ):
                self._log("Ana pencerede bekleyen katılım isteği kabul edildi.")
                return True

            if self._click_by_text_regex(
                host_page,
                r"davetli bekliyor|kişi bekliyor|katılmak istiyor|Görüntüle|waiting|View",
                timeout=350,
            ):
                self._safe_wait(host_page, 700)
                if self._click_by_text_regex(
                    host_page,
                    r"Tümünü kabul et|Kabul et|İzin ver|Admit all|Admit",
                    timeout=800,
                ):
                    self._log("Recorder Bot bekleme listesinden kabul edildi.")
                    self._safe_wait(host_page, 400)
                    self._try_click_any(
                        host_page,
                        ["aside button[aria-label*='Kapat' i]", "aside button[aria-label*='Close' i]"],
                        timeout=600,
                    )
                    return True
        except Exception:
            pass
        return False

    def _wait_for_admission(self, rec_page, host_page=None, timeout_sec: int = 25) -> str:
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            if rec_page is None or rec_page.is_closed():
                return "closed"
            if self._is_inside_meeting(rec_page):
                return "joined"
            if self._is_rejected_screen(rec_page):
                return "rejected"

            self._admit_on_host_page(host_page)
            self._safe_wait(rec_page, 800)

        return "timeout"

    def _send_disclaimer_message(self, page) -> None:
        if page is None or page.is_closed():
            return
        try:
            if self._try_click_any(page, self._selectors("chat_panel_button"), timeout=1500):
                self._safe_wait(page, 600)
                for sel in self._selectors("chat_input"):
                    loc = page.locator(sel).first
                    if loc.is_visible(timeout=1200):
                        loc.fill(self._disclaimer_text)
                        loc.press("Enter")
                        self._safe_wait(page, 300)
                        break
                self._try_click_any(
                    page,
                    ["aside button[aria-label*='Kapat' i]", "aside button[aria-label*='Close' i]"],
                    timeout=1000,
                )
        except Exception:
            pass

    def _start_tab_media_recorder(self, page, lock_title: bool = True) -> None:
        global _ACTIVE_CHUNK_WRITER

        if page is None or page.is_closed():
            self._log("Kayıt başlatılamadı: hedef sekme kapalı.")
            return

        self._file_handle = open(self._raw_path, "wb")
        self._bytes_written = 0
        _ACTIVE_CHUNK_WRITER = self._write_chunk

        try:
            page.expose_function("__qd_write_chunk", _dispatch_chunk)
        except Exception:
            pass

        title_js = (
            f"""
            const TARGET = {RECORDER_TAB_TITLE!r};
            document.title = TARGET;
            const titleEl = document.querySelector('title');
            if (titleEl && !window.__qd_title_obs) {{
                window.__qd_title_obs = new MutationObserver(() => {{
                    if (document.title !== TARGET) document.title = TARGET;
                }});
                window.__qd_title_obs.observe(titleEl, {{ childList: true, characterData: true, subtree: true }});
            }}
            """
            if lock_title
            else ""
        )

        page.evaluate(
            f"""() => {{
                {title_js}

                window.__qd_cap_status = 'pending';
                window.__qd_cap_error = '';

                const oldBtn = document.getElementById('__qd_cap_btn');
                if (oldBtn) oldBtn.remove();

                const btn = document.createElement('button');
                btn.id = '__qd_cap_btn';
                btn.textContent = 'QD';
                btn.style.cssText = 'position:fixed;top:0;left:0;width:24px;height:24px;opacity:0.01;z-index:2147483647;';
                btn.addEventListener('click', async () => {{
                    try {{
                        const stream = await navigator.mediaDevices.getDisplayMedia({{
                            video: {{ frameRate: {{ ideal: 24, max: 30 }} }},
                            audio: true,
                            preferCurrentTab: true,
                            selfBrowserSurface: 'include',
                            surfaceSwitching: 'exclude',
                        }});

                        window.__qd_stream = stream;
                        window.__qd_write_chain = Promise.resolve();

                        const candidates = [
                            'video/webm;codecs=vp8,opus',
                            'video/webm;codecs=vp9,opus',
                            'video/webm',
                        ];
                        let mimeType = '';
                        for (const c of candidates) {{
                            if (MediaRecorder.isTypeSupported(c)) {{
                                mimeType = c;
                                break;
                            }}
                        }}

                        const opts = mimeType
                            ? {{ mimeType, videoBitsPerSecond: 1200000, audioBitsPerSecond: 96000 }}
                            : {{ videoBitsPerSecond: 1200000, audioBitsPerSecond: 96000 }};

                        const recorder = new MediaRecorder(stream, opts);
                        window.__qd_recorder = recorder;

                        recorder.ondataavailable = (ev) => {{
                            if (!ev.data || ev.data.size === 0) return;
                            const blob = ev.data;
                            window.__qd_write_chain = window.__qd_write_chain.then(() => new Promise((res) => {{
                                const reader = new FileReader();
                                reader.onloadend = async () => {{
                                    try {{
                                        const dataUrl = reader.result || '';
                                        const marker = ';base64,';
                                        const idx = dataUrl.indexOf(marker);
                                        if (idx !== -1) {{
                                            await window.__qd_write_chunk(dataUrl.slice(idx + marker.length));
                                        }}
                                    }} catch (e) {{}}
                                    res();
                                }};
                                reader.onerror = () => res();
                                reader.readAsDataURL(blob);
                            }}));
                        }};

                        window.__qd_stop_recording = async () => {{
                            try {{
                                if (window.__qd_recorder && window.__qd_recorder.state !== 'inactive') {{
                                    await new Promise((resolve) => {{
                                        window.__qd_recorder.onstop = () => resolve();
                                        window.__qd_recorder.stop();
                                    }});
                                }}
                                await new Promise((r) => setTimeout(r, 200));
                                if (window.__qd_write_chain) {{
                                    await window.__qd_write_chain;
                                }}
                                if (window.__qd_stream) {{
                                    window.__qd_stream.getTracks().forEach((t) => t.stop());
                                }}
                            }} catch (e) {{}}
                            return true;
                        }};

                        recorder.start(2000);
                        window.__qd_cap_status = 'started';
                    }} catch (err) {{
                        window.__qd_cap_error = (err && err.name ? err.name + ': ' : '') + (err && err.message ? err.message : String(err));
                        window.__qd_cap_status = 'error';
                    }} finally {{
                        btn.remove();
                    }}
                }});
                document.body.appendChild(btn);
            }}"""
        )
        self._safe_wait(page, 250)

        page.locator("#__qd_cap_btn").click(force=True, timeout=5000)

        deadline = time.monotonic() + 8.0
        status = "pending"
        while time.monotonic() < deadline:
            if page.is_closed():
                status = "error"
                break
            status = page.evaluate("() => window.__qd_cap_status || 'pending'")
            if status in ("started", "error"):
                break
            self._safe_wait(page, 300)

        if status == "started":
            self._is_recording = True
            mode_txt = "Ana Meet sekmesinden" if self._using_host_page else "Kayıt botu sekmesinden"
            self._log(f"{mode_txt} ses+görüntü kaydı başladı: {self._final_path.name}")
        else:
            err = ""
            if not page.is_closed():
                try:
                    err = page.evaluate(
                        "() => window.__qd_cap_error || 'Zaman aşımı (sekme yakalama izni beklenmiş olabilir)'"
                    )
                except Exception:
                    pass
            self._log(f"Sekme kaydı başlatılamadı: {err}")

    # ------------------------------------------------------------------
    # Güvenli Durdurma & MP4 Dönüşümü
    # ------------------------------------------------------------------
    def stop(self) -> Optional[Path]:
        global _ACTIVE_CHUNK_WRITER

        was_recording = self._is_recording
        self._is_recording = False

        if self._page is not None:
            try:
                if not self._page.is_closed():
                    self._page.evaluate(
                        "() => window.__qd_stop_recording ? window.__qd_stop_recording() : false"
                    )
                    self._safe_wait(self._page, 400)
            except Exception as exc:
                logger.debug("MediaRecorder durdurma uyarısı: %s", exc)

        _ACTIVE_CHUNK_WRITER = None

        if self._file_handle is not None:
            try:
                self._file_handle.flush()
                self._file_handle.close()
            except Exception:
                pass
            self._file_handle = None

        if not self._using_host_page:
            self._close_recorder_context()
        else:
            self._page = None

        if not was_recording or not self._raw_path or not self._raw_path.exists():
            return None

        if self._raw_path.stat().st_size < 1024:
            self._log("Kayıt dosyası çok küçük veya boş, siliniyor.")
            try:
                self._raw_path.unlink(missing_ok=True)
            except Exception:
                pass
            return None

        return self._finalize_to_mp4(self._raw_path, self._final_path)

    def _finalize_to_mp4(self, raw_webm: Path, target_mp4: Path) -> Path:
        ffmpeg = _find_ffmpeg()
        if not ffmpeg:
            fallback = target_mp4.with_suffix(".webm")
            try:
                raw_webm.rename(fallback)
            except Exception:
                fallback = raw_webm
            self._log(
                f"FFmpeg bulunamadığı için ham WebM kaydedildi ({fallback.name}). "
                "MP4 ve süre bilgisi için: pip install imageio-ffmpeg"
            )
            return fallback

        size_kb = max(1, raw_webm.stat().st_size // 1024)
        self._log(f"Kayıt MP4 formatına işleniyor ({size_kb} KB)...")
        creationflags = 0x08000000 if os.name == "nt" else 0

        cmd_mp4 = [
            ffmpeg,
            "-y",
            "-i",
            str(raw_webm),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(target_mp4),
        ]
        try:
            res = subprocess.run(
                cmd_mp4,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=creationflags,
                timeout=600,
            )
            if res.returncode == 0 and target_mp4.exists() and target_mp4.stat().st_size > 1024:
                raw_webm.unlink(missing_ok=True)
                self._log(f"Kayıt tamamlandı: {target_mp4.name}")
                return target_mp4
            err_tail = (res.stderr or b"").decode("utf-8", errors="ignore").strip().splitlines()
            if err_tail:
                self._log(f"FFmpeg MP4 uyarısı: {err_tail[-1][:180]}")
        except Exception as exc:
            self._log(f"MP4 dönüşüm hatası: {exc}")

        fixed_webm = target_mp4.with_suffix(".webm")
        try:
            res2 = subprocess.run(
                [ffmpeg, "-y", "-i", str(raw_webm), "-c", "copy", str(fixed_webm)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=creationflags,
                timeout=180,
            )
            if res2.returncode == 0 and fixed_webm.exists() and fixed_webm.stat().st_size > 1024:
                raw_webm.unlink(missing_ok=True)
                self._log(f"Kayıt (onarılı WebM) tamamlandı: {fixed_webm.name}")
                return fixed_webm
        except Exception:
            pass

        return raw_webm