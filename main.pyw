import ctypes
import logging
import os
import sys
import threading

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from core.paths import APP_NAME, APP_VERSION, get_data_dir, setup_logging
from core.system import SingleInstanceLock
from ui.app import QuorumDeskWindow


def _bring_existing_window_to_front() -> None:
    """Zaten açık olan QuorumDesk penceresini bularak öne getirir."""
    if os.name != "nt":
        return
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        prefix = f"{APP_NAME} v".lower()
        found_hwnd = None

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _enum_cb(hwnd, _lparam):
            nonlocal found_hwnd
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if buf.value.lower().startswith(prefix):
                    found_hwnd = hwnd
                    return False
            return True

        user32.EnumWindows(_enum_cb, 0)
        if found_hwnd:
            SW_RESTORE = 9
            user32.ShowWindow(found_hwnd, SW_RESTORE)
            user32.SetForegroundWindow(found_hwnd)
    except Exception:
        pass


def _install_exception_hooks(logger: logging.Logger) -> None:
    """console=False / pythonw.exe altında yakalanmayan hataları quorumdesk.log'a yazar."""
    def _sys_hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.critical("Yakalanmayan ana thread hatası", exc_info=(exc_type, exc_value, exc_tb))

    def _thread_hook(args):
        if issubclass(args.exc_type, SystemExit):
            return
        logger.critical(
            "Yakalanmayan thread hatası (%s)",
            getattr(args.thread, "name", "unknown"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook


def main() -> None:
    log_file = setup_logging()
    logger = logging.getLogger(APP_NAME)
    _install_exception_hooks(logger)

    instance_lock = SingleInstanceLock()
    if not instance_lock.acquire():
        logger.warning("%s zaten çalışıyor; ikinci örnek kapatılıyor.", APP_NAME)
        _bring_existing_window_to_front()
        sys.exit(0)

    logger.info("%s v%s başlatıldı (veri: %s, log: %s)", APP_NAME, APP_VERSION, get_data_dir(), log_file)

    try:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )

        app = QApplication(sys.argv)
        app.setApplicationName(APP_NAME)
        app.setApplicationVersion(APP_VERSION)

        autostart_arg = "--autostart" in sys.argv
        window = QuorumDeskWindow(autostart_arg=autostart_arg)
        window.show()

        sys.exit(app.exec())
    finally:
        instance_lock.release()


if __name__ == "__main__":
    main()