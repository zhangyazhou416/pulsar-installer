# pulsar-installer

一键源码安装脉冲星天文软件栈：每包独立目录、版本锁定、断点续跑、完整离线安装支持。纯标准库 Python（3.10+），无第三方依赖。

[English](README.md) | 简体中文

## 特性

- **每包独立目录**：`fftw`、`cfitsio`、`tempo`、`tempo2`、`pgplot`、`psrchive`、`dspsr`、`psrcat`、`presto` 各自装到 `$PREFIX/<name>/`；`env.sh` / `env.fish` 自动聚合 `bin`/`lib`/`pkgconfig`。
- **版本锁定**：URL、git pin 与 Python 包版本集中在 `versions.env`。每次运行写出 `$PREFIX/share/pulsar-stack/stack.lock`（SBOM：URL、pin、每个 git 组件的 resolved SHA + self-check 结果）和 `selfcheck.json`。
- **断点续跑**：每个 stage 成功后在 `$PREFIX/.stack/<stage>.done` 留 marker（spec hash + resolved ref），输入不变则自动跳过。marker 检查**之前**会先刷新已有 git checkout，因此能正确感知 `HEAD`/`main`/`master` 的上游新提交和新 pin。
- **可复现**：`--pin-*` 可覆盖单个 pin；moving ref 首次解析后回写 `versions.env`（仅在线模式）。
- **离线安装**：提前把 git 仓库和 tarball 下载到本地后，`--offline` 全程不联网即可安装，适合 GitHub/GitLab 访问不稳定的环境。
- **自动配置 shell 环境**：向 `~/.zshrc` / `~/.bashrc` / fish `config.fish` 写入幂等钩子，新开 shell 自动生效，无需手动编辑。

## 安装的软件

| 软件 | 子目录 | 来源 | 可选 |
|---|---|---|---|
| fftw（单精度） | `fftw` | tarball（`FFTW_URL`，3.2.2） | |
| cfitsio（reentrant） | `cfitsio` | tarball（`CFITSIO_URL`，3.49） | |
| tempo | `tempo` | git | ✓（失败仅告警；运行期数据与 `tempo.cfg` 安装到 `$PREFIX/tempo`，即 `$TEMPO`） |
| tempo2 | `tempo2` | git `ipta/tempo2`（固定 commit） | |
| pgplot | `pgplot` | git `djerius/pgplot-autotool`（固定 tag） | ✓（失败仅告警） |
| psrchive | `psrchive` | git `gitlab.com/pulsar-astronomy/psrchive`（固定 commit；有 pgplot 时编译 psrplot/pav 等图形工具） | |
| dspsr | `dspsr` | git `gitlab.com/pulsar-astronomy/dspsr`（固定 commit；有 pgplot 时编译 searchplot/绘图组件） | |
| psrcat | `psrcat` | ATNF tarball（`PSRCAT_URL`，v2.6.1） | |
| presto | `presto` | git `scottransom/presto`（固定 tag） | ✓（`--with-presto`） |

## 环境要求

- Linux，自动识别包管理器：Debian/Ubuntu/Deepin（apt-get）、Fedora/RHEL/Rocky/Alma（dnf/yum）、Arch/Manjaro（pacman）、openSUSE（zypper）。在 Deepin 25 / gcc 12 上验证通过；其它包管理器安装的是同一套依赖，但测试较少。
- 运行安装器本身需要 Python 3.10+。
- 系统构建依赖（等价包，由 `apt-deps` stage 自动安装）：

  | 包管理器 | 发行版 | 执行的命令 |
  |---|---|---|
  | `apt-get` | Debian/Ubuntu/Deepin | `apt-get update && apt-get install -y build-essential gfortran ...` |
  | `dnf` / `yum` | Fedora/RHEL/Rocky/Alma | `dnf install -y gcc gcc-c++ make gcc-gfortran ...` |
  | `pacman` | Arch/Manjaro | `pacman -Sy --needed --noconfirm gcc make gcc-fortran ...` |
  | `zypper` | openSUSE | `zypper --non-interactive install gcc gcc-c++ make gcc-fortran ...` |

  在线模式会自动安装（未加 `--yes` 时会确认）；RHEL/CentOS 上 `autoconf-archive` 可能需要 EPEL 源。离线模式会跳过 `apt-deps`，需提前装好。
