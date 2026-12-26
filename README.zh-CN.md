# pulsar-installer

一键源码安装脉冲星天文软件栈（每包独立目录 + 版本锁定）。纯标准库 Python，无第三方依赖。

[English](README.md) | 简体中文

## 特性

- **每包独立目录**：`fftw`/`cfitsio`/`tempo2`/`psrchive`/`dspsr`/`pgplot`/`psrcat`/`presto` 各自装到 `$PREFIX/<name>/` 下，`env.sh` 自动聚合 `bin`/`lib`/`pkgconfig`。
- **版本锁定**：URL 与 pin 集中在 `versions.env`（git 提交/tag 固定）；每次成功构建后写 `$PREFIX/share/pulsar-stack/stack.lock`（SBOM，记录每个组件的 resolved SHA + selfcheck 结果）。
- **断点续跑**：每个 stage 成功后在 `$PREFIX/.stack/<stage>.done` 留 marker（spec hash + ref），输入不变则自动跳过。marker 检查前会先刷新已有 checkout，因此能正确感知 `HEAD`/`main`/`master` 的上游新提交和新 pin。
- **可复现**：`--pin-*` 覆盖单个 pin，`HEAD`/`main` 的 pin 首次解析后回写到 `versions.env`。
- **离线安装**：源码提前下载到本地（git 仓库 + tarball）后，`--offline` 可在完全不联网的情况下安装，适合 GitHub/GitLab 访问不稳定的环境。

## 安装的软件

| 软件 | 子目录 | 来源 | 可选 |
|---|---|---|---|
| fftw（单精度） | `fftw` | tarball | |
| cfitsio（reentrant） | `cfitsio` | tarball | |
| tempo | `tempo` | git | ✓（失败仅告警） |
| tempo2 | `tempo2` | git `ipta/tempo2` | |
| pgplot | `pgplot` | git `djerius/pgplot-autotool` | ✓（失败仅告警） |
| psrchive | `psrchive` | git `gitlab.com/pulsar-astronomy/psrchive` | |
| dspsr | `dspsr` | git `gitlab.com/pulsar-astronomy/dspsr` | |
| psrcat | `psrcat` | tarball（ATNF URL `PSRCAT_URL`；本地有包时优先本地） | |
| presto | `presto` | git `scottransom/presto` | ✓（`--with-presto`） |

## 快速开始（在线）

```bash
python3 install_pulsar_stack.py --dry-run      # 先看完整计划（零副作用：不建目录、不 apt、不联网）
python3 install_pulsar_stack.py --yes          # 安装到 ~/Pulsar（默认路径）
python3 install_pulsar_stack.py --yes --prefix /opt/pulsar   # 安装路径可改（--prefix）
python3 install_pulsar_stack.py --with-presto  # 附带 presto
source ~/Pulsar/env.sh                         # 可选：env.sh 已通过 ~/.zshrc 或 ~/.bashrc 自动加载
```

## 离线安装

适合 GitHub/GitLab 访问不稳定的环境：先在能联网的时候把仓库 clone 下来、把 tarball 下载好，再用离线模式安装。

```bash
# 1. 准备（有网时做一次，路径任意）
#    - git clone 各仓库：tempo2 psrchive dspsr pgplot-autotool tempo [presto]
#      （放同一个目录，子目录名与仓库名一致；也兼容 <name>.git 或裸仓）
#    - 下载 tarball：fftw-3.2.2.tar.gz、cfitsio-3.49.tar.gz、psrcat_pkg*.tar.gz
#    - 可选：pip download -d wheels astropy==...（见 versions.env 的 PY_* pins）

# 2. 离线安装（系统构建依赖需已 apt 装好，apt-deps 会自动跳过）
#    --prefix 可改安装路径（默认 ~/Pulsar）；--wheel-dir 可选
python3 install_pulsar_stack.py --offline --yes \
    --prefix ~/Pulsar \
    --local-repos ~/pulsar-sources \
    --tarball-dir ~/pulsar-tarballs \
    --wheel-dir ~/wheels
```

离线模式行为：

- **git**：从 `--local-repos`（找不到则在 `--src-dir`）本地 `git clone` 到 `$PREFIX/src/<name>`，不执行任何 `fetch`/`clone` 网络操作。子模块（如 psrchive/dspsr 的 `.build-commons`）会从本地预下载的 checkout 直接拷贝内容。
- **pin 策略**：`versions.env` 的 pin 在本地仓库中存在则 `checkout -f`；不存在则告警并沿用本地 HEAD，`stack.lock` 记录实际构建的 resolved SHA。离线模式不会回写 `versions.env`。
- **tarball**：按 `--tarball-dir` → `--src-dir` → `~/Downloads` → 当前目录查找并复制到 `$PREFIX/src`；若配置了 `*_SHA256` 会校验；找不到则明确报错。
- **Python 包**：有 `--wheel-dir` 时强制 `--no-index --find-links`；否则可能依赖本机缓存。
- **apt-deps**：自动跳过（请提前 `apt install` 构建依赖）。

