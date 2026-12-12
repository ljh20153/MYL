"""Version manifest handling: listing, resolution and inheritance merging."""

from __future__ import annotations

import copy
import time
from pathlib import Path

from . import net
from .config import Settings
from .util import ensure_dir, loading, quiet_to_silent

VERSION_MANIFEST_URL = "https://launchermeta.mojang.com/mc/game/version_manifest_v2.json"
MANIFEST_MAX_AGE = 3600  # seconds


class VersionError(Exception):
    pass


class VersionInfo:
    __slots__ = ("id", "type", "url", "release_time", "time", "sha1")

    def __init__(self, data: dict) -> None:
        self.id: str = data["id"]
        self.type: str = data.get("type", "release")
        self.url: str = data.get("url", "")
        self.release_time: str = data.get("releaseTime", "")
        self.time: str = data.get("time", "")
        self.sha1: str = data.get("sha1", "")

    def __repr__(self) -> str:
        return f"<VersionInfo {self.id}>"


class VersionManifest:
    def __init__(self, data: dict) -> None:
        self.latest: dict[str, str] = data.get("latest", {})
        self.versions: list[VersionInfo] = [VersionInfo(v) for v in data.get("versions", [])]
        self._by_id = {v.id: v for v in self.versions}

    # -- lookup --------------------------------------------------------
    def get(self, version_id: str) -> VersionInfo | None:
        return self._by_id.get(version_id)

    def resolve_id(self, spec: str) -> str:
        spec = spec.strip()
        low = spec.lower()
        if low in ("latest", "latest-release", "release", "newest"):
            target = self.latest.get("release")
            if not target:
                raise VersionError("无法确定最新正式版")
            return target
        if low in ("latest-snapshot", "snapshot"):
            target = self.latest.get("snapshot")
            if not target:
                raise VersionError("无法确定最新快照")
            return target
        if spec in self._by_id:
            return spec
        # Allow "1.20" to match "1.20.1"? No: be strict, but hint the user.
        raise VersionError(
            f"找不到版本 “{spec}”，请用 `list` 查看可用版本（如 1.0、1.12.2、1.21.4）"
        )

    def select(self, types: set[str] | None = None) -> list[VersionInfo]:
        if not types:
            return list(self.versions)
        return [v for v in self.versions if v.type in types]

    def releases(self) -> list[VersionInfo]:
        return self.select({"release"})


def _cache_path(settings: Settings) -> Path:
    return settings.cache_dir / "version_manifest_v2.json"


def load_manifest(
    settings: Settings,
    *,
    refresh: bool = False,
    offline: bool = False,
    quiet: bool = False,
) -> VersionManifest:
    path = _cache_path(settings)
    if path.exists() and not refresh:
        age = time.time() - path.stat().st_mtime
        if age < MANIFEST_MAX_AGE or offline:
            try:
                return VersionManifest(net.read_json(path))
            except (OSError, ValueError):
                pass
    if offline:
        raise VersionError("离线模式下没有可用的版本清单缓存，请先联网运行一次")

    with loading("获取版本清单", silent=quiet_to_silent(quiet)):
        data = net.fetch_json(VERSION_MANIFEST_URL, timeout=40)
    try:
        ensure_dir(path.parent)
        net.write_json(path, data)
    except OSError:
        pass
    return VersionManifest(data)


def _version_json_path(settings: Settings, version_id: str) -> Path:
    return settings.version_json(version_id)


def _download_version_json(
    settings: Settings,
    info: VersionInfo,
    *,
    refresh: bool = False,
    offline: bool = False,
    quiet: bool = False,
) -> dict:
    path = _version_json_path(settings, info.id)
    if path.exists() and not refresh:
        try:
            return net.read_json(path)
        except (OSError, ValueError):
            pass
    if offline:
        raise VersionError(f"离线模式下找不到 {info.id} 的版本 JSON，请先安装该版本")
    if not info.url:
        raise VersionError(f"{info.id} 没有提供版本 JSON 地址")
    with loading(f"获取 {info.id} 的版本信息", silent=quiet_to_silent(quiet)):
        data = net.fetch_json(info.url, timeout=40)
    ensure_dir(path.parent)
    net.write_json(path, data)
    return data


def resolve_version(
    settings: Settings,
    version_id: str,
    *,
    refresh: bool = False,
    offline: bool = False,
    manifest: VersionManifest | None = None,
    quiet: bool = False,
) -> dict:
    """Load a version JSON and flatten the ``inheritsFrom`` chain."""
    manifest = manifest or load_manifest(settings, refresh=refresh, offline=offline, quiet=quiet)
    info = manifest.get(version_id)
    if info is None:
        # Modded / local version, or not in the remote manifest.
        local = _version_json_path(settings, version_id)
        if not local.exists():
            raise VersionError(f"版本 {version_id} 既不在官方清单中，本地也没有对应 JSON")
        data = net.read_json(local)
    else:
        data = _download_version_json(
            settings, info, refresh=refresh, offline=offline, quiet=quiet
        )

    chain = [data]
    seen = {version_id}
    parent = data.get("inheritsFrom")
    while parent:
        if parent in seen:
            raise VersionError(f"版本继承出现循环: {parent}")
        seen.add(parent)
        parent_info = manifest.get(parent)
        if parent_info is None:
            parent_path = _version_json_path(settings, parent) if (settings.version_json(parent)).exists() else None
            if parent_path is None:
                raise VersionError(f"缺少父版本 {parent} 的 JSON，请先安装 {parent}")
            parent_data = net.read_json(parent_path)
        else:
            parent_data = _download_version_json(
                settings, parent_info, refresh=refresh, offline=offline, quiet=quiet
            )
        chain.append(parent_data)
        parent = parent_data.get("inheritsFrom")

    return merge_version_chain(chain)