- 安装前缀所在文件系统至少 20 GB 空闲（`preflight` 检查）。

## 快速开始（在线）

```bash
python3 install_pulsar_stack.py --dry-run   # 先看完整计划；不建目录、不 apt、不联网、不写文件
python3 install_pulsar_stack.py --yes       # 安装到 ~/Pulsar
python3 install_pulsar_stack.py --yes --with-presto          # 附带 presto
python3 install_pulsar_stack.py --yes --prefix /opt/pulsar   # 自定义安装路径
```

安装结束时，shell rc 文件（`~/.zshrc`、`~/.bashrc` 或 `~/.config/fish/config.fish`）里已经写好了自动加载钩子，并会打印提醒：

```text
>>>> REMINDER: activate the environment in your CURRENT shell
    source $HOME/.zshrc    # hook was added to /home/you/.zshrc
    # or open a new terminal; or directly: source /home/you/Pulsar/env.sh
```

在当前终端执行这条 `source` 命令（或新开一个终端）后，即可直接使用 `tempo2`、`psrchive`、`dspsr`、`psrcat` 等命令。

## 离线安装

适合 GitHub/GitLab 慢或被墙的网络：先在能联网的机器上准备一次，再用 `--offline` 安装。

```bash
# 1. 准备（有网时做一次）：
#    - 把 git 仓库 clone 到同一个目录：
#        tempo2 psrchive dspsr pgplot-autotool tempo [presto]
#      子目录名需与仓库名一致（也兼容 <name>.git 或裸仓库）。
#      含子模块的仓库（psrchive、dspsr）记得一并检出：
#        git -C psrchive submodule update --init --recursive
#        git -C dspsr    submodule update --init --recursive
#    - 下载 tarball：fftw-3.2.2.tar.gz、cfitsio-3.49.tar.gz、psrcat_pkg*.tar.gz
#    - 可选（pip 用）：pip download -d wheels <versions.env 中 PY_* 锁定的包>

# 2. 离线安装（构建依赖需已装好，apt-deps 会自动跳过）
python3 install_pulsar_stack.py --offline --yes \
    --local-repos ~/pulsar-sources \
    --tarball-dir ~/pulsar-tarballs \
    --wheel-dir ~/wheels          # 可选
```

离线模式行为：

- **git**：从 `--local-repos`（找不到则在 `--src-dir`）本地 `git clone` 到 `$PREFIX/src/<name>`，不执行任何 fetch/clone 网络操作。子模块（psrchive/dspsr 的 `.build-commons`、`Util/meal`、`Util/epsic` 及其嵌套 `.build-commons`）从预下载的 checkout 拷贝内容；缺失会在编译前明确报错。
- **pin 策略**：`versions.env` 的 pin 在本地仓库中存在则 `checkout -f`；不存在则告警并沿用本地 HEAD，`stack.lock` 记录实际构建的 resolved SHA。离线模式不会回写 `versions.env`。
- **tarball**：按 `--tarball-dir` → `--src-dir` → `~/Downloads` → 当前目录查找并复制到 `$PREFIX/src`；配置了 `*_SHA256` 会校验，并做 gzip/tar 完整性检查；缺失或损坏会明确报错。
- **Python 包**：有 `--wheel-dir` 时强制 `--no-index --find-links`；否则可能依赖本机缓存（或通过 `--python-env` 使用已装好对应版本的现有环境）。
- **apt-deps**：自动跳过。

## 安装布局

```text
$PREFIX/                          # 默认 ~/Pulsar（可用 --prefix DIR 修改）
├── env.sh                        # POSIX shell 环境（bash/zsh）
├── env.fish                      # fish 环境
├── venv/                         # Python 环境（仅 --python-env venv 默认模式）
├── share/pulsar-stack/           # stack.lock、selfcheck.json、build-info.txt
├── logs/                         # 各 stage 构建日志 <时间戳>_<stage>.log
├── .stack/                       # <stage>.done marker、可选 stage 的 .skipped 记录
├── src/                          # 下载的 tarball 和解压/克隆的源码
├── fftw/  cfitsio/  pgplot/  tempo/  tempo2/
└── psrchive/  dspsr/  psrcat/  presto/
```

