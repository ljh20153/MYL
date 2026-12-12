"""HTTP helpers: JSON fetching with cache, resumable file downloads."""

from __future__ import annotations

import json
import os
import random
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Iterable

from .util import ensure_dir, human_size

USER_AGENT = "MYL/1.0 (Minecraft launcher; +https://example.invalid/myl)"

# Progress bars and any other one-line widget share this lock, because the
# download pool runs in worker threads while a spinner may be animating.
line_lock = threading.RLock()

# Hosts that can be swapped for a Chinese mirror.
MIRROR_HOSTS = (
    "launchermeta.mojang.com",
    "piston-meta.mojang.com",
    "piston-data.mojang.com",
    "libraries.minecraft.net",
    "resources.download.minecraft.net",
    "launcher.mojang.com",
    "client-api.minecraft.net",
    "sessionserver.mojang.com",
    "api.minecraftservices.com",
    "api.mojang.com",
)

MIRRORS = {
    "bmclapi": {
        "launchermeta.mojang.com": "bmclapi2.bangbang93.com",
        "piston-meta.mojang.com": "bmclapi2.bangbang93.com",
        "piston-data.mojang.com": "bmclapi2.bangbang93.com",
        "launcher.mojang.com": "bmclapi2.bangbang93.com",
        "libraries.minecraft.net": "bmclapi2.bangbang93.com/maven",
        "resources.download.minecraft.net": "bmclapi2.bangbang93.com/assets",
    },
}

_active_mirror: dict[str, str] = {}


def set_mirror(name: str | None) -> None:
    """Select a download mirror; None or 'official' restores Mojang URLs."""
    global _active_mirror
    if not name or name.lower() in ("official", "mojang", "none", "off"):
        _active_mirror = {}
        return
    key = name.lower()
    if key not in MIRRORS:
        raise ValueError(f"未知镜像: {name}（可用: official, {', '.join(MIRRORS)}）")
    _active_mirror = dict(MIRRORS[key])


def active_mirror_name() -> str:
    return "bmclapi" if _active_mirror else "official"


def mirror_url(url: str) -> str:
    """Rewrite a Mojang URL to the active mirror, keeping the path."""
    if not _active_mirror:
        return url
    for host, replacement in _active_mirror.items():
        prefix = f"https://{host}/"
        if url.startswith(prefix):
            return f"https://{replacement}/" + url[len(prefix):]
    return url


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi  # type: ignore

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass
    # Windows/Python builds occasionally ship without a usable CA store.
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


SSL_CONTEXT = _ssl_context()


class HttpError(Exception):
    def __init__(self, url: str, status: int | None, detail: str = "") -> None:
        self.url = url
        self.status = status
        message = f"HTTP {status}" if status else "网络错误"
        if detail:
            message += f": {detail}"
        super().__init__(f"{message} ({url})")


def request(url: str, *, timeout: float = 30.0, headers: dict | None = None):
    hdrs = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(mirror_url(url), headers=hdrs)
    return urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT)


