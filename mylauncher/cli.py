"""Command line interface for MYL."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import APP_NAME, __version__, install, java, launch, net, versions
from .config import ConfigError, Settings, resolve_settings, update_config
from .util import human_size, setup_console

EPILOG = f"""{APP_NAME} {__version__} —— 命令行 Minecraft 启动器

常用例子:
  myl list                       列出所有正式版
  myl install 1.12.2             下载 1.12.2
  myl install latest             下载最新正式版
  myl launch 1.12.2              启动
  myl launch latest --memory 4G  用 4G 内存启动最新版
  myl install --all              下载 1.0 到最新版的全部正式版
  myl info 1.20.1                查看版本需要的 Java 和大小

用 `myl help <命令>` 查看某个命令的详细说明。
"""


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _settings(args) -> Settings:
    settings = resolve_settings(args)
    net.set_mirror(settings.mirror)
    return settings


def _manifest(settings: Settings, args) -> versions.VersionManifest:
    return versions.load_manifest(settings, refresh=getattr(args, "refresh", False))


def _load_version(settings: Settings, spec: str, args) -> dict:
    manifest = _manifest(settings, args)
    version_id = manifest.resolve_id(spec)
    return versions.resolve_version(settings, version_id, manifest=manifest)


def _print_table(rows: list[list[str]], headers: list[str]) -> None:
    if not rows:
        print("（没有匹配的版本）")
        return
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            # East Asian width: count CJK as two columns.
            width = sum(2 if ord(ch) > 0x2E80 else 1 for ch in cell)
            widths[i] = max(widths[i], width)

    def pad(text: str, width: int) -> str:
        current = sum(2 if ord(ch) > 0x2E80 else 1 for ch in text)
        return text + " " * max(0, width - current)

    print("  ".join(pad(h, widths[i]) for i, h in enumerate(headers)))
    print("  ".join("-" * widths[i] for i in range(len(headers))))
    for row in rows:
        print("  ".join(pad(c, widths[i]) for i, c in enumerate(row)))


def _fmt_time(value: str) -> str:
    if not value:
        return "-"
    return value[:10]


def _size_of_dir(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            pass
    return total


def _ask(prompt: str, default: bool = True) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    try:
        answer = input(f"{prompt} {suffix} ").strip().lower()
    except EOFError:
        return default
    if not answer:
        return default
    return answer in ("y", "yes", "是")


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

def cmd_help(args) -> int:
    topic = (args.topic or "").strip()
    if not topic:
        print(EPILOG)
        print("命令一览:")
        for name, text in COMMAND_SUMMARY:
            print(f"  {name:<12}{text}")
        return 0

    if topic not in COMMANDS:
        print(f"没有 “{topic}” 这个命令。可用命令: {', '.join(COMMANDS)}")
        return 1
    parser = COMMANDS[topic]
    parser.print_help()
    return 0


def cmd_list(args) -> int:
    settings = _settings(args)
    manifest = _manifest(settings, args)

    types = set()
    if args.all:
        types = {"release", "snapshot", "old_beta", "old_alpha"}
    elif args.snapshots:
        types = {"release", "snapshot"}
    else:
        types = {"release"}

    entries = manifest.select(types)
    keyword = (args.search or "").lower()
    if keyword:
        entries = [v for v in entries if keyword in v.id.lower()]
    if args.limit:
        entries = entries[: args.limit]

    rows = []
    for info in entries:
        installed = "已安装" if settings.version_json(info.id).exists() else ""
        label = {"release": "正式版", "snapshot": "快照", "old_beta": "远古 Beta", "old_alpha": "远古 Alpha"}.get(
            info.type, info.type
        )
        rows.append([info.id, label, _fmt_time(info.release_time), installed])

    print(f"共 {len(rows)} 个版本（源: {settings.mirror}）")
    _print_table(rows, ["版本", "类型", "发布时间", "状态"])
    print()
    print(f"最新正式版: {manifest.latest.get('release', '?')}    最新快照: {manifest.latest.get('snapshot', '?')}")
    return 0


def cmd_info(args) -> int:
    settings = _settings(args)
    version = _load_version(settings, args.version, args)
    version_id = version["id"]

    client = (version.get("downloads") or {}).get("client") or {}
    java_meta = version.get("javaVersion") or {}
    major = java_meta.get("majorVersion") or 8
    component = java_meta.get("component") or java.COMPONENT_BY_MAJOR.get(major, "?")

    print(f"版本        : {version_id}（{version.get('type', '?')}）")
    print(f"发布时间    : {_fmt_time(version.get('releaseTime', ''))}")
    print(f"主类        : {version.get('mainClass', '?')}")
    print(f"需要 Java   : {major}（官方运行时 {component}）")
    print(f"客户端大小  : {human_size(client.get('size', 0) or 0)}")
    print(f"依赖库      : {len(version.get('libraries', []))} 个")
    print(f"资源索引    : {(version.get('assetIndex') or {}).get('id') or version.get('assets') or '?'}")
    print(f"已安装      : {'是' if settings.version_jar(version_id).exists() else '否'}")

    try:
        ctx = install.rule_context()
        classpath, tasks, natives = install.plan_libraries(version, ctx)
        print(f"本机依赖库  : {len(classpath)} 个 jar，{len(natives)} 个本地库包")
        missing = sum(1 for url, rel, sha1, size in tasks if not (settings.libraries_dir / rel).exists())
        print(f"缺少文件    : {missing} 个依赖")
    except Exception as exc:  # pragma: no cover - diagnostic only
        print(f"依赖分析失败: {exc}")
    return 0


def cmd_install(args) -> int:
    settings = _settings(args)
    manifest = _manifest(settings, args)

    if args.all:
        targets = _release_range(manifest, args.start, args.end)
        if not targets:
            print("版本范围内没有正式版。")
            return 1
        print(f"将安装 {len(targets)} 个版本: {targets[0]} … {targets[-1]}")
        if not args.yes and not _ask("继续吗？"):
            print("已取消。")
            return 1
        failures: list[tuple[str, str]] = []
        for index, version_id in enumerate(targets, 1):
            print(f"\n[{index}/{len(targets)}] {version_id}")
            try:
                _install_one(settings, version_id, args)
            except Exception as exc:
                print(f"  失败: {exc}")
                failures.append((version_id, str(exc)))
        print(f"\n完成：成功 {len(targets) - len(failures)} 个，失败 {len(failures)} 个")
        for version_id, message in failures:
            print(f"  {version_id}: {message}")
        return 0 if not failures else 1

    if not args.version:
        print("请指定要安装的版本，例如 `myl install 1.12.2`，或使用 `--all` 安装全部正式版。")
        return 2
    _install_one(settings, manifest.resolve_id(args.version), args)
    return 0


def _release_range(manifest: versions.VersionManifest, start: str | None, end: str | None) -> list[str]:
    releases = [v.id for v in manifest.releases()]
    ordered = list(reversed(releases))  # oldest first
    if start:
        start_id = manifest.resolve_id(start)
        if start_id in ordered:
            ordered = ordered[ordered.index(start_id):]
    if end:
        end_id = manifest.resolve_id(end)
        if end_id in ordered:
            ordered = ordered[: ordered.index(end_id) + 1]
    return ordered


def _install_one(settings: Settings, version_id: str, args) -> None:
    started = time.time()
    version = versions.resolve_version(settings, version_id, refresh=getattr(args, "refresh", False))
    report = install.install_version(
        settings,
        version,
        quiet=getattr(args, "quiet", False),
        skip_assets=getattr(args, "skip_assets", False),
    )
    elapsed = time.time() - started
    print(f"✔ {version_id} 安装完成：{report.summary()}，用时 {elapsed:.1f}s")
    print(f"  目录: {settings.version_dir(version_id)}")


def cmd_launch(args) -> int:
    settings = _settings(args)
    version = _load_version(settings, args.version, args)
    version_id = version["id"]

    if not settings.version_jar(version_id).exists() and not args.no_install:
        print(f"{version_id} 还没安装，先下载。")
        install.install_version(settings, version, quiet=False)
    elif not settings.version_jar(version_id).exists():
        print(f"缺少 {version_id}.jar，请先运行 `myl install {version_id}`")
        return 1

    java_meta = version.get("javaVersion") or {}
    major = java_meta.get("majorVersion") or 8
    component = java_meta.get("component")
    try:
        java_exe = java.resolve_java(
            settings,
            major,
            component,
            refresh=getattr(args, "refresh", False),
            offline=getattr(args, "offline", False),
        )
    except java.JavaError as exc:
        print(f"Java 问题: {exc}")
        return 1

    print(f"Java: {java_exe}（需要 {major}）")
    extra = list(args.game_arg or [])
    try:
        code = launch.launch(
            settings,
            version,
            java_exe,
            username=args.username,
            extra_game_args=extra,
            width=args.width,
            height=args.height,
            demo=args.demo,
            dry_run=args.dry_run,
            wait=args.wait,
        )
    except launch.LaunchError as exc:
        print(f"启动失败: {exc}")
        return 1
    if args.dry_run:
        return 0
    if args.wait:
        return code
    return 0


def cmd_status(args) -> int:
    settings = _settings(args)
    print(settings.describe())
    print()

    installed = []
    if settings.versions_dir.exists():
        for entry in sorted(settings.versions_dir.iterdir()):
            if not entry.is_dir():
                continue
            jar = entry / f"{entry.name}.jar"
            if not jar.exists():
                continue
            installed.append((entry.name, _size_of_dir(entry)))
    if installed:
        print(f"已安装 {len(installed)} 个版本:")
        for name, size in installed:
            saves = settings.version_dir(name) / "saves"
            mark = ""
            if settings.isolation and saves.exists():
                worlds = len([p for p in saves.iterdir() if p.is_dir()])
                if worlds:
                    mark = f"  {worlds} 个存档"
            print(f"  {name:<14}{human_size(size)}{mark}")
    else:
        print("还没有安装任何版本。")

    total = _size_of_dir(settings.root)
    print()
    print(f"游戏目录占用: {human_size(total)}")
    print(f"资源索引: {len(list((settings.assets_dir / 'indexes').glob('*.json'))) if settings.assets_dir.exists() else 0} 个")

    runtimes = java.managed_runtimes(settings.runtime_dir)
    if runtimes:
        print("已下载的 Java 运行时: " + ", ".join(f"Java {major}" for major, _exe, _home in runtimes))
    else:
        print("已下载的 Java 运行时: 无")
    return 0


def cmd_config(args) -> int:
    changes = {
        "root": str(Path(args.dir).expanduser()) if args.dir else None,
        "mirror": args.mirror,
        "java": args.java,
        "memory": args.memory,
        "username": args.username,
        "workers": args.workers,
        "isolation": args.isolation_value,
    }
    active = {k: v for k, v in changes.items() if v is not None}
    if not active:
        settings = _settings(args)
        print(settings.describe())
        return 0
    update_config(active)
    print("已保存配置:")
    for key, value in active.items():
        print(f"  {key} = {value}")
    return 0


COMMAND_SUMMARY = [
    ("list", "列出可下载的版本"),
    ("install", "下载并安装版本"),
    ("launch", "启动游戏（未安装会自动下载）"),
    ("info", "查看某个版本的详情"),
    ("status", "查看本地已安装的内容"),
    ("config", "查看或修改默认设置"),
    ("help", "显示帮助"),
]

COMMANDS: dict[str, argparse.ArgumentParser] = {}


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------

def _common(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("通用选项")
    group.add_argument("--dir", help="游戏目录（默认 launcher 目录下的 .minecraft）")
    group.add_argument("--mirror", choices=["official", "bmclapi"], help="下载源")
    group.add_argument("--java", help="指定 java 可执行文件，跳过自动选择")
    group.add_argument("--memory", help="最大内存，如 2G / 4096M")
    group.add_argument("--username", help="玩家名（离线模式）")
    group.add_argument("--refresh", action="store_true", help="强制刷新版本清单缓存")
    group.add_argument("--offline", action="store_true", help="只用本地缓存，不联网")
    iso = group.add_mutually_exclusive_group()
    iso.add_argument(
        "--isolation",
        dest="isolation",
        action="store_true",
        default=None,
        help="开启版本隔离：每个版本独立存档与设置（默认开启）",
    )
    iso.add_argument(
        "--no-isolation",
        dest="no_isolation",
        action="store_true",
        help="关闭版本隔离：所有版本共用同一份存档与设置",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="myl",
        description=f"{APP_NAME} {__version__} —— 命令行 Minecraft 下载/启动器",
        epilog="用 `myl help` 查看所有命令，`myl help install` 查看单个命令的详细用法。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-V", "--version", action="version", version=f"{APP_NAME} {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<命令>")

    p_help = sub.add_parser("help", help="显示帮助")
    p_help.add_argument("topic", nargs="?", help="要查看详细说明的命令名")
    p_help.set_defaults(func=cmd_help)

    p_list = sub.add_parser("list", help="列出可下载的版本")
    p_list.add_argument("--all", action="store_true", help="包含快照和远古版本")
    p_list.add_argument("--snapshots", action="store_true", help="包含快照")
    p_list.add_argument("--search", help="按关键字过滤，如 1.12")
    p_list.add_argument("--limit", type=int, help="最多显示多少个")
    _common(p_list)
    p_list.set_defaults(func=cmd_list)

    p_info = sub.add_parser("info", help="查看版本详情")
    p_info.add_argument("version", help="版本号，如 1.12.2 或 latest")
    _common(p_info)
    p_info.set_defaults(func=cmd_info)

    p_install = sub.add_parser("install", help="下载并安装版本")
    p_install.add_argument("version", nargs="?", help="版本号，如 1.0 / 1.21.4 / latest")
    p_install.add_argument("--all", action="store_true", help="安装一段范围内的全部正式版")
    p_install.add_argument("--from", dest="start", help="配合 --all 使用，起始版本（默认 1.0）")
    p_install.add_argument("--to", dest="end", help="配合 --all 使用，结束版本（默认最新）")
    p_install.add_argument("--skip-assets", action="store_true", help="跳过资源文件（声音/语言）")
    p_install.add_argument("-y", "--yes", action="store_true", help="不再询问确认")
    p_install.add_argument("-q", "--quiet", action="store_true", help="不显示下载进度")
    _common(p_install)
    p_install.set_defaults(func=cmd_install)

    p_launch = sub.add_parser("launch", help="启动游戏")
    p_launch.add_argument("version", nargs="?", default="latest", help="版本号（默认 latest）")
    p_launch.add_argument("--no-install", action="store_true", help="缺少文件时不自动下载")
    p_launch.add_argument("--dry-run", action="store_true", help="只打印启动命令，不运行")
    p_launch.add_argument("--wait", action="store_true", help="等待游戏退出")
    p_launch.add_argument("--width", type=int, help="窗口宽度")
    p_launch.add_argument("--height", type=int, help="窗口高度")
    p_launch.add_argument("--demo", action="store_true", help="以演示模式启动")
    p_launch.add_argument("--game-arg", action="append", metavar="ARG", help="附加给游戏的参数，可重复")
    _common(p_launch)
    p_launch.set_defaults(func=cmd_launch)

    p_status = sub.add_parser("status", help="查看本地已安装的内容")
    _common(p_status)
    p_status.set_defaults(func=cmd_status)

    p_config = sub.add_parser("config", help="查看或修改默认设置")
    p_config.add_argument("--dir")
    p_config.add_argument("--mirror", choices=["official", "bmclapi"])
    p_config.add_argument("--java")
    p_config.add_argument("--memory")
    p_config.add_argument("--username")
    p_config.add_argument("--workers", type=int, help="并行下载线程数")
    iso = p_config.add_mutually_exclusive_group()
    iso.add_argument(
        "--isolation",
        dest="isolation_value",
        action="store_true",
        default=None,
        help="开启版本隔离（每个版本独立存档/设置）",
    )
    iso.add_argument(
        "--no-isolation",
        dest="isolation_value",
        action="store_false",
        help="关闭版本隔离（所有版本共用存档/设置）",
    )
    p_config.set_defaults(func=cmd_config)

    for name, subparser in sub.choices.items():
        COMMANDS[name] = subparser
    return parser


def main(argv: list[str] | None = None) -> int:
    setup_console()
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        argv = ["help"]

    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0

    try:
        return int(args.func(args) or 0)
    except versions.VersionError as exc:
        print(f"版本错误: {exc}")
        return 1
    except ConfigError as exc:
        print(f"配置错误: {exc}")
        return 1
    except install.InstallError as exc:
        print(f"安装失败: {exc}")
        return 1
    except java.JavaError as exc:
        print(f"Java 错误: {exc}")
        return 1
    except net.HttpError as exc:
        print(f"下载失败: {exc}")
        return 1
    except KeyboardInterrupt:
        print("\n已中断。")
        return 130
    except OSError as exc:
        print(f"文件操作失败: {exc}")
        return 1