## 流程（Stage 顺序）

```text
preflight → apt-deps → python-venv → deps(fftw+cfitsio) → [tempo] → [pgplot] → tempo2
         → psrchive → dspsr → psrcat → [presto] → self-check
```

| Stage | 作用 |
|---|---|
| `preflight` | 检查工具链和磁盘空间（≥20 GB）、建目录、写 `build-info.txt` |
| `apt-deps` | 用识别到的包管理器安装系统构建依赖（apt-get/dnf/yum/pacman/zypper）；仅在线，离线模式跳过 |
| `python-venv` | 准备 Python 环境（`venv`/`system`/路径）并安装锁定的 `PY_*` 包 |
| `deps` | 源码编译 fftw（单精度）和 cfitsio（reentrant） |
| `tempo` | 可选的经典 tempo；把 `clock/`、`ephem/`、`tzpar/`、`obsys.dat`、`tempo.hlp` 和 `tempo.cfg`（路径改写为 `$PREFIX/tempo`）装到 `$PREFIX/tempo`，使 `$TEMPO` 指向完整运行期目录 |
| `tempo2` | 先放 T2runtime（时钟/星历数据），再 `--enable-shared` 编译 tempo2；检测到 PGPLOT 时编译并安装 PGPLOT 插件（plk、plotMany、grTemplate 等） |
| `pgplot` | 可选 PGPLOT（djerius/pgplot-autotool）；必须在 tempo2/psrchive/dspsr 之前，三者 configure 才能检测到 |
| `psrchive` | psrchive（在线时自动初始化子模块）；检测到 PGPLOT 时编译 psrplot/pav 等图形工具 |
| `dspsr` | 后端选择、psrchive ≥ 2026-05 API 兼容补丁（幂等）、有 CUDA 则自动启用；检测到 PGPLOT 时编译 searchplot/绘图组件 |
| `psrcat` | 用 `gcc -fcommon` 并行编译 12 个 C 源文件，安装 `psrcat` 与 `psrcat.db` |
| `presto` | 可选 PRESTO，通过 meson 构建（`--with-presto`） |
| `self-check` | 版本探测，写 `selfcheck.json`、`stack.lock`、`env.sh`/`env.fish` 及 shell 钩子 |

可选 stage（`tempo`、`pgplot`、`presto`）失败不会中断整体安装：会写 `$PREFIX/.stack/<stage>.skipped`，汇总表中显示 `FAIL*`；之后成功时会清理掉旧的 `.skipped`。

## Shell 与 Python 环境

**Shell 环境**：每次运行结束时安装器会：

1. 生成 `$PREFIX/env.sh`（POSIX 语法）和 `$PREFIX/env.fish`（fish 语法）；
2. 根据 `$SHELL` 自动选择 rc 文件并追加幂等标记块：
   zsh → `~/.zshrc`，bash → `~/.bashrc`，fish → `~/.config/fish/config.fish`（遵循 `$XDG_CONFIG_HOME`）；
   `$SHELL` 无法识别时，退而选择已存在的那个 rc 文件；
3. 打印提醒，让你在当前终端 `source` 该 rc 文件（或新开终端）以立即生效。

更换 `--prefix` 重跑会原地替换该代码块；加 `--no-shell-rc` 完全不改 rc（需手动 `source $PREFIX/env.sh`）。写入内容形式如下：

```sh
# >>> pulsar-stack (install_pulsar_stack.py) >>>
if [ -f "$HOME/Pulsar/env.sh" ]; then source "$HOME/Pulsar/env.sh"; fi
# <<< pulsar-stack (install_pulsar_stack.py) <<<
```

**Python 环境**（`--python-env`）：