def fetch_bytes(url: str, *, timeout: float = 30.0, retries: int = 3) -> bytes:
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            with request(url, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            last_error = HttpError(url, exc.code, exc.reason)
            if 400 <= exc.code < 500:
                break
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
            last_error = exc
        time.sleep(min(8.0, 0.8 * (2 ** attempt)) + random.random() * 0.3)
    assert last_error is not None
    raise last_error


def fetch_text(url: str, *, timeout: float = 30.0, retries: int = 3) -> str:
    return fetch_bytes(url, timeout=timeout, retries=retries).decode("utf-8-sig")


def fetch_json(url: str, *, timeout: float = 30.0, retries: int = 3):
    return json.loads(fetch_text(url, timeout=timeout, retries=retries))


def read_json(path: Path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: Path, data) -> None:
    ensure_dir(path.parent)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


class Progress:
    """A single-line progress display that also works without a terminal.

    A batch is dominated by a few large files: the client jar alone can take a
    minute on a slow link, and libraries are similar.  If the bar only moved
    when a whole file finished, the terminal would look hung for a minute at a
    time, so bytes are reported as they stream in and a heartbeat redraws the
    line every half second even when nothing arrives.
    """

    def __init__(self, label: str = "", *, enabled: bool | None = None) -> None:
        self.label = label
        self.enabled = sys.stdout.isatty() if enabled is None else enabled
        self.total = 0
        self.done = 0
        self.files_done = 0
        self.files_total = 0
        self._current = ""
        self._last_draw = 0.0
        self._last_pct = -1
        self._lock = threading.Lock()
        self._started = time.monotonic()
        self._speed = 0.0
        self._speed_mark = (self._started, 0)
        self._stop = threading.Event()
        self._heartbeat: threading.Thread | None = None
        self._finished = False

    # -- lifecycle ------------------------------------------------------
    def start(self) -> None:
        if self._heartbeat is not None or self._finished:
            return
        if self.enabled:
            self._heartbeat = threading.Thread(target=self._beat, daemon=True)
            self._heartbeat.start()
        elif self.label:
            print(f"{self.label} ...", flush=True)

    def _beat(self) -> None:
        while not self._stop.wait(0.5):
            with self._lock:
                self._draw_locked(self._pct())

    def _pct(self) -> int:
        return self.done * 100 // self.total if self.total > 0 else 0

    def set_current(self, name: str) -> None:
        with self._lock:
            self._current = name

    def add_total(self, amount: int) -> None:
        with self._lock:
            self.total += max(0, amount)

    def advance(self, amount: int, *, force: bool = False) -> None:
        with self._lock:
            self.done += max(0, amount)
            now = time.monotonic()
            if not force and now - self._last_draw < 0.2:
                return
            self._last_draw = now
            self._last_pct = self._pct()
            self._draw_locked(self._last_pct)

    def _update_speed(self) -> None:
        now = time.monotonic()
        mark_at, mark_bytes = self._speed_mark
        span = now - mark_at
        if span >= 0.5:
            instant = (self.done - mark_bytes) / span
            # Smooth the estimate; a single slow chunk should not make it jump.
            self._speed = instant if self._speed <= 0 else self._speed * 0.6 + instant * 0.4
            self._speed_mark = (now, self.done)

    def _line(self, pct: int) -> str:
        bar_len = 20
        filled = int(bar_len * self.done / self.total) if self.total > 0 else 0
        bar = "#" * filled + "-" * (bar_len - filled)
        parts = [f"{self.label}", f"[{bar}]", f"{pct:3d}%"]
        if self.files_total:
            parts.append(f"{self.files_done}/{self.files_total}")
        if self._speed > 0:
            parts.append(human_size(int(self._speed)) + "/s")
        if self.total > 0:
            parts.append(f"{human_size(self.done)}/{human_size(self.total)}")
        return " ".join(p for p in parts if p)

    def _draw_locked(self, pct: int) -> None:
        self._update_speed()
        if self.enabled:
            if self.total <= 0 and not self.files_total:
                return
            line = self._line(pct)
            with line_lock:
                sys.stdout.write("\r" + line[:78].ljust(78) + "\r")
                sys.stdout.flush()
        elif pct != getattr(self, "_printed_pct", -10) and pct % 10 == 0:
            self._printed_pct = pct
            print(f"{self.label} {pct}%", flush=True)

    def file_done(self, amount: int) -> None:
        with self._lock:
            self.files_done += 1
            self.done += max(0, amount)
            self._last_pct = self._pct()
            self._draw_locked(self._last_pct)

    def finish(self) -> None:
        self._stop.set()
        if self._heartbeat is not None:
            self._heartbeat.join(timeout=1.5)
            self._heartbeat = None
        with self._lock:
            if self._finished:
                return
            self._finished = True
            if self.enabled:
                self._draw_locked(100)
                with line_lock:
                    sys.stdout.write("\n")
                    sys.stdout.flush()


def download_file(
    url: str,
    dest: Path,
    *,
    sha1: str | None = None,
    size: int | None = None,
    progress: Progress | None = None,
    retries: int = 3,
    timeout: float = 30.0,
) -> None:
    """Download to dest, resuming a partial .part file when possible."""
    from .util import sha1_file

    ensure_dir(dest.parent)
    if dest.exists():
        if sha1 and dest.stat().st_size == (size or dest.stat().st_size):
            try:
                if sha1_file(dest) == sha1:
                    if progress:
                        progress.advance(size or dest.stat().st_size)
                    return
            except OSError:
                pass
        elif not sha1:
            if progress and size:
                progress.advance(size)
            return

    part = dest.with_name(dest.name + ".part")
    last_error: Exception | None = None
    reported = 0
    for attempt in range(retries):
        resume_from = part.stat().st_size if part.exists() else 0
        if size is not None and resume_from >= size:
            resume_from = 0
            part.unlink(missing_ok=True)
        headers = {}
        if resume_from:
            headers["Range"] = f"bytes={resume_from}-"
        try:
            with request(url, timeout=timeout, headers=headers) as resp:
                if resume_from and getattr(resp, "status", 200) != 206:
                    resume_from = 0
                    part.unlink(missing_ok=True)
                if progress is not None:
                    progress.set_current(dest.name)
                    # Bytes already on disk still belong to this file's share.
                    if resume_from and reported < resume_from:
                        progress.advance(resume_from - reported, force=True)
                        reported = resume_from
                mode = "ab" if resume_from else "wb"
                with open(part, mode) as fh:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        if progress is not None:
                            progress.advance(len(chunk))
                            reported += len(chunk)
            break
        except urllib.error.HTTPError as exc:
            last_error = HttpError(url, exc.code, exc.reason)
            if exc.code == 416:
                part.unlink(missing_ok=True)
            if 400 <= exc.code < 500 and exc.code not in (408, 429):
                raise last_error
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
            last_error = exc
        if attempt + 1 < retries:
            time.sleep(min(8.0, 0.8 * (2 ** attempt)) + random.random() * 0.3)
    else:
        assert last_error is not None
        raise last_error

    if size is not None and part.stat().st_size != size and sha1:
        # Some CDNs ignore Range; a size mismatch means a restart is needed.
        part.unlink(missing_ok=True)
        raise HttpError(url, None, f"下载大小不符 (期望 {size}, 实际 {part.stat().st_size if part.exists() else 0})")
    if sha1:
        actual = sha1_file(part)
        if actual != sha1:
            part.unlink(missing_ok=True)
            raise HttpError(url, None, f"SHA1 校验失败 (期望 {sha1}, 实际 {actual})")
    os.replace(part, dest)


def download_many(
    tasks: Iterable[tuple[str, Path, str | None, int | None]],
    *,
    label: str = "下载",
    enabled: bool | None = None,
    retries: int = 3,
    workers: int = 8,
) -> int:
    """Download a batch of (url, dest, sha1, size) concurrently.

    Small files dominate Minecraft installs (the asset index alone holds a few
    thousand entries), so a thread pool matters far more than per-file speed.
    """
    items = list(tasks)
    if not items:
        return 0

    progress = Progress(label, enabled=enabled)
    progress.add_total(sum(size for _, _, _, size in items if size))
    progress.files_total = len(items)
    completed = 0
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker(item: tuple[str, Path, str | None, int | None]) -> None:
        nonlocal completed
        url, dest, sha1, size = item
        try:
            download_file(
                url,
                dest,
                sha1=sha1,
                size=size,
                progress=progress,
                retries=retries,
            )
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            with lock:
                errors.append(exc)
            return
        with lock:
            completed += 1
        # Called outside ``lock``: Progress has its own lock, and nesting the
        # two in different orders is asking for a deadlock.
        progress.file_done(0)

    pool_size = max(1, min(workers, 32, len(items)))
    try:
        progress.start()
        with ThreadPoolExecutor(max_workers=pool_size) as pool:
            list(pool.map(worker, items))
    finally:
        progress.finish()

    if errors:
        raise errors[0]
    return len(items)
