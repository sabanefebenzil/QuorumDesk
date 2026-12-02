import logging
import os
import re
import shutil
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import List

APP_NAME = "QuorumDesk"
APP_VERSION = "2.1.0"
GITHUB_REPO = "sabanefebenzil/QuorumDesk"

_LOG_LOCK = threading.Lock()

_CACHE_SUBDIRS = (
    "Cache",
    "Code Cache",
    "GPUCache",
    "GrShaderCache",
    "GraphiteDawnCache",
    "ShaderCache",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
    "Service Worker/CacheStorage",
    "Service Worker/ScriptCache",
)


def _candidate_base_dirs() -> List[Path]:
    """Derlenmiş (.exe / _internal / _MEIPASS) ve geliştirme ortamı kök klasörlerini öncelik sırasıyla döndürür."""
    candidates: List[Path] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass))
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / "_internal")
        candidates.append(exe_dir)
    else:
        candidates.append(Path(__file__).resolve().parent.parent)

    unique: List[Path] = []
    seen = set()
    for p in candidates:
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def get_base_dir() -> Path:
    return _candidate_base_dirs()[0]


def get_bundle_dir() -> Path:
    return get_base_dir()


def get_resource_dir() -> Path:
    return get_base_dir()


def get_install_dir() -> Path:
    return get_base_dir()


def get_resource_path(*parts: str) -> Path:
    """Verilen alt yolu _MEIPASS, _internal, exe dizini veya proje kökünde sırayla arar."""
    candidates = _candidate_base_dirs()
    for base in candidates:
        target = base.joinpath(*parts)
        if target.exists():
            return target
    return candidates[0].joinpath(*parts)


def get_assets_dir() -> Path:
    return get_resource_path("assets")


def get_asset_path(filename: str) -> Path:
    return get_resource_path("assets", filename)


def get_icon_path() -> Path:
    for name in ("quorumdesk.ico", "icon.ico", "logo.ico", "quorumdesk.png", "logo.png"):
        path = get_asset_path(name)
        if path.exists():
            return path
    return get_asset_path("quorumdesk.ico")


def get_logo_path() -> Path:
    for name in ("quorumdesk.png", "logo.png", "quorumdesk.ico", "icon.ico"):
        path = get_asset_path(name)
        if path.exists():
            return path
    return get_icon_path()


def get_locales_dir() -> Path:
    return get_resource_path("locales")


def get_providers_dir() -> Path:
    return get_resource_path("providers")


def get_bundled_providers_dir() -> Path:
    return get_providers_dir()


def get_data_dir() -> Path:
    """Kullanıcı verileri (ayarlar, tarayıcı profilleri, günlükler) klasörünü döndürür."""
    if os.name == "nt":
        appdata_raw = os.environ.get("APPDATA", "").strip()
        local_raw = os.environ.get("LOCALAPPDATA", "").strip()
        roaming = (Path(appdata_raw) if appdata_raw else (Path.home() / "AppData" / "Roaming")) / APP_NAME
        local = (Path(local_raw) if local_raw else (Path.home() / "AppData" / "Local")) / APP_NAME

        def _has_entries(p: Path) -> bool:
            try:
                return p.is_dir() and any(p.iterdir())
            except OSError:
                return False

        if (roaming / "settings.json").exists():
            target = roaming
        elif (local / "settings.json").exists():
            target = local
        elif _has_entries(roaming):
            target = roaming
        elif _has_entries(local):
            target = local
        else:
            target = local
    else:
        target = Path.home() / ".local" / "share" / APP_NAME

    target.mkdir(parents=True, exist_ok=True)
    return target


def get_app_data_dir() -> Path:
    return get_data_dir()


def get_settings_path() -> Path:
    return get_data_dir() / "settings.json"


def get_config_path() -> Path:
    return get_settings_path()


def get_logs_dir() -> Path:
    path = get_data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_log_file() -> Path:
    return get_logs_dir() / "quorumdesk.log"


def get_log_path() -> Path:
    return get_log_file()


def setup_logging(level: int = logging.INFO) -> Path:
    """logs/quorumdesk.log dosyasını oluşturur ve tüm uygulama loglarını dosyaya + terminale bağlar."""
    log_file = get_log_file()
    app_logger = logging.getLogger(APP_NAME)
    app_logger.setLevel(level)
    app_logger.propagate = False

    with _LOG_LOCK:
        if not app_logger.handlers:
            formatter = logging.Formatter(
                "%(asctime)s [%(levelname)s] %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
            if sys.stderr is not None:
                stream_handler = logging.StreamHandler(sys.stderr)
                stream_handler.setFormatter(formatter)
                app_logger.addHandler(stream_handler)

            try:
                file_handler = RotatingFileHandler(
                    log_file,
                    maxBytes=2 * 1024 * 1024,
                    backupCount=3,
                    encoding="utf-8",
                )
                file_handler.setFormatter(formatter)
                app_logger.addHandler(file_handler)
            except Exception as exc:
                app_logger.warning("Günlük dosyası açılamadı (%s): %s", log_file, exc)

    return log_file


def get_profiles_dir() -> Path:
    path = get_data_dir() / "profiles"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_profile_dir(name: str = "main") -> Path:
    raw_name = Path((name or "main").strip() or "main").name
    safe_name = re.sub(r'[<>:"/\\|?*]+', "_", raw_name).strip(". ") or "main"
    path = get_profiles_dir() / safe_name
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_screenshots_dir() -> Path:
    path = get_data_dir() / "screenshots"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_user_providers_dir() -> Path:
    path = get_data_dir() / "providers"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_user_locales_dir() -> Path:
    path = get_data_dir() / "locales"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_recordings_dir() -> Path:
    docs = Path.home() / "Documents" / f"{APP_NAME} Recordings"
    try:
        docs.mkdir(parents=True, exist_ok=True)
        return docs
    except Exception:
        fallback = get_data_dir() / "recordings"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def get_default_recordings_dir() -> Path:
    return get_recordings_dir()


def cleanup_browser_caches() -> int:
    """Oturum çerezlerine dokunmadan tarayıcı önbellek klasörlerini temizler."""
    profiles_root = get_profiles_dir()
    cleaned = 0
    app_logger = logging.getLogger(APP_NAME)

    try:
        profile_dirs = list(profiles_root.iterdir())
    except OSError as exc:
        app_logger.debug("Profil klasörleri listelenemedi (%s): %s", profiles_root, exc)
        return 0

    for profile_dir in profile_dirs:
        if not profile_dir.is_dir():
            continue

        roots_to_scan = [profile_dir]
        default_dir = profile_dir / "Default"
        if default_dir.is_dir():
            roots_to_scan.append(default_dir)

        for root in roots_to_scan:
            for rel in _CACHE_SUBDIRS:
                target = root / rel
                if target.is_dir():
                    try:
                        shutil.rmtree(target)
                        cleaned += 1
                    except Exception as exc:
                        app_logger.debug("Önbellek temizlenemedi (%s): %s", target, exc)

    return cleaned