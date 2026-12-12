# MYL —— 命令行 Minecraft 下载器 / 启动器 //这是DeepSeek写的qwq

一个只用 Python 标准库写的 Minecraft 启动器。没有图形界面，全部在命令行里完成：
从 `1.0` 到最新正式版都能下载，下载完直接启动。

## 环境要求

- Python 3.9 或更新的版本（不需要安装任何第三方包）
- 能访问 Mojang 的下载服务器；国内网络可以用 `--mirror bmclapi`

## 快速开始

```bash
python myl.py help                 # 查看帮助
python myl.py list                 # 列出所有正式版
python myl.py install 1.20.1       # 下载 1.20.1
python myl.py launch 1.20.1        # 启动
```

`launch` 发现版本没装完时会自动先下载，所以最省事的用法是：

```bash
python myl.py launch latest --memory 4G
```

## 命令

| 命令 | 说明 |
| --- | --- |
| `list` | 列出可下载的版本（`--all` 含快照与远古版，`--search 1.12` 过滤） |
| `install <版本>` | 下载客户端、依赖库、本地库、资源文件和日志配置 |
| `install --all` | 依次安装一段范围内的全部正式版（`--from 1.0 --to 1.12.2`） |
| `launch <版本>` | 组装启动命令并启动游戏（`--dry-run` 只打印命令） |
| `info <版本>` | 查看需要的 Java 版本、客户端大小、还缺多少依赖 |
| `status` | 查看本地已安装的版本、磁盘占用、已下载的 Java |
| `config` | 查看或保存默认设置（目录、内存、下载源、玩家名） |
| `help [命令]` | 显示帮助 |

执行 `python myl.py help install` 可以看到单个命令的全部选项。

## 改配置

配置有两种改法，效果一样：命令行改，或者直接编辑配置文件。

**命令行改**，改完就永久生效，不用每次都带参数：

```bash
python myl.py config                                  # 看当前设置
python myl.py config --memory 4G                      # 最大内存
python myl.py config --username Alex                  # 离线模式玩家名
python myl.py config --mirror bmclapi                 # 换成国内镜像
python myl.py config --workers 16                     # 并行下载线程（1-32）
python myl.py config --unset memory                   # 撤销这一项，恢复默认
```

一次可以改多项：`python myl.py config --memory 4G --username Alex`。

保存时会当场校验：内存写成 `abc`、Java 路径不存在、线程数超出 1-32
都会直接报错且**不写入**，不会等到启动时才发现游戏起不来。

`--java` 既可以填 `java.exe` 的完整路径，也可以填 JDK 目录，会自动找到
`bin/java.exe`。

**直接改文件**：配置文件是 `myl.config.json`，就在启动器目录下，
`python myl.py config` 的最后一行会打印它的实际位置。内容长这样：

```json
{
  "memory": "4G",
  "username": "Alex",
  "isolation": true
}
```

没写进去的项就用默认值。改完不需要重启什么，下次运行命令就是新设置。

> 优先级是 `命令行参数` > `配置文件` > `默认值`。所以
> `python myl.py launch latest --memory 8G` 只影响这一次，不会改配置。

常用选项：

```
--dir DIR           游戏目录，默认是本文件旁边的 .minecraft
--mirror official   下载源：official（Mojang）或 bmclapi（国内镜像）
--java PATH         指定 java.exe 或 JDK 目录，跳过自动查找与下载
--memory 4G         最大堆内存
--username Steve    离线模式的玩家名
--workers 8         并行下载线程数
--isolation         开启版本隔离（默认）
--no-isolation      关闭版本隔离，所有版本共用一份存档
--refresh           忽略版本清单缓存，强制重新拉取
--offline           只用本地缓存，不联网
-q / --quiet        不显示加载提示和下载进度（install / launch / status）
```

## 加载提示

凡是“要等一会儿但本来不输出任何东西”的步骤都会有一行提示和耗时，比如：

```
✔ 获取版本清单（0.6s）
✔ 查找可用的 Java 17（0.2s）
✔ 统计磁盘占用（1.9s）
```

- 真实终端里是转圈动画加实时秒数，结束后那一行会被替换成带 ✔ 的结果行。
- 输出被重定向到文件或管道时，只打一行结果，不会塞满动画帧。
- 加 `-q` 则完全安静，连结果行也不打。

