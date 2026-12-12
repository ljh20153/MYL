"""Download everything a Minecraft version needs to run."""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

from . import net, versions
from .config import Settings
from .rules import RuleContext, rule_allowed
from .util import (
    ensure_dir,
    human_size,
    loading,
    os_version_string,
    platform_info,
    quiet_to_enabled,
    quiet_to_silent,
)

# Never needed at runtime; skipping them keeps the natives folder clean.
_NATIVE_EXCLUDE_PREFIXES = ("META-INF/",)
_NATIVE_SUFFIXES = (".dll", ".so", ".dylib", ".jnilib")

_LIBRARY_BASE = "https://libraries.minecraft.net/"


class InstallError(Exception):
    pass


class InstallReport:
    def __init__(self) -> None:
        self.files = 0
        self.bytes = 0
        self.natives = 0
        self.assets = 0

    def summary(self) -> str:
        return (
            f"下载 {self.files} 个文件（{human_size(self.bytes)}），"
            f"解压本地库 {self.natives} 个，资源文件 {self.assets} 个"
        )


def rule_context() -> RuleContext:
    os_name, arch = platform_info()
    return RuleContext(
        os_name,
        arch,
        os_version_string(),
        features={"is_demo_user": False, "has_custom_resolution": False, "has_quick_plays_support": False},
    )


def _library_path_and_url(lib: dict) -> tuple[Path | None, str | None, str | None, int | None]:
    """Resolve (relative path, url, sha1, size) for a library's main artifact.

    Legacy libraries that only ship natives (``lwjgl-platform``, ``jinput
    platform``) have no artifact and must not be put on the classpath.
    """
    downloads = lib.get("downloads") or {}
    artifact = downloads.get("artifact") or {}
    if artifact.get("path") and artifact.get("url"):
        return (
            Path(artifact["path"]),
            artifact["url"],
            artifact.get("sha1"),
            artifact.get("size"),
        )

    if lib.get("natives") or downloads.get("classifiers"):
        return None, None, None, None

    name = lib.get("name", "")
    parts = name.split(":")
    if len(parts) < 3:
        return None, None, None, None
    group, artifact_id, version = parts[0], parts[1], parts[2]
    classifier = parts[3] if len(parts) > 3 else None
    filename = f"{artifact_id}-{version}" + (f"-{classifier}" if classifier else "") + ".jar"
    rel = "/".join(group.split(".")) + f"/{artifact_id}/{version}/{filename}"
    return Path(rel), _LIBRARY_BASE + rel, None, None


def _classifier_meta(lib: dict) -> tuple[Path, str, str | None, int | None] | None:
    """Legacy natives: ``natives`` map + ``downloads.classifiers``."""
    classifiers = (lib.get("downloads") or {}).get("classifiers") or {}
    natives_map = lib.get("natives") or {}
    if not classifiers or not natives_map:
        return None

    os_name, arch = platform_info()
    key = natives_map.get(os_name)
    if not key:
        return None
    key = key.replace("${arch}", "64" if arch == "x86_64" else "32")
    meta = classifiers.get(key) or {}
    if not (meta.get("path") and meta.get("url")):
        return None
    return Path(meta["path"]), meta["url"], meta.get("sha1"), meta.get("size")


def _modern_native_matches(name: str) -> bool:
    """Filter ``…:natives-windows``-style entries down to this CPU architecture.

    Mojang emits entries for x86, x86_64 and arm64 that all carry the same
    ``os`` rule, so the classifier itself is the only architecture hint.
    """
    _os_name, arch = platform_info()
    suffix = name.split(":natives-", 1)[1].lower()
    if suffix.endswith("-arm64"):
        return arch == "arm64"
    if suffix.endswith("-x86"):
        return arch == "x86"
    if suffix.endswith("-windows") or suffix.endswith("-linux") or suffix.endswith("-macos"):
        return arch in ("x86_64", "arm64")
    return True


def plan_libraries(
    version: dict, ctx: RuleContext
) -> tuple[list[Path], list[tuple[str, Path, str | None, int | None]], list[tuple[Path, tuple[str, ...]]]]:
    """Return (classpath entries, download tasks, native jars) for this OS.

    ``native jars`` pairs each archive with the prefixes that must not be
    extracted (``extract.exclude`` from the version JSON).
    """
    classpath: list[Path] = []
    tasks: list[tuple[str, Path, str | None, int | None]] = []
    native_jars: list[tuple[Path, tuple[str, ...]]] = []
    seen: set[Path] = set()
    seen_natives: set[Path] = set()

    def add_native(rel: Path, extract: dict | None) -> None:
        if rel in seen_natives:
            return
        seen_natives.add(rel)
        exclude = tuple((extract or {}).get("exclude") or _NATIVE_EXCLUDE_PREFIXES)
        native_jars.append((rel, exclude))

    for lib in version.get("libraries", []):
        if not rule_allowed(lib.get("rules"), ctx):
            continue

        rel, url, sha1, size = _library_path_and_url(lib)
        name = lib.get("name", "")
        extract = (lib.get("downloads") or {}).get("extract") or lib.get("extract")

        if rel and url:
            # 1.19+ ships natives as ordinary jars whose name ends in
            # ``:natives-windows``; LWJGL extracts them at runtime, so they
            # belong on the classpath.  Older versions use a ``natives`` map
            # and expect the binaries pre-extracted into the natives folder.
            if ":natives-" in name and not _modern_native_matches(name):
                continue
            classpath.append(rel)
            if rel not in seen:
                seen.add(rel)
                tasks.append((url, rel, sha1, size))

        legacy = _classifier_meta(lib)
        if legacy:
            rel_c, url_c, sha1_c, size_c = legacy
            add_native(rel_c, extract)
            if rel_c not in seen:
                seen.add(rel_c)
                tasks.append((url_c, rel_c, sha1_c, size_c))

    return classpath, tasks, native_jars


