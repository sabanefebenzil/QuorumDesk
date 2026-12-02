import ctypes
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional, Tuple

import requests

from core.paths import APP_NAME, APP_VERSION, GITHUB_REPO

logger = logging.getLogger(APP_NAME)

# Windows Sabitleri
_ERROR_ACCESS_DENIED = 5
_ERROR_ALREADY_EXISTS = 183
_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001
_ES_DISPLAY_REQUIRED = 0x00000002


def _get_kernel32():
    return ctypes.WinDLL("kernel32", use_last_error=True)


class SingleInstanceLock:
    """Uygulamanın aynı anda yalnızca tek kopya çalışmasını garanti eder (Windows Mutex)."""

    def __init__(self, mutex_name: str = "Global\\QuorumDesk_SingleInstance_Mutex") -> None:
        self._mutex_name = mutex_name
        self._handle = None

    def acquire(self) -> bool:
        if os.name != "nt":
            return True
        if self._handle:
            return True

        kernel32 = _get_kernel32()
        names_to_try = [self._mutex_name]
        if self._mutex_name.startswith("Global\\"):
            names_to_try.append("Local\\" + self._mutex_name[len("Global\\"):])

        for candidate_name in names_to_try:
            ctypes.set_last_error(0)
            handle = kernel32.CreateMutexW(None, False, candidate_name)
            last_error = ctypes.get_last_error()
            if not handle:
                if last_error == _ERROR_ACCESS_DENIED:
                    continue
                return False
            if last_error == _ERROR_ALREADY_EXISTS:
                kernel32.CloseHandle(handle)
                return False
            self._handle = handle
            return True
        return False

    def release(self) -> None:
        if os.name == "nt" and self._handle:
            try:
                _get_kernel32().CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None


def prevent_sleep(active: bool) -> None:
    """Toplantı aktifken Windows'un ekranı kapatmasını ve uykuya geçmesini engeller (Caffeine)."""
    if os.name != "nt":
        return
    try:
        flags = (
            _ES_CONTINUOUS | _ES_SYSTEM_REQUIRED | _ES_DISPLAY_REQUIRED
            if active
            else _ES_CONTINUOUS
        )
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception as exc:
        logger.warning("Uyku engelleyici ayarlanamadı: %s", exc)


def is_internet_available(timeout: float = 3.0) -> bool:
    for host, port in (("1.1.1.1", 443), ("8.8.8.8", 53)):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def wait_for_internet(
    max_wait_sec: int = 120,
    stop_event: Optional[threading.Event] = None,
    on_tick=None,
) -> bool:
    """Windows açılışında Wi-Fi gelene kadar bekler."""
    deadline = time.monotonic() + max_wait_sec
    while time.monotonic() < deadline:
        if stop_event and stop_event.is_set():
            return False
        if is_internet_available():
            return True
        if on_tick:
            try:
                on_tick()
            except Exception:
                pass
        if stop_event is not None:
            if stop_event.wait(3.0):
                return False
        else:
            time.sleep(3.0)
    return False


def set_windows_startup(enabled: bool) -> bool:
    """Uygulamayı Windows başlangıcına ekler veya kaldırır (HKCU)."""
    if os.name != "nt":
        return False
    try:
        import winreg

        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                if getattr(sys, "frozen", False):
                    cmd = f'"{sys.executable}" --autostart'
                else:
                    exe = Path(sys.executable)
                    pythonw = exe.with_name("pythonw.exe")
                    runner = str(pythonw if pythonw.exists() else exe)
                    script = Path(__file__).resolve().parent.parent / "main.pyw"
                    cmd = f'"{runner}" "{script}" --autostart'
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception as exc:
        logger.error("Windows başlangıç kaydı güncellenemedi: %s", exc)
        return False


def shutdown_pc(delay_sec: int = 10) -> None:
    """Bilgisayarı güvenli biçimde kapatır."""
    if os.name == "nt":
        safe_delay = max(0, int(delay_sec))
        try:
            subprocess.run(
                ["shutdown", "/s", "/t", str(safe_delay), "/f"],
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:
            logger.error("Bilgisayar kapatma komutu çalıştırılamadı: %s", exc)


def open_folder(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception as exc:
        logger.warning("Klasör açılamadı (%s): %s", path, exc)


def _parse_version(v: str) -> Tuple[int, ...]:
    cleaned = v.strip().lstrip("vV").split("-", 1)[0].split("+", 1)[0]
    parts = []
    for p in cleaned.split("."):
        try:
            parts.append(int("".join(ch for ch in p if ch.isdigit()) or "0"))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def check_github_update(
    current_version: str = APP_VERSION, repo: str = GITHUB_REPO
) -> Optional[Tuple[str, str]]:
    """
    GitHub Releases üzerinden yeni sürüm kontrolü yapar.
    Yeni sürüm varsa (yeni_surum, indirme_url) döndürür, yoksa None.
    """
    try:
        url = f"https://api.github.com/repos/{repo}/releases/latest"
        resp = requests.get(url, timeout=6, headers={"Accept": "application/vnd.github+json"})
        if resp.status_code != 200:
            return None
        data = resp.json()
        latest_tag = data.get("tag_name", "")
        html_url = data.get("html_url", f"https://github.com/{repo}/releases/latest")
        if latest_tag and _parse_version(latest_tag) > _parse_version(current_version):
            return latest_tag, html_url
    except Exception as exc:
        logger.debug("GitHub sürüm kontrolü hatası: %s", exc)
    return None