| 模式 | 行为 |
|---|---|
| `venv`（默认） | 创建 `$PREFIX/venv`；优先 `uv venv --python 3.12`，否则 `python3 -m venv`（Debian/Deepin 需要对应的 `python3.X-venv`，如 `apt install python3.12-venv`；`apt-deps` 会安装 `python3-venv`） |
| `system` | 使用 `PATH` 上默认的 `python3`（如 conda base 环境），把锁定的依赖 pip 安装进去 |
| `/path/to/python` 或 `/path/to/env` | 使用指定解释器、conda 环境前缀（含 `bin/python`）或已有 venv 前缀 |

切换 `--python-env` 会改变该 stage 的 spec，`python-venv` 会自动重跑；`env.sh`/`env.fish` 会导出 `PULSAR_PYTHON` 指向所选解释器。

## 选项

| 选项 | 说明 |
|---|---|
| `--prefix DIR` | 安装前缀（默认 `~/Pulsar`；环境变量回退 `PULSAR_PREFIX` > `PSRSOFT_DIR`） |
| `--jobs N` | 并行编译数（默认 `nproc`） |
| `--with-presto` | 附带构建可选 stage `presto` |
| `--without STAGE` | 跳过某 stage（可重复） |
| `--only STAGES` | 只跑指定 stage（逗号分隔和/或重复，如 `tempo2,psrchive`；`--only presto` 会自动启用 presto） |
| `--pin-tempo2/psrchive/dspsr/presto REF` | 覆盖单个组件的 pin（commit/tag/分支） |
| `--psrcat-tarball PATH` | 指定本地 psrcat 源码包（可选；离线模式需要它或在 `--tarball-dir` 下放 `psrcat_pkg*.tar.gz`） |
| `--src-dir DIR` | 源码/下载目录（默认 `$PREFIX/src`） |
| `--env-file FILE` | 生成的 shell env 文件路径（默认 `$PREFIX/env.sh`） |
| `--offline` | 离线模式：不联网、不 apt、不 fetch |
| `--local-repos DIR` | 离线：预下载的 git 仓库目录（找不到时会看 `--src-dir`） |
| `--tarball-dir DIR` | 源码包目录（`fftw-*.tar.gz`、`cfitsio-*.tar.gz`、`psrcat_pkg*.tar.gz`） |
| `--wheel-dir DIR` | 本地 Python wheel 目录（pip/uv 使用 `--no-index --find-links`） |
| `--python-env MODE` | `venv`（默认）、`system`，或 python 可执行文件 / conda 环境前缀 / venv 前缀路径 |
| `--no-shell-rc` | 不修改 `~/.zshrc` / `~/.bashrc` / fish `config.fish` |
| `--dry-run` | 打印完整计划，零副作用 |
| `--yes` / `-y` | 跳过 apt 确认（非交互环境必需） |
| `--no-color` | 关闭彩色输出 |

## 可复现性与断点续跑

- **Pin** 都在 `versions.env`：直接改文件，或用 `--pin-*` 临时覆盖单个组件。
- **Marker**：`$PREFIX/.stack/<stage>.done` 记录 `spec=<stage 输入 sha256>`、`ref=<解析后的 git SHA>` 和时间戳；两者都匹配才跳过。失败后重跑同一条命令即可继续。
- **新鲜度**：marker 检查前会先 fetch 现有 git 仓库并更新 moving ref，因此 `HEAD`/`main`/`master` 能感知上游新提交；`versions.env` 中 pin 变化同样会使 marker 失效。
- **Lockfile**：`$PREFIX/share/pulsar-stack/stack.lock` 记录生成器、prefix、`offline` 标志、各组件 URL/pin/resolved SHA（或版本号）以及 self-check 状态。
- **Self-check** 会在任一上游 stage marker 变化时重跑，探测 `tempo2`、`tempo`（二进制 + `$TEMPO/tempo.cfg` 且其中 `CLKDIR`/`EPHDIR`/`PARDIR`/`OBSYS` 路径存在）、`psrchive`、`dspsr`、`psrcat`、`pgplot`（库 + `grfont.dat`）及其图形工具（`psrchive/bin/psrplot`、`dspsr/bin/searchplot`、tempo2 `plotMany_*.t2`）、所选 Python 中的 `astropy`/`pint`，以及可选的 `presto`。

