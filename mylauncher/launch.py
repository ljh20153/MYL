"""Build the JVM command line and start the game."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

from . import APP_NAME, __version__, install, net, versions
from .config import Settings
from .rules import RuleContext, rule_allowed
from .util import ensure_dir, loading, offline_uuid, platform_info, quote_cmd, quiet_to_silent


class LaunchError(Exception):
    pass


def _substitute(token: str, mapping: dict[str, str]) -> str:
    for key, value in mapping.items():
        token = token.replace("${" + key + "}", value)
    return token


def _expand_argument_list(entries: list, ctx: RuleContext) -> list[str]:
    """Flatten modern ``arguments`` entries into plain strings."""
    result: list[str] = []
    for entry in entries or []:
        if isinstance(entry, str):
            result.append(entry)
        elif isinstance(entry, dict):
            if rule_allowed(entry.get("rules"), ctx):
                value = entry.get("value")
                if isinstance(value, list):
                    result.extend(str(v) for v in value)
                elif value is not None:
                    result.append(str(value))
    return result


def _split_legacy_arguments(raw: str) -> list[str]:
    """``minecraftArguments`` is a single space separated string."""
    try:
        return shlex.split(raw)
    except ValueError:
        return raw.split()


def build_command(
    settings: Settings,
    version: dict,
    java_exe: Path,
    *,
    username: str | None = None,
    extra_game_args: list[str] | None = None,
    width: int | None = None,
    height: int | None = None,
    demo: bool = False,
) -> tuple[list[str], dict[str, str]]:
    """Return (command line, placeholder map) for this version."""
    version_id = version["id"]
    ctx = install.rule_context()
    if demo:
        ctx.features["is_demo_user"] = True
    if width and height:
        ctx.features["has_custom_resolution"] = True

    player = username or settings.username
    uuid = offline_uuid(player)
    token = "0"
    game_dir = settings.game_dir(version_id)

    classpath_rel, _tasks, _natives = install.plan_libraries(version, ctx)
    classpath = [settings.libraries_dir / rel for rel in classpath_rel]
    classpath.append(settings.version_jar(version_id))

    index_meta = version.get("assetIndex") or {}
    index_id = index_meta.get("id") or version.get("assets") or "legacy"
    assets_root = settings.assets_dir
    game_assets = assets_root
    # Legacy versions read assets from a flattened directory instead of the
    # hashed object store.
    index = _safe_index(settings, index_id)
    if index is not None and index.needs_virtual:
        game_assets = (
            settings.root / "resources"
            if index.map_to_resources
            else versions.virtual_assets_dir(settings, index.id)
        )

    natives_dir = settings.natives_dir(version_id)
    ensure_dir(natives_dir)
    # 1.19+ points several -D flags at sub-folders of the natives directory;
    # LWJGL/Netty/JNA abort if those folders are missing.
    for sub in ("java", "jna", "lwjgl", "netty"):
        ensure_dir(natives_dir / sub)

    mapping = {
        "auth_player_name": player,
        "auth_uuid": uuid,
        "auth_access_token": token,
        "auth_session": token,
        "auth_xuid": "0",
        "clientid": "0",
        "user_type": "msa",
        "user_properties": "{}",
        "version_name": version_id,
        "version_type": version.get("type", "release"),
        "game_directory": str(game_dir),
        "assets_root": str(assets_root),
        "assets_index_name": index_id,
        "game_assets": str(game_assets),
        "natives_directory": str(natives_dir),
        "launcher_name": APP_NAME,
        "launcher_version": __version__,
        "classpath": os.pathsep.join(str(p) for p in classpath),
        "classpath_separator": os.pathsep,
        "library_directory": str(settings.libraries_dir),
    }

    jvm_args: list[str] = []
    if "arguments" in version:
        jvm_args = [
            _substitute(a, mapping)
            for a in _expand_argument_list(version["arguments"].get("jvm", []), ctx)
        ]
    memory = settings.memory or "2G"
    if not memory.upper().startswith("-X"):
        memory = f"-Xmx{memory}"
    jvm_args = [memory] + jvm_args

    joined = " ".join(jvm_args)
    # Pre-1.6 JSONs have no arguments.jvm block, so the classpath has to be
    # added here; without it Java reports "could not find main class".
    if "-cp" not in jvm_args and "-classpath" not in jvm_args:
        jvm_args.extend(["-cp", mapping["classpath"]])
    if "java.library.path" not in joined:
        jvm_args.append(f"-Djava.library.path={natives_dir}")
    if "minecraft.launcher.brand" not in joined:
        jvm_args.append(f"-Dminecraft.launcher.brand={APP_NAME}")
    if "minecraft.launcher.version" not in joined:
        jvm_args.append(f"-Dminecraft.launcher.version={mapping['launcher_version']}")
    # Log4j config: modern versions already put the -D flag into arguments.jvm,
    # but the file still has to exist on disk, so honour both shapes.
    log_cfg = versions.log_config(version)
    if log_cfg.exists:
        log_path = settings.assets_dir / "log_configs" / log_cfg.filename  # type: ignore[operator]
        if log_path.exists() and "log4j.configurationFile" not in joined:
            jvm_args.append(_substitute(log_cfg.argument, {"path": str(log_path)}))

    if version.get("minecraftArguments"):
        game_args = [
            _substitute(a, mapping)
            for a in _split_legacy_arguments(version["minecraftArguments"])
        ]
    else:
        game_args = [
            _substitute(a, mapping)
            for a in _expand_argument_list(version["arguments"].get("game", []), ctx)
        ]
    if width and height:
        game_args.extend(["--width", str(width), "--height", str(height)])
    if demo:
        game_args.append("--demo")
    if extra_game_args:
        game_args.extend(extra_game_args)

    main_class = version.get("mainClass")
    if not main_class:
        raise LaunchError("版本 JSON 缺少 mainClass，无法启动")

    argv = [str(java_exe)] + jvm_args + [main_class] + game_args
    return argv, mapping


def _safe_index(settings: Settings, index_id: str):
    """Load a cached asset index without any network access."""
    path = settings.assets_dir / "indexes" / f"{index_id}.json"
    if not path.exists():
        return None
    try:
        return versions.AssetIndex(net.read_json(path), index_id=index_id)
    except (OSError, ValueError):
        return None


def launch(
    settings: Settings,
    version: dict,
    java_exe: Path,
    *,
    username: str | None = None,
    extra_game_args: list[str] | None = None,
    width: int | None = None,
    height: int | None = None,
    demo: bool = False,
    dry_run: bool = False,
    wait: bool = False,
    quiet: bool = False,
) -> int:
    argv, _mapping = build_command(
        settings,
        version,
        java_exe,
        username=username,
        extra_game_args=extra_game_args,
        width=width,
        height=height,
        demo=demo,
    )

    if dry_run:
        print(quote_cmd(argv))
        return 0

    game_dir = settings.game_dir(version["id"])
    ensure_dir(game_dir)
    ensure_dir(settings.logs_dir)
    print(f"启动 {version['id']} ...")
    print(f"  游戏目录: {game_dir}")
    print("  " + quote_cmd(argv[:6]) + " ...")

    # Keep the game's own output in a file so a crash can be diagnosed later;
    # the launcher's own console stays readable.
    stamp = time.strftime("%Y%m%d-%H%M%S")
    log_path = settings.logs_dir / f"{version['id']}-{stamp}.log"
    try:
        log_fh = open(log_path, "w", encoding="utf-8", errors="replace")
    except OSError:
        log_fh = None
    try:
        with loading("启动 Java 进程", silent=quiet_to_silent(quiet)):
            proc = subprocess.Popen(
                argv,
                cwd=str(game_dir),
                stdout=log_fh or None,
                stderr=subprocess.STDOUT if log_fh else None,
            )
    except OSError as exc:
        if log_fh:
            log_fh.close()
        raise LaunchError(f"无法启动 Java: {exc}") from exc
    finally:
        if log_fh:
            log_fh.close()

    if not wait:
        print(f"已在后台启动（PID {proc.pid}）")
        print(f"  日志: {log_path}")
        return proc.pid
    try:
        code = proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        return 130
    print(f"游戏退出，代码 {code}（日志: {log_path}）")
    if code != 0:
        _print_log_tail(log_path)
    return code


def _print_log_tail(path: Path, limit: int = 20) -> None:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
    except OSError:
        return
    tail = [line.rstrip() for line in lines[-limit:] if line.strip()]
    if tail:
        print("  最后几行输出:")
        for line in tail:
            print("    " + line)
