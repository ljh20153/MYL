"""Small helpers shared by the launcher modules."""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import sys
from pathlib import Path

WINDOWS = os.name == "nt"
MACOS = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")


def setup_console() -> None:
    """Make Chinese output work on code pages such as cp936.

    A real console window on Windows writes through the wide-char API, so the
    default locale encoding is harmless there.  Redirected output (pipes, files)
    is not, and cp936 bytes would turn into mojibake, so force UTF-8 instead.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            is_tty = stream.isatty()
        except (AttributeError, ValueError):
            is_tty = False
        try:
            if is_tty:
                stream.reconfigure(errors="replace")
            else:
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def platform_info() -> tuple[str, str]:
    """Return (minecraft_os_name, minecraft_arch)."""
    if WINDOWS:
        os_name = "windows"
    elif MACOS:
        os_name = "osx"
    else:
        os_name = "linux"

    machine = platform.machine().lower()
    if machine in ("amd64", "x86_64", "x64"):
        arch = "x86_64"
    elif machine in ("arm64", "aarch64"):
        arch = "arm64"
    elif machine in ("x86", "i386", "i686"):
        arch = "x86"
    else:
        arch = machine or "x86_64"
    return os_name, arch


def os_version_string() -> str:
    return platform.release()


def md5_hex(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def human_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def human_speed(bytes_per_second: float) -> str:
    return human_size(bytes_per_second) + "/s"


def offline_uuid(name: str) -> str:
    """UUID used by the vanilla server for offline players (UUID v3)."""
    raw = md5_hex(("OfflinePlayer:" + name).encode("utf-8"))
    # version 3, variant RFC 4122
    return (
        f"{raw[0:8]}-{raw[8:12]}-3{raw[13:16]}-"
        f"{'89ab'[int(raw[16], 16) % 4]}{raw[17:20]}-{raw[20:32]}"
    )


def which_java() -> str | None:
    return shutil.which("java")


def quote_cmd(args: list[str]) -> str:
    """Format a command line for display on the current platform."""
    if not WINDOWS:
        import shlex

        return " ".join(shlex.quote(a) for a in args)

    def quote(arg: str) -> str:
        if arg == "":
            return '""'
        if any(ch in arg for ch in ' \t"&|<>^()'):
            return '"' + arg.replace('"', '\\"') + '"'
        return arg

    return " ".join(quote(a) for a in args)