def extract_natives(jars: list[tuple[Path, tuple[str, ...]]], dest: Path) -> int:
    """Extract native binaries into ``dest`` with a flat layout."""
    ensure_dir(dest)
    count = 0
    for jar, excludes in jars:
        if not jar.exists():
            continue
        try:
            with zipfile.ZipFile(jar) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    name = info.filename
                    if any(name.startswith(prefix) for prefix in excludes):
                        continue
                    if not name.lower().endswith(_NATIVE_SUFFIXES):
                        continue
                    target = dest / Path(name).name
                    with zf.open(info) as src, open(target, "wb") as out:
                        shutil.copyfileobj(src, out)
                    count += 1
        except (zipfile.BadZipFile, OSError):
            continue
    return count


def plan_assets(settings: Settings, index: versions.AssetIndex) -> list[tuple[str, Path, str | None, int | None]]:
    tasks: list[tuple[str, Path, str | None, int | None]] = []
    for obj in index.objects.values():
        hash_ = obj.get("hash")
        if not hash_:
            continue
        dest = versions.asset_object_path(settings, hash_)
        if dest.exists():
            continue
        tasks.append((versions.asset_url(hash_), dest, hash_, obj.get("size")))
    return tasks


def build_virtual_assets(settings: Settings, index: versions.AssetIndex) -> int:
    """Create the legacy ``resources``/``virtual`` layout that old versions expect."""
    if not index.needs_virtual:
        return 0
    base = (settings.root / "resources") if index.map_to_resources else versions.virtual_assets_dir(settings, index.id)
    created = 0
    for name, obj in index.objects.items():
        hash_ = obj.get("hash")
        if not hash_:
            continue
        src = versions.asset_object_path(settings, hash_)
        if not src.exists():
            continue
        target = base / name
        if target.exists():
            continue
        ensure_dir(target.parent)
        try:
            shutil.copy2(src, target)
            created += 1
        except OSError:
            pass
    return created


def install_version(
    settings: Settings,
    version: dict,
    *,
    quiet: bool = False,
    skip_assets: bool = False,
    refresh_natives: bool = True,
) -> InstallReport:
    """Download client jar, libraries, natives, logging config and assets."""
    report = InstallReport()
    version_id = version["id"]
    ctx = rule_context()
    ensure_dir(settings.version_dir(version_id))

    # --- client jar ---------------------------------------------------
    client = (version.get("downloads") or {}).get("client")
    jar_path = settings.version_jar(version_id)
    if client and client.get("url"):
        if not (jar_path.exists() and jar_path.stat().st_size == client.get("size", -1)):
            net.download_many(
                [(client["url"], jar_path, client.get("sha1"), client.get("size"))],
                label=f"{version_id} 客户端",
                enabled=quiet_to_enabled(quiet),
            )
            report.files += 1
            report.bytes += client.get("size", 0) or 0
    elif not jar_path.exists():
        raise InstallError(f"{version_id} 没有客户端下载地址，本地也没有 {version_id}.jar")

    # --- libraries ----------------------------------------------------
    classpath_rel, lib_tasks, native_rel = plan_libraries(version, ctx)
    pending = []
    for url, rel, sha1, size in lib_tasks:
        dest = settings.libraries_dir / rel
        if dest.exists():
            continue
        pending.append((url, dest, sha1, size))
    if pending:
        net.download_many(
            pending, label=f"{version_id} 依赖库", enabled=quiet_to_enabled(quiet), workers=settings.workers
        )
        report.files += len(pending)
        report.bytes += sum(size or 0 for _, _, _, size in pending)

    # --- natives ------------------------------------------------------
    natives_dir = settings.natives_dir(version_id)
    native_jars = [(settings.libraries_dir / rel, excludes) for rel, excludes in native_rel]
    present = [(jar, excludes) for jar, excludes in native_jars if jar.exists()]
    if present:
        with loading("解压本地库（natives）", silent=quiet_to_silent(quiet)):
            if refresh_natives and natives_dir.exists():
                try:
                    shutil.rmtree(natives_dir)
                except OSError:
                    pass
            report.natives = extract_natives(present, natives_dir)

    # --- log4j config -------------------------------------------------
    log_cfg = versions.log_config(version)
    if log_cfg.exists:
        path = settings.assets_dir / "log_configs" / log_cfg.filename  # type: ignore[operator]
        if not path.exists():
            net.download_many(
                [(log_cfg.url, path, log_cfg.sha1, None)],
                label="日志配置",
                enabled=quiet_to_enabled(quiet),
            )

    # --- assets -------------------------------------------------------
    if not skip_assets:
        index = versions.fetch_asset_index(settings, version, quiet=quiet)
        tasks = plan_assets(settings, index)
        if tasks:
            net.download_many(
                tasks, label=f"{version_id} 资源文件", enabled=quiet_to_enabled(quiet), workers=settings.workers
            )
            report.files += len(tasks)
            report.bytes += sum(size or 0 for _, _, _, size in tasks)
        report.assets = len(index.objects)
        with loading("整理老版本资源目录", silent=quiet_to_silent(quiet)):
            build_virtual_assets(settings, index)

    return report