def merge_version_chain(chain: list[dict]) -> dict:
    """Merge [child, parent, grandparent...] into one version description."""
    merged: dict = {}
    for idx, entry in enumerate(reversed(chain)):
        source = copy.deepcopy(entry)
        if idx == 0:
            merged = source
            merged["libraries"] = list(source.get("libraries", []))
            continue

        # Parent values fill in whatever the child did not override.
        for key, value in source.items():
            if key in ("libraries", "arguments", "downloads", "id", "inheritsFrom"):
                continue
            merged.setdefault(key, value)

        if "arguments" in source:
            args = merged.setdefault("arguments", {})
            merged_args: dict = {}
            for key in ("game", "jvm"):
                merged_args[key] = list(source.get("arguments", {}).get(key, [])) + list(args.get(key, []))
            args.update(merged_args)
        if "downloads" in source:
            downloads = dict(source["downloads"])
            downloads.update(merged.get("downloads", {}))
            merged["downloads"] = downloads

        # Deduplicate libraries by group:artifact[:version][:classifier]
        existing = {_lib_key(lib) for lib in merged.get("libraries", [])}
        for lib in source.get("libraries", []):
            if _lib_key(lib) not in existing:
                merged.setdefault("libraries", []).append(copy.deepcopy(lib))
                existing.add(_lib_key(lib))

    merged.pop("inheritsFrom", None)
    merged.setdefault("id", chain[0].get("id", ""))
    return merged


def _lib_key(lib: dict) -> str:
    return (lib.get("name") or "").lower()


# ---------------------------------------------------------------------------
# Assets
# ---------------------------------------------------------------------------

ASSET_OBJECT_URL = "https://resources.download.minecraft.net/{head}/{hash}"


class AssetIndex:
    def __init__(self, data: dict, *, index_id: str) -> None:
        self.id = data.get("id", index_id)
        self.virtual: bool = bool(data.get("virtual"))
        self.map_to_resources: bool = bool(data.get("map_to_resources"))
        self.objects: dict[str, dict] = data.get("objects", {})

    @property
    def needs_virtual(self) -> bool:
        return self.virtual or self.map_to_resources


def fetch_asset_index(
    settings: Settings,
    version: dict,
    *,
    refresh: bool = False,
    offline: bool = False,
    quiet: bool = False,
) -> AssetIndex:
    index_meta = version.get("assetIndex") or {}
    index_id = index_meta.get("id") or version.get("assets") or "legacy"
    path = settings.assets_dir / "indexes" / f"{index_id}.json"
    if path.exists() and not refresh:
        try:
            return AssetIndex(net.read_json(path), index_id=index_id)
        except (OSError, ValueError):
            pass
    if offline:
        raise VersionError(f"离线模式下找不到资源索引 {index_id}，请先安装该版本")
    url = index_meta.get("url")
    if not url:
        raise VersionError("版本 JSON 中没有 assetIndex 下载地址")
    with loading(f"获取资源索引 {index_id}", silent=quiet_to_silent(quiet)):
        data = net.fetch_json(url, timeout=60)
    ensure_dir(path.parent)
    net.write_json(path, data)
    return AssetIndex(data, index_id=index_id)


class LogConfig:
    """The ``logging.client`` block, in both its historical shapes."""

    def __init__(self, data: dict | None) -> None:
        data = data or {}
        raw_file = data.get("file")
        if isinstance(raw_file, dict):
            # 1.21.2+ : file is an object with id/sha1/size/url
            self.filename: str | None = raw_file.get("id") or None
            self.url: str | None = raw_file.get("url")
            self.sha1: str | None = raw_file.get("sha1")
        elif isinstance(raw_file, str):
            # older format: plain file name, argument carries ${path}
            self.filename = raw_file or None
            self.url = data.get("url")
            self.sha1 = data.get("sha1")
        else:
            self.filename = None
            self.url = None
            self.sha1 = None
        self.argument: str = data.get("argument") or "-Dlog4j.configurationFile=${path}"

    @property
    def exists(self) -> bool:
        return bool(self.filename and self.url)


def log_config(version: dict) -> LogConfig:
    return LogConfig((version.get("logging") or {}).get("client"))


def asset_object_path(settings: Settings, hash_: str) -> Path:    return settings.assets_dir / "objects" / hash_[:2] / hash_


def asset_url(hash_: str) -> str:
    return ASSET_OBJECT_URL.format(head=hash_[:2], hash=hash_)


def virtual_assets_dir(settings: Settings, index_id: str) -> Path:
    return settings.assets_dir / "virtual" / index_id