## 备注与排错

- **下载完整性**：`ensure_tarball` / `download_with_retry` 失败重试 3 次（2/5/10 秒退避），比对 `Content-Length`，校验 `.tar.gz` 流完整性（能发现截断下载），配置了 `*_SHA256`（`versions.env` 的 `FFTW_SHA256`、`CFITSIO_SHA256`、`PSRCAT_SHA256`）时还会校验哈希；在线模式下损坏的缓存 tarball 会被删除并重下。
- **子模块**：psrchive 与 dspsr 使用 git 子模块（`Util/meal`、`Util/epsic`、`.build-commons` 以及嵌套的 `.build-commons`）。在线模式会自动 `git submodule update --init --recursive`；离线模式从预下载 checkout 拷贝，缺失内容会在构建前报错并提示。
- **psrcat**：在线时自动从 `PSRCAT_URL` 下载到 `$PREFIX/src/psrcat_pkg.tar.gz`；离线模式需要通过 `--psrcat-tarball` 或 `--tarball-dir` 提供本地包。
- **uv / ensurepip**：Debian/Deepin 上 `python3 -m venv` 需要对应的 `python3.X-venv` 包；装 `uv` 可绕开（它自己创建 venv）。缺少 `ensurepip` 时安装器会给出明确提示。
- **为何源码编译 fftw/cfitsio**：发行版的 `libfftw3-dev` 缺少 psrchive/dspsr 需要的单精度开发支持，`libcfitsio-dev` 非 reentrant，因此两者编译进 prefix。
- **tempo 运行期配置**：上游 `make install` 只装 `tempo`/`print_resid` 两个二进制，且 configure 生成的 `tempo.cfg` 里是构建源码树（`@abs_top_srcdir@`）的绝对路径。因此安装器会把 `clock/`、`ephem/`、`tzpar/`、`obsys.dat`、`tempo.hlp` 复制到 `$PREFIX/tempo`，并生成 `$PREFIX/tempo/tempo.cfg`（`CLKDIR`/`PARDIR`/`EPHDIR`/`OBSYS` 指向 `$PREFIX/tempo`，对应 `export TEMPO=<prefix>/tempo` 的布局），使 `tempo` 不依赖 `$PREFIX/src` 即可运行。
- **dspsr 细节**：写入 `backends.list`（28 个后端）、从 psrchive 的 `.build-commons/autoconf` 补齐缺失的 autoconf 宏（含 `pgplot.m4` 依赖的 `x11.m4`）、对 psrchive ≥ 2026-05 应用幂等的 API 兼容补丁；检测到 `/usr/local/cuda` 时自动启用 CUDA。
- **PGPLOT 检测**：tempo2/psrchive/dspsr 使用 `SWIN_LIB_PGPLOT` 宏，只探测 `-I$PGPLOT_DIR` / `-L$PGPLOT_DIR`，而 `djerius/pgplot-autotool` 把头文件装在 `$PREFIX/pgplot/include/pgplot/cpgplot.h`、库装在 `$PREFIX/pgplot/lib`。因此安装器在 `CPPFLAGS` 中加入 `-I$PREFIX/pgplot/include/pgplot`、在 `LDFLAGS` 中加入 `-L$PREFIX/pgplot/lib`；若 pgplot 已安装但 configure 仍未检测到，tempo2/psrchive/dspsr stage 会直接报错，而不是静默地编出无图形支持的版本。stage marker 里包含 `pgplot=0/1`，所以之后补装 pgplot 再重跑会自动重新配置这三个组件。
- **conda 干扰**：构建子进程的 `PATH` 会剥离 conda 目录，避免污染 `configure`（日志会说明剥离了哪些目录）。
- **Git 进度**：`git clone`/`git fetch` 实时输出：终端下原地刷新进度，重定向/日志中逐行记录。
- **日志**：每个 stage 的完整输出在 `$PREFIX/logs/<时间戳>_<stage>.log`；失败时会打印日志路径。
