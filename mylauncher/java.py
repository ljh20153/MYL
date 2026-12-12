"""Java discovery and Mojang runtime provisioning."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from . import net
from .util import ensure_dir, loading, platform_info, quiet_to_enabled, quiet_to_silent

RUNTIME_ALL_URL = "https://launchermeta.mojang.com/v1/products/java-runtime/2ec0cc96c44e5a76b9c8b7c39df7210883d12871/all.json"

# Major version -> Mojang runtime component.  Used when the version JSON has
# no javaVersion block (very old versions) or when the requested component is
# unavailable for this platform.
COMPONENT_BY_MAJOR = {
    8: "jre-legacy",
    16: "java-runtime-alpha",
    17: "java-runtime-beta",
    21: "java-runtime-delta",
    25: "java-runtime-epsilon",
}

OS_KEYS = {
    ("windows", "x86_64"): "windows-x64",
    ("windows", "x86"): "windows-x86",
    ("windows", "arm64"): "windows-arm64",
    ("linux", "x86_64"): "linux",
    ("linux", "x86"): "linux-i386",
    ("osx", "x86_64"): "mac-os",
    ("osx", "arm64"): "mac-os-arm64",
}


class JavaError(Exception):
    pass


def detect_major(java_path: Path | str) -> int | None:
    """Return the feature version (8, 17, 21...) of a java executable."""
    exe = str(java_path)
    try:
        proc = subprocess.run(
            [exe, "-version"],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    text = (proc.stderr or "") + (proc.stdout or "")
    match = re.search(r'version "([^"]+)"', text)
    if not match:
        return None
    version = match.group(1)
    if version.startswith("1."):
        try:
            return int(version.split(".")[1])
        except (IndexError, ValueError):
            return None
    try:
        return int(re.match(r"(\d+)", version).group(1))  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        return None


def java_exe_in(home: Path) -> Path | None:
    candidates = [
        home / "bin" / "java.exe",
        home / "bin" / "java",
        home / "jre" / "bin" / "java.exe",
        home / "jre" / "bin" / "java",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def managed_runtimes(runtime_dir: Path) -> list[tuple[int, Path, Path]]:
    """List (major, java_executable, home) for runtimes downloaded by MYL."""
    found: list[tuple[int, Path, Path]] = []
    if not runtime_dir.exists():
        return found
    for component_dir in sorted(runtime_dir.iterdir()):
        if not component_dir.is_dir():
            continue
        for home in sorted(component_dir.iterdir(), key=lambda p: p.name, reverse=True):
            if not home.is_dir():
                continue
            exe = java_exe_in(home)
            if not exe:
                continue
            major = detect_major(exe)
            if major:
                found.append((major, exe, home))
    return found


def pick_managed(runtime_dir: Path, major: int) -> Path | None:
    for found_major, exe, _home in managed_runtimes(runtime_dir):
        if found_major == major:
            return exe
    return None


def find_system_java(major: int) -> Path | None:
    """Search PATH / JAVA_HOME / Program Files for a java of exactly `major`."""
    candidates: list[Path] = []
    from shutil import which

    found = which("java")
    if found:
        candidates.append(Path(found))
    if os.environ.get("JAVA_HOME"):
        exe = java_exe_in(Path(os.environ["JAVA_HOME"]))
        if exe:
            candidates.append(exe)

    search_roots = []
    if os.name == "nt":
        for base in (
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        ):
            if base:
                search_roots.extend([
                    Path(base) / "Java",
                    Path(base) / "Eclipse Adoptium",
                    Path(base) / "Microsoft",
                    Path(base) / "Programs" / "Eclipse Adoptium",
                ])
    else:
        search_roots.extend([Path("/usr/lib/jvm"), Path("/Library/Java/JavaVirtualMachines")])

    for root in search_roots:
        if not isinstance(root, Path) or not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            exe = java_exe_in(entry) or None
            if exe is None and entry.is_dir():
                exe = java_exe_in(entry / "Contents" / "Home")
            if exe:
                candidates.append(exe)

    for candidate in candidates:
        try:
            if not candidate.exists():
                continue
            if detect_major(candidate) == major:
                return candidate
        except OSError:
            continue
    return None


def runtime_platform_key() -> str:
    os_name, arch = platform_info()
    return OS_KEYS.get((os_name, arch), f"{os_name}-{arch}")


def _runtime_manifest_url(component: str, *, refresh: bool, offline: bool, cache_dir: Path) -> tuple[str, str]:
    cache = cache_dir / "java_runtime_all.json"
    if cache.exists() and not refresh:
        try:
            all_data = net.read_json(cache)
        except (OSError, ValueError):
            all_data = None
    else:
        if offline:
            raise JavaError("离线模式下没有 Java 运行时清单缓存，请指定 --java 或联网重试")
        all_data = net.fetch_json(RUNTIME_ALL_URL, timeout=40)
        try:
            ensure_dir(cache.parent)
            net.write_json(cache, all_data)
        except OSError:
            pass
    if not all_data:
        raise JavaError("无法读取 Java 运行时清单")

    key = runtime_platform_key()
    platform_data = all_data.get(key)
    if not platform_data:
        raise JavaError(f"官方没有为 {key} 提供 Java 运行时，请用 --java 指定本机 Java")
    entries = platform_data.get(component)
    if not entries:
        raise JavaError(f"官方没有为 {key} 提供 {component}，请用 --java 指定本机 Java")
    entry = entries[0]
    return entry["manifest"]["url"], entry["version"]["name"]


def install_runtime(
    settings,
    component: str,
    *,
    refresh: bool = False,
    offline: bool = False,
    enabled: bool = True,
    quiet: bool = False,
) -> Path:
    """Download a Mojang Java runtime and return its home directory."""
    if not enabled:
        raise JavaError("已禁用自动下载 Java，请用 --java 指定 Java 路径")

    home = settings.runtime_dir / component
    # Already installed?
    if home.exists():
        for candidate in sorted(home.iterdir(), key=lambda p: p.name, reverse=True):
            exe = java_exe_in(candidate)
            if exe and detect_major(exe):
                return candidate

    with loading(f"获取 Java {component} 运行时清单", silent=quiet_to_silent(quiet)):
        manifest_url, version_name = _runtime_manifest_url(
            component, refresh=refresh, offline=offline, cache_dir=settings.cache_dir
        )
    target = home / version_name
    if java_exe_in(target):
        return target

    with loading(f"获取 Java {component} 文件列表", silent=quiet_to_silent(quiet)):
        man = net.fetch_json(manifest_url, timeout=60)
    files: dict[str, dict] = man.get("files", {})
    tasks = []
    for rel_path, meta in files.items():
        if meta.get("type") != "file":
            continue
        raw = meta.get("downloads", {}).get("raw")
        if not raw:
            continue
        tasks.append((raw["url"], target / rel_path, raw.get("sha1"), raw.get("size")))

    if not tasks:
        raise JavaError(f"{component} 运行时清单为空")

    net.download_many(
        tasks, label=f"下载 {component}", enabled=quiet_to_enabled(quiet), workers=settings.workers
    )
    exe = java_exe_in(target)
    if not exe:
        raise JavaError(f"Java 运行时下载完成但找不到可执行文件: {target}")
    return target


def resolve_java(
    settings,
    required_major: int,
    component: str | None,
    *,
    refresh: bool = False,
    offline: bool = False,
    quiet: bool = False,
) -> Path:
    """Pick a suitable Java: explicit -> managed runtime -> system -> download."""
    if settings.java:
        explicit = Path(settings.java).expanduser()
        if explicit.is_dir():
            exe = java_exe_in(explicit)
            if not exe:
                raise JavaError(f"目录里没有 java 可执行文件: {explicit}")
            explicit = exe
        if not explicit.exists():
            raise JavaError(f"找不到指定的 Java: {explicit}")
        return explicit

    with loading(f"查找可用的 Java {required_major}", silent=quiet_to_silent(quiet)):
        managed = pick_managed(settings.runtime_dir, required_major)
        if managed:
            return managed

        # Scanning Program Files runs ``java -version`` per candidate, which is
        # the slowest thing the launcher does without downloading anything.
        system = find_system_java(required_major)
    if system:
        return system

    component = component or COMPONENT_BY_MAJOR.get(required_major)
    if not component:
        raise JavaError(
            f"需要 Java {required_major}，本机没找到，且不知道对应的官方运行时；请用 --java 指定"
        )
    home = install_runtime(
        settings,
        component,
        refresh=refresh,
        offline=offline,
        enabled=settings.java_download,
        quiet=quiet,
    )
    exe = java_exe_in(home)
    if not exe:
        raise JavaError(f"Java 运行时目录不完整: {home}")
    return exe
