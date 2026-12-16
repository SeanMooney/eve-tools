import os
import sys
from pathlib import Path


def _xdg_dir(variable: str, default: str) -> Path:
    value = Path(os.environ.get(variable, ""))
    base = value if value.is_absolute() else Path.home() / default
    return base / "eve-tools"


def _windows_dir(variable: str, default: str) -> Path:
    value = Path(os.environ.get(variable, ""))
    base = value if value.is_absolute() else Path.home() / "AppData" / default
    return base / "eve-tools"


def config_dir() -> Path:
    override = os.environ.get("EVE_TOOLS_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        return _windows_dir("APPDATA", "Roaming")
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "eve-tools"
    return _xdg_dir("XDG_CONFIG_HOME", ".config")


def state_dir() -> Path:
    if sys.platform == "win32":
        return _windows_dir("LOCALAPPDATA", "Local") / "State"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "eve-tools"
    return _xdg_dir("XDG_STATE_HOME", ".local/state")


def cache_dir() -> Path:
    if sys.platform == "win32":
        return _windows_dir("LOCALAPPDATA", "Local") / "Cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "eve-tools"
    return _xdg_dir("XDG_CACHE_HOME", ".cache")


def private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        path.chmod(0o700)
