import ctypes
import logging
import os
import subprocess
import threading
import time
from ctypes import wintypes
from typing import Optional, Tuple

from core.paths import APP_NAME

logger = logging.getLogger(APP_NAME)

WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
ENDSESSION_LOGOFF = 0x80000000
CTRL_LOGOFF_EVENT = 5
CTRL_SHUTDOWN_EVENT = 6

_CTRL_HANDLER_TYPE = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
_ACTIVE_CTRL_HANDLER = None
_GUARD_LOCK = threading.Lock()
_SHUTDOWN_IN_PROGRESS = False
_SHUTDOWN_CANCELLED = threading.Event()


def extract_win32_message_info(message) -> Optional[Tuple[int, int, int]]:
    """PySide6 nativeEvent içindeki Win32 MSG yapısından (message, wParam, lParam) döndürür."""
    if os.name != "nt":
        return None
    try:
        msg = wintypes.MSG.from_address(int(message))
        return int(msg.message), int(msg.wParam), int(msg.lParam)
    except Exception:
        return None


def extract_win32_message_id(message) -> Optional[int]:
    """PySide6 nativeEvent içindeki Win32 MSG yapısından mesaj kodunu okur."""
    info = extract_win32_message_info(message)
    return info[0] if info is not None else None


def notify_windows_endsession(wparam: int, lparam: int = 0) -> None:
    """Kullanıcı Windows kapatma ekranında 'İptal'e basarsa (WM_ENDSESSION wParam=0) bekleyen kapatmayı iptal eder."""
    if wparam == 0:
        _SHUTDOWN_CANCELLED.set()
        logger.info("Windows oturum kapatma iptal edildi (WM_ENDSESSION wParam=0).")


def _run_graceful_shutdown_sequence(
    hwnd: Optional[int],
    engine,
    on_log=None,
    is_logoff: bool = False,
) -> None:
    global _SHUTDOWN_IN_PROGRESS
    with _GUARD_LOCK:
        if _SHUTDOWN_IN_PROGRESS:
            return
        _SHUTDOWN_IN_PROGRESS = True
        _SHUTDOWN_CANCELLED.clear()

    msg = "Windows kapatma sinyali algılandı; kayıt durdurulup toplantı sonlandırılıyor..."
    logger.info(msg)
    if on_log:
        try:
            on_log(msg)
        except Exception:
            pass

    cancelled = False
    try:
        if engine is not None and getattr(engine, "is_running", False):
            engine.stop_for_os_shutdown()
            deadline = time.monotonic() + 120.0
            while getattr(engine, "is_running", False) and time.monotonic() < deadline:
                if _SHUTDOWN_CANCELLED.is_set():
                    cancelled = True
                    break
                time.sleep(0.25)
        if _SHUTDOWN_CANCELLED.is_set():
            cancelled = True
    except Exception as exc:
        logger.error("Kapanış temizliği sırasında hata: %s", exc)
    finally:
        if os.name == "nt" and hwnd:
            try:
                ctypes.windll.user32.ShutdownBlockReasonDestroy(wintypes.HWND(hwnd))
            except Exception:
                pass

    if cancelled:
        with _GUARD_LOCK:
            _SHUTDOWN_IN_PROGRESS = False
        logger.info("Kapanış kullanıcı tarafından iptal edildi; sistem kapatma tetiklenmedi.")
        return

    try:
        logging.shutdown()
    except Exception:
        pass

    if os.name == "nt" and not is_logoff:
        try:
            subprocess.Popen(
                ["shutdown", "/s", "/t", "1"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            pass
    os._exit(0)


def handle_windows_shutdown(
    hwnd: Optional[int],
    engine,
    on_log=None,
    lparam: int = 0,
) -> bool:
    """
    Aktif toplantı varsa Windows kapanışını geçici olarak bekletir,
    kaydı durdurup toplantıyı herkes için sonlandırır ve ardından PC'yi kapatır.
    """
    if os.name != "nt" or engine is None or not getattr(engine, "is_running", False):
        return False

    with _GUARD_LOCK:
        if _SHUTDOWN_IN_PROGRESS:
            return True

    if hwnd:
        try:
            ctypes.windll.user32.ShutdownBlockReasonCreate(
                wintypes.HWND(hwnd),
                "QuorumDesk toplantı kaydını durduruyor ve toplantıyı sonlandırıyor...",
            )
        except Exception:
            pass

    is_logoff = bool(lparam & ENDSESSION_LOGOFF)
    threading.Thread(
        target=_run_graceful_shutdown_sequence,
        args=(hwnd, engine, on_log, is_logoff),
        daemon=True,
    ).start()
    return True


def install_console_shutdown_handler(engine, on_log=None) -> None:
    """Konsol / oturum kapatma sinyalleri için yedek Win32 dinleyici."""
    global _ACTIVE_CTRL_HANDLER
    if os.name != "nt":
        return

    with _GUARD_LOCK:
        if _ACTIVE_CTRL_HANDLER is not None:
            try:
                ctypes.windll.kernel32.SetConsoleCtrlHandler(_ACTIVE_CTRL_HANDLER, False)
            except Exception:
                pass
            _ACTIVE_CTRL_HANDLER = None

        def _handler(ctrl_type):
            if ctrl_type in (CTRL_SHUTDOWN_EVENT, CTRL_LOGOFF_EVENT):
                if engine is not None and getattr(engine, "is_running", False):
                    _run_graceful_shutdown_sequence(
                        None,
                        engine,
                        on_log,
                        is_logoff=(ctrl_type == CTRL_LOGOFF_EVENT),
                    )
                    return True
            return False

        new_handler = _CTRL_HANDLER_TYPE(_handler)
        try:
            if ctypes.windll.kernel32.SetConsoleCtrlHandler(new_handler, True):
                _ACTIVE_CTRL_HANDLER = new_handler
        except Exception:
            pass