下载时另有一条进度条，**每 0.5 秒刷新**并显示网速，所以下载一个几十 MB 的
大文件时它也在动，不会让人以为卡死：

```
26.4 客户端 [##########----------]  54% 0/1 1.1 MB/s 22.0 MB/40.7 MB
```

进度条按“已收字节”走，不是按“已完成文件数”，因此单个大文件同样有进度。
重定向到文件时改成每 10% 打一行，不会刷屏。

## 版本隔离

默认**开启**。每个版本以 `versions/<版本号>` 作为自己的游戏目录，所以存档、设置、
资源包互不干扰：

```
.minecraft/versions/1.20.1/saves/
.minecraft/versions/1.20.1/options.txt
.minecraft/versions/26.4/saves/
```

想回到“所有版本共用一个存档”的老式布局，加 `--no-isolation`，或者把它设成默认：

```bash
python myl.py config --no-isolation     # 写入配置，之后一直生效
python myl.py config --isolation        # 再改回来
```

关闭隔离后，`--gameDir` 会指向 `.minecraft` 根目录，和官方启动器的默认行为一致。
`status` 会显示每个版本里已有多少个存档，方便确认隔离是否生效。

开启隔离后，根目录只留共享资源（`assets` / `libraries` / `runtime` / `versions`），
不会再有 `saves`、`options.txt`、`resourcepacks` 之类的东西——它们都在各自版本目录里。

## 它做了什么

1. **版本清单**：读 `version_manifest_v2.json`，缓存一小时，`--refresh` 可强制刷新。
2. **依赖解析**：按操作系统的 `rules` 过滤依赖库，兼容两种历史格式——
   老版本（1.0–1.18）用 `natives` + `downloads.classifiers`，
   新版本（1.19+）用 `:natives-windows` 这类独立条目。
3. **下载校验**：所有文件带 SHA1 校验，支持 `.part` 断点续传、失败重试，多线程并发下载。
4. **资源文件**：老版本的 `pre-1.6` / `legacy` 资源索引会自动铺成扁平目录
   （`resources/` 或 `assets/virtual/<索引>`），新版本用哈希对象库。
5. **Java 自动准备**：优先用已下载的运行时，其次找系统 Java，最后从 Mojang
   拉对应的运行时（1.0 需要 Java 8，1.21 需要 Java 21，最新版需要 Java 25）。
6. **启动参数**：同时支持老版的 `minecraftArguments` 字符串和新版的 `arguments`
   数组，并处理 `features`（如 `--demo`、自定义分辨率）。

## 目录结构

```
.minecraft/            # 默认游戏目录，可用 --dir 改
├── versions/          # 每个版本的 JSON、jar、natives，以及隔离后的存档
├── libraries/         # 依赖库
├── assets/            # 资源索引与对象库
├── runtime/           # 自动下载的 Java 运行时
├── resources/         # 只有 1.5 及更老的版本需要（声音/语言）
└── logs/              # 启动器记录的每次运行输出
```

离线启动的默认身份是 `Steve`，UUID 按 `OfflinePlayer:<名字>` 的 MD5 规则生成，
和原版服务器离线模式一致。想换名字用 `--username`。

## 更新记录

### b0.0.1

**新增**
- 所有耗时步骤都有加载提示和耗时，不会再有长时间没反应的空白。
- 下载进度条按已收字节实时刷新（每 0.5 秒），并显示当前网速。
- `config --unset <项>`：撤销单项设置，恢复默认值。
- `--java` 支持填 JDK 目录，`--dir` 指向新目录会自动创建。
- `config` 会显示下载线程数和配置文件的实际路径。

**修复了 6 个问题**
- 下载几十 MB 的大文件时进度条长时间不动，看起来像卡死。
- 输出重定向到文件或管道时混进大量动画帧。
- 进度回调存在死锁风险。
- 内存写错会导致之后每次启动都失败。
- `--workers` 改了以后在 `config` 里看不到。
- `--unset` 和其它参数混用时静默丢参数。

## 已知边界

- 只支持原版（vanilla）。Forge / Fabric 那种带 `inheritsFrom` 的整合版本能读取，
  但没有做模组加载器的额外安装步骤。
- 需要正版登录的功能（Realms、皮肤、多人正版服务器）不在范围内，当前是离线启动。
- 微软账号登录没有实现，`auth_access_token` 传的是占位值。
