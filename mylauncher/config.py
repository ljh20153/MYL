"""Configuration handling (user level config file + resolved settings)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .util import ensure_dir

DEFAULT_MEMORY = "2G"

# Portable default: <folder containing the launcher>/ .minecraft
PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = PROJECT_DIR / ".minecraft"

# Where settings live.  The user profile is preferred so a portable folder can
# be moved around, but some environments (sandboxes, locked-down accounts)
# cannot write there, so fall back to a file next to the launcher.
_USER_CONFIG = Path(
    os.environ.get("MYL_CONFIG")
    or Path(os.environ.get("APPDATA", Path.home())) / "MYL" / "config.json"
)
LOCAL_CONFIG = PROJECT_DIR / "myl.config.json"
CONFIG_PATH = _USER_CONFIG

_VALID_MIRRORS = ("official", "bmclapi")


def _config_candidates() -> list[Path]:
    if os.environ.get("MYL_CONFIG"):
        return [_USER_CONFIG]
    return [_USER_CONFIG, LOCAL_CONFIG]


def _resolve_config_path(*, for_write: bool = False) -> Path:
    """Pick a usable config path, preferring one that already has content."""
    candidates = _config_candidates()
    for path in candidates:
        if path.exists():
            return path
    if not for_write:
        return candidates[0]
    for path in candidates:
        try:
            ensure_dir(path.parent)
        except OSError:
            continue
        return path
    return candidates[-1]


class ConfigError(Exception):
    pass


def load_raw() -> dict:
    path = _resolve_config_path()
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_raw(data: dict) -> None:
    path = _resolve_config_path(for_write=True)
    try:
        ensure_dir(path.parent)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError as exc:
        raise ConfigError(f"无法写入配置文件 {path}：{exc}") from exc


class Settings:
    """Effective settings after applying CLI > environment > config > default."""

    def __init__(
        self,
        root: Path,
        *,
        java: str | None = None,
        memory: str = DEFAULT_MEMORY,
        mirror: str = "official",
        username: str = "Steve",
        java_download: bool = True,
        workers: int = 8,
        isolation: bool = True,
    ) -> None:
        self.root = root
        self.java = java
        self.memory = memory
        self.mirror = mirror
        self.username = username
        self.java_download = java_download
        self.workers = workers
        self.isolation = isolation

    # -- paths ---------------------------------------------------------
    @property
    def versions_dir(self) -> Path:
        return self.root / "versions"

    @property
    def libraries_dir(self) -> Path:
        return self.root / "libraries"

    @property
    def assets_dir(self) -> Path:
        return self.root / "assets"

    @property
    def runtime_dir(self) -> Path:
        return self.root / "runtime"

    @property
    def cache_dir(self) -> Path:
        return self.root / "cache"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    def version_dir(self, version_id: str) -> Path:
        return self.versions_dir / version_id

    def version_jar(self, version_id: str) -> Path:
        return self.version_dir(version_id) / f"{version_id}.jar"

    def version_json(self, version_id: str) -> Path:
        return self.version_dir(version_id) / f"{version_id}.json"

    def natives_dir(self, version_id: str) -> Path:
        return self.version_dir(version_id) / "natives"

    def game_dir(self, version_id: str) -> Path:
        """Working directory handed to the game.

        With version isolation on, each version gets its own folder holding
        ``saves`` / ``options.txt`` / ``mods`` / ``screenshots``.  With it off,
        every version shares ``<root>`` like the official launcher does by
        default.
        """
        if self.isolation:
            return self.version_dir(version_id)
        return self.root

    def describe(self) -> str:
        return (
            f"游戏目录 : {self.root}\n"
            f"版本隔离 : {'开启（每个版本独立存档/设置）' if self.isolation else '关闭（所有版本共用）'}\n"
            f"Java     : {self.java or '自动选择'}\n"
            f"内存     : {self.memory}\n"
            f"下载源   : {self.mirror}\n"
            f"玩家名   : {self.username}"
        )


def resolve_settings(args) -> Settings:
    """Build Settings from argparse namespace (every field may be None)."""
    raw = load_raw()

    root_arg = getattr(args, "dir", None)
    if root_arg:
        root = Path(root_arg).expanduser()
    elif os.environ.get("MYL_HOME"):
        root = Path(os.environ["MYL_HOME"]).expanduser()
    elif raw.get("root"):
        root = Path(raw["root"]).expanduser()
    else:
        root = DEFAULT_ROOT
    try:
        root = root.resolve()
    except OSError:
        root = Path(os.path.abspath(root))

    mirror = getattr(args, "mirror", None) or raw.get("mirror") or "official"
    if mirror not in _VALID_MIRRORS:
        raise ConfigError(f"未知下载源: {mirror}（可用: {', '.join(_VALID_MIRRORS)}）")

    workers = getattr(args, "workers", None) or int(raw.get("workers", 8) or 8)
    workers = max(1, min(32, workers))

    no_isolation = getattr(args, "no_isolation", False)
    if no_isolation:
        isolation = False
    elif getattr(args, "isolation", False):
        isolation = True
    else:
        isolation = bool(raw.get("isolation", True))

    settings = Settings(
        root=root,
        java=getattr(args, "java", None) or raw.get("java") or None,
        memory=getattr(args, "memory", None) or raw.get("memory") or DEFAULT_MEMORY,
        mirror=mirror,
        username=getattr(args, "username", None) or raw.get("username") or "Steve",
        java_download=not getattr(args, "no_java_download", False),
        workers=workers,
        isolation=isolation,
    )
    return settings


def update_config(changes: dict) -> None:
    raw = load_raw()
    for key, value in changes.items():
        if value is None:
            raw.pop(key, None)
        else:
            raw[key] = value
    save_raw(raw)
