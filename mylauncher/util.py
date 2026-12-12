"""Small helpers shared by the launcher modules."""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import sys
import threading
import time
from pathlib import Path

WINDOWS = os.name == "nt"
MACOS = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")

# Shared by the spinner and the download bar so they cannot overwrite each
# other's line when both are alive.
line_lock = threading.RLock()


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


# ---------------------------------------------------------------------------
# "loading" indicator
# ---------------------------------------------------------------------------

_SPINNER_FRAMES = "|/-\\"


def _stream_supports(stream, text: str) -> bool:
    encoding = getattr(stream, "encoding", None)
    if not encoding:
        return True
    try:
        text.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


class Loading:
    """A one-line spin indicator for steps that take a while but print nothing.

    Fetching a manifest, probing for Java or hashing thousands of files can
    hold the terminal for several seconds.  Without any feedback that looks
    like a hang, so every such step wraps itself in this context manager.

    A spinner is only drawn on a real terminal; redirected output would end up
    full of animation frames, so there the result line is printed once.
    """

    def __init__(
        self,
        message: str,
        *,
        enabled: bool | None = None,
        silent: bool = False,
        stream=None,
    ) -> None:
        self.message = message
        self.stream = stream or sys.stdout
        self.silent = bool(silent)
        if enabled is None:
            try:
                enabled = self.stream.isatty()
            except (AttributeError, ValueError):
                enabled = False
        self.enabled = bool(enabled) and not self.silent
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at = 0.0
        self._finished = False
        # A cp936 console cannot encode ✔/✘; fall back to ASCII marks there.
        self._ok = "✔" if _stream_supports(self.stream, "✔") else "OK"
        self._bad = "✘" if _stream_supports(self.stream, "✘") else "XX"

    # -- context manager ------------------------------------------------
    def __enter__(self) -> "Loading":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.stop(failed=exc is not None)
        return False

    # -- control --------------------------------------------------------
    def start(self) -> None:
        if self._finished:
            return
        self._started_at = time.monotonic()
        if self.enabled:
            self._thread = threading.Thread(target=self._spin, daemon=True)
            self._thread.start()
        # Without a terminal there is nothing to animate and nobody to wait on,
        # so stay silent here and print a single result line in stop().

    def _spin(self) -> None:
        index = 0
        while not self._stop.wait(0.1):
            frame = _SPINNER_FRAMES[index % len(_SPINNER_FRAMES)]
            index += 1
            elapsed = time.monotonic() - self._started_at
            self._write(f"\r{self.message} ... {frame} {elapsed:4.1f}s")

    def _write(self, text: str, *, end: str = "") -> None:
        # Any one-line widget (progress bar, spinner) owns the cursor line.
        with line_lock:
            try:
                self.stream.write(text + end)
                self.stream.flush()
            except (ValueError, OSError):
                pass

    def stop(self, *, failed: bool = False) -> None:
        if self._finished:
            return
        self._finished = True
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        if self.silent:
            return
        elapsed = time.monotonic() - self._started_at if self._started_at else 0.0
        mark = self._bad if failed else self._ok
        if self.enabled:
            # Overwrite the spinner line, leaving just the result.
            self._write("\r" + " " * 78 + "\r")
            self._write(f"{mark} {self.message}（{elapsed:.1f}s）", end="\n")
        else:
            self._write(f"{mark} {self.message}（{elapsed:.1f}s）", end="\n")

    def update(self, message: str) -> None:
        """Change the text shown mid-flight (e.g. a new phase of the work)."""
        self.message = message


def loading(message: str, *, enabled: bool | None = None, silent: bool = False) -> Loading:
    return Loading(message, enabled=enabled, silent=silent)


def quiet_to_enabled(quiet: bool) -> bool | None:
    """Map a --quiet flag onto Loading's tri-state ``enabled``.

    ``False`` would force the spinner on even when output is redirected, so a
    non-quiet run must pass ``None`` and let Loading decide from ``isatty``.
    """
    return False if quiet else None


def quiet_to_silent(quiet: bool) -> bool:
    """A --quiet step prints nothing at all, not even a result line."""
    return bool(quiet)


def quiet_to_enabled(quiet: bool) -> bool | None:
    """Map a --quiet flag onto a widget's tri-state ``enabled``.

    ``True`` would force animation even when output is redirected, so a
    non-quiet run passes ``None`` and lets the widget decide from ``isatty``.
    """
    return False if quiet else None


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