## 布局

```
$PREFIX/                      # 默认 ~/Pulsar
├── env.sh                    # source 一次配置好 PATH/LD_LIBRARY_PATH/...
├── venv/                     # Python 环境
├── .stack/  logs/  src/
├── fftw/  cfitsio/  pgplot/  tempo/  tempo2/
└── psrchive/  dspsr/  psrcat/  presto/
```

## Stage 顺序

```
preflight → apt-deps → python-venv → deps(fftw+cfitsio) → [tempo] → tempo2 → [pgplot]
         → psrchive → dspsr → psrcat → [presto] → self-check
```

## 常用选项

| 选项 | 说明 |
|---|---|
| `--prefix DIR` | 安装前缀（默认 `~/Pulsar`；优先级 `PULSAR_PREFIX` > `PSRSOFT_DIR`） |
| `--jobs N` | 并行编译数（默认 `nproc`） |
| `--without STAGE` | 跳过某 stage（可重复） |
| `--only STAGES` | 只跑指定 stage（逗号分隔，如 `tempo2,psrchive`） |
| `--pin-tempo2/psrchive/dspsr/presto REF` | 覆盖该组件的 pin |
| `--psrcat-tarball PATH` | 指定 psrcat 源码包（可选；否则自动在本地查找或从 `PSRCAT_URL` 下载） |
| `--src-dir DIR` | 源码目录（默认 `$PREFIX/src`） |
| `--offline` | 离线模式：不联网、不 apt、不 fetch，从本地预下载目录安装 |
| `--local-repos DIR` | 离线预下载的 git 仓库目录（`tempo2/`、`psrchive/`、`dspsr/`、`pgplot-autotool/`、`tempo/`、`presto/`） |
| `--tarball-dir DIR` | 源码包目录（`fftw-*.tar.gz`、`cfitsio-*.tar.gz`、`psrcat_pkg*.tar.gz`） |
| `--wheel-dir DIR` | 本地 Python wheel 目录（pip/uv 使用 `--no-index --find-links`） |
| `--python-env MODE` | Python 依赖所用的环境：`venv`（默认，创建 `$PREFIX/venv`）、`system`（用 PATH 上的 `python3`，即用户默认环境），或一个路径（python 可执行文件 / conda 环境前缀 / 已有 venv 前缀） |
| `--no-shell-rc` | 不向 shell rc 文件（`~/.zshrc` / `~/.bashrc` / fish `config.fish`）写入自动加载钩子 |
| `--dry-run` | 打印完整计划，零副作用 |
| `--yes` / `-y` | 跳过 apt 确认（非交互环境必需） |

## 备注

- 安装器默认会向用户 shell 的 rc 文件追加一段带标记的幂等代码块：zsh → `~/.zshrc`，bash → `~/.bashrc`，fish → `~/.config/fish/config.fish`（遵循 `$XDG_CONFIG_HOME`）；根据 `$SHELL` 自动判断，判断不了则看哪个 rc 文件已存在。该代码块让每个新 shell 自动加载 `$PREFIX/env.sh`（fish 则为 `env.fish`），装完即可直接在 PATH 中可用。安装器会同时生成 POSIX 语法的 `env.sh` 和 fish 语法的 `env.fish`。重复运行或更换 `--prefix` 会原地更新该块；加 `--no-shell-rc` 可关闭。
- 系统 `libfftw3-dev` 只有双精度、`libcfitsio-dev` 非 reentrant，所以 fftw/cfitsio 从源码编译进 prefix。
- dspsr 会自动应用对 psrchive ≥ 2026-05 的 API 兼容补丁（幂等，模式消失即跳过）。
- 发现 `/usr/local/cuda` 时自动启用 dspsr 的 CUDA 支持。
- `conda` 目录会从 `PATH` 剥离，避免污染 configure。
- `versions.env` 中可选的 `FFTW_SHA256` / `CFITSIO_SHA256` 可在下载/复制 tarball 时启用完整性校验。
- `python-venv` stage 会把锁定的 Python 依赖（astropy、numpy、pint-pulsar 等）装到 `--python-env` 指定的环境：
  - `venv`（默认）：创建 `$PREFIX/venv`，优先用 `uv venv`，否则 `python3 -m venv`（Debian/Deepin 需要对应 `python3.X-venv` 包，如 `apt install python3.12-venv`；在线模式 `apt-deps` 会装 `python3-venv`）。`env.sh` 会把 venv 加入 `PATH`。
  - `system`：使用 PATH 上默认的 `python3`（例如 conda 环境），把依赖 pip 安装进去；`env.sh` 导出 `PULSAR_PYTHON` 指向该解释器。
  - `/path/to/python` 或 `/path/to/env`：使用指定的已有解释器、conda 环境前缀（含 `bin/python`）或已有 venv 前缀。
  切换 `--python-env` 会改变该 stage 的 spec，`python-venv` stage 会自动重跑。
