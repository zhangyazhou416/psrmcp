# psrmcp

[English](README.md) | 简体中文

把脉冲星天文软件链(dspsr / psrchive / tempo2 / psrcat / PINT,可选 PRESTO 搜索模式流程)封装成 MCP(Model Context Protocol)Server:面向任务的工具、参数受控、结果结构化、全程可追溯。

仓库:<https://github.com/zhangyazhou416/psrmcp>

- 功能总览:[docs/FEATURES-zh.md](docs/FEATURES-zh.md)(能做什么、52 个工具一览)
- 使用教程:[docs/TUTORIAL-zh.md](docs/TUTORIAL-zh.md)(安装配置、接入客户端、完整处理链实战)
- 设计方案:[docs/DESIGN-zh.md](docs/DESIGN-zh.md)
- 工具契约:[docs/TOOLS-zh.md](docs/TOOLS-zh.md)(52 个工具的输入/输出 Schema)
- 一键安装脉冲星软件栈(独立仓库):[pulsar-installer](https://github.com/zhangyazhou416/pulsar-installer) —— 还没安装脉冲星软件的,可以用它把整套软件(dspsr / psrchive / tempo2 / pgplot / psrcat / ...)从源码一键装进 `~/Pulsar`

## 为什么需要 psrmcp?

同一个问题——「*周期 < 5ms 且 DM > 200 的脉冲星有几颗?*」——分别问带联网搜索的通用大模型,和接入 psrmcp 的 Claude Code:

| | 通用大模型(联网搜索) | Claude Code + psrmcp |
|---|---|---|
| 回答 | 「无法给出一个确切的数字」,并建议你自己去查 ATNF 星表 | **54 颗**——本地星表实查,全量返回,无截断 |
| 依据 | 散落在各论文/网页里的零星个例 | 回答时现场执行的星表查询 |
| 后续价值 | — | 按族群分解(Terzan 5 内 32 颗、银道面巡天 9 颗…)、极端值(最快 1.4 ms、DM 最高 540)、天体物理解读 |

| 通用大模型(联网搜索) | Claude Code + psrmcp |
|:---:|:---:|
| <img src="docs/images/query-deepseek-zh.png" alt="DeepSeek:无法给出确切数字,建议自查 ATNF" width="400"/> | <img src="docs/images/query-psrmcp-zh.png" alt="psrmcp:54 颗,含族群分解与极端值" width="430"/> |

差别不在模型聪明程度,而在**答案从哪来**:从训练记忆里回忆(冻结、无法核实、冷门对象必错),还是通过契约测试过的工具现场查询真实星表——领域 CLI 知识(旗标、列名、文件格式)已经提前编码在工具层里。

### psrmcp 与临时 CLI / Python 脚本的对比

强模型配合 Bash 和原生脉冲星软件栈，通常能一次性完成任务——例如现场写 astropy/PSRCHIVE 脚本完成离群裁剪、重新加权通道并调用 `psradd`。psrmcp 并不替代这种原始能力，而是让工作**可复现、可审计、更安全，并能跨模型/客户端稳定复用**：

- **可复现与可追溯**：精确 argv、工作目录、环境变量、退出码、耗时、后端版本、参数快照、artifact 的 sha256 与父子关系、终端 `调用流程` / `复现命令` / `处理流程` 输出、`pulsar://calls`，以及可 `workflow_resume` 续跑的持久化 `workflow_run` 状态。
- **安全边界**：`read_roots` 白名单、禁止 shell（仅 argv 数组）、绝不覆盖输入、不可变 workspace artifact、配额/rlimit/超时/取消处理、回收站式删除。临时脚本可能写到任意目录或误改原始数据。
- **固化领域知识**：52 个严格 schema 校验的工具与统一错误/警告、经实测的 PSRCHIVE/dspsr/tempo2/PINT 参数契约、专家工具（`plan_processing`、`quality_check`、`session_summary`、`pipeline_reduce`、`pipeline_timing`、`compare_timing_models`）和可复用的 RFI 函数（`rfi_scan`、`rfi_zap`、`rfi_clean`），不必为每个数据集硬编码掩膜或相位窗口。
- **异步任务与并发**：持久化 SQLite 任务队列、`job_get(wait_s=...)`、取消、进度、并行探测/扫描/拟合——临时脚本难以稳定实现。
- **跨客户端一致性与回归保障**：任何 MCP 客户端/模型获得相同契约、资源和 prompt；schema 契约、单元测试和 golden workflow 测试守护行为。

**客观边界**：对于一次性、高度定制的研究代码（任意改写 FITS 字段、探索性算法），直接 CLI/Python 往往更快更灵活，强模型甚至完全不需要 MCP。psrmcp 的优势在反复处理、大量档案/多步骤、共享复现、非专家用户、敏感数据或自动化系统场景下才充分体现。详见 [docs/DESIGN-zh.md](docs/DESIGN-zh.md) 第 1.4 节。

## 可视化示例

除 PRESTO 候选/掩膜图由 PRESTO 生成 PostScript 后用 Ghostscript + pdftoppm 转为 PNG 或 PDF（默认 PNG，PS 仅 `keep_ps=true` 或转换失败时保留）外，其余绘图均在工具内部由 matplotlib 完成（无 PGPLOT 依赖）；每张图都作为带 provenance 的 workspace plot artifact 交付。支持 PNG / PDF（轮廓类图还支持 SVG）。

### 支持的图像类型

| 工具 | 图像 artifact |
|---|---|
| `profile_measure` | 单轮廓/相位-频率图；多子带网格或分图（PNG/PDF/SVG）；极化轮廓图 |
| `rfi_clean` | 消除 RFI 前后脉冲轮廓对比图 |
| `profile_measure(compare_archive=...)` / `archive_compare` | 归一化轮廓叠加 + 差值轮廓；相位-频率差值图 |
| `single_pulse_analyze` | 单脉冲栈（叠加检测到的脉冲）；直方图/PA 散点图 |
| `dynamic_spectra` | 时间-频率动态谱 + 平均谱 |
| `rvm_fit` / `rotation_measure_fit` / `polarization_calibrate` | 极化轮廓 + RVM 曲线与 PA 残差；PA–λ² RM 拟合；定标后极化轮廓 |
| `profile_pca` / `profile_stability` | 本征值谱 + 分解图；累积轮廓热图 + RMS 曲线 |
| `timing_fit` / `timing_diagnose` | 残差诊断图：残差–MJD、残差–频率、残差直方图（支持 prefit/postfit 叠加） |
| `quality_check` | 紧凑指标表 + issue 摘要 |
| `rfi_scan` | RFI 通道掩码图 |
| `presto_prepfold` / `presto_candidate_plot` / `search_mode_process` | PRESTO 候选诊断图（时间-相位、频率-相位、子带/轮廓面板；PostScript 经 Ghostscript 转 PNG，另保留 `.ps` artifact） |

### 多子带轮廓图

`profile_measure(plot_type="subbands")` 为每个子带绘制一个面板——上方脉冲轮廓条，下方 afmhot 相位-频率图。支持合并网格或分开多图、共享色标、通道权重叠加、相位/off-pulse 区间、标准轮廓叠加、S/N 与 FWHM 标注。

| 多子带合并网格 | 单个子带细节 |
|:---:|:---:|
| <img src="docs/images/subbands_combined.png" alt="多子带合并网格图" width="620"/> | <img src="docs/images/subband_single.png" alt="单个子带面板" width="300"/> |
| 所有子带画在同一张网格图里 | S/N、FWHM 与通道权重叠加 |

### 极化、RFI 前后对比与单脉冲图

| 极化轮廓 + RVM 拟合<br/>`rvm_fit` / `profile_measure(plot_type="polarization")` | 消除 RFI 前后轮廓对比<br/>`rfi_clean` |
|:---:|:---:|
| <img src="docs/images/polarization_rvm.png" alt="极化轮廓与 RVM 拟合" width="400"/> | <img src="docs/images/rfi_before_after.png" alt="RFI 清洗前后轮廓对比" width="400"/> |
| Stokes I/Q/U/V/L、PA 曲线、RVM 拟合与 PA 残差 | 峰值归一化的前后轮廓（蓝色虚线=清洗前，红色实线=清洗后） |

| 单脉冲栈<br/>`single_pulse_analyze` | 动态谱<br/>`dynamic_spectra` |
|:---:|:---:|
| <img src="docs/images/pulse_stack.png" alt="单脉冲栈与脉冲检测" width="400"/> | <img src="docs/images/dynamic_spectrum.png" alt="动态谱热图与平均谱" width="400"/> |
| 子积分-相位热图，叠加检测到的脉冲/最大振幅 | 子积分-频率热图与时间平均谱 |

### 分析类图

| Profile PCA<br/>`profile_pca` | 计时残差诊断<br/>`timing_fit` / `timing_diagnose` |
|:---:|:---:|
| <img src="docs/images/profile_pca.png" alt="PCA 本征值谱与分解图" width="420"/> | <img src="docs/images/timing_residuals.png" alt="计时残差诊断" width="420"/> |
| 本征值谱、累计占比与分解系数 | 残差–MJD、残差–频率与残差直方图 |

<p align="center">
  <img src="docs/images/quality_check.png" alt="质量检查摘要" width="760"/><br/>
  <sub><b>质量检查摘要</b> — 紧凑指标表与按严重级别着色的 issue 列表</sub>
</p>

> 示例图在适用处使用真实 J0332+5434 多子带（4532–7732 MHz，NANSHAN）数据；RFI 前后对比与直方图示例使用合成数据作示意。

## 快速开始

### 1. 安装

```bash
pip install psrmcp        # Python ≥ 3.12,库 + psrmcp 命令行入口
# 或独立安装 CLI,不碰当前 Python 环境:
uv tool install psrmcp    # 或 pipx install psrmcp
```

### 2. 生成配置

```bash
psrmcp --init-config ~/.psrmcp.toml    # 写入默认配置模板;文件已存在时不覆盖
```

服务器默认就会读取 `~/.psrmcp.toml`,**无需设置任何环境变量**(只有用其他路径时才需要 `PSRMCP_CONFIG=<path>` 或 `--config <path>`)。启动前值得先改两处:

- `[data] read_roots` — 允许服务器读取的数据目录白名单;
- `[backends]` — dspsr / tempo2 / psrcat 等的绝对路径(装完下面的软件栈后按 `~/Pulsar/env.sh` 与 `selfcheck.json` 填写;若命令已在 `PATH` 里,保持默认值即可)。

### 3. 接入 MCP 客户端

**Claude Code** 一条命令接入:

```bash
claude mcp add psrmcp -s user -- psrmcp
```

**OpenAI Codex CLI**:

```bash
codex mcp add psrmcp -- psrmcp
```

等价于直接写进 `~/.codex/config.toml`:

```toml
[mcp_servers.psrmcp]
command = "psrmcp"
```

**其他客户端**(Claude Desktop 等)用通用 JSON 配置:

```json
{
  "mcpServers": {
    "psrmcp": {
      "command": "psrmcp"
    }
  }
}
```

> - 若装在虚拟环境,把 `command` 换成 `<venv>/bin/psrmcp` 的绝对路径。
> - psrmcp 只提供 stdio 传输,客户端会在本机拉起进程,因此要在**数据所在的服务器**上运行客户端(SSH 进去)。
> - 自定义配置路径:JSON 里加 `"env": {"PSRMCP_CONFIG": "/path/to/psrmcp.toml"}`(Claude Code 用 `-e PSRMCP_CONFIG=...`),Codex 的 TOML 里写 `env = { PSRMCP_CONFIG = "/path/to/psrmcp.toml" }`。

### 4. 安装脉冲星软件栈(可选)

不装也能启动:后端缺失时服务器会优雅降级,并在 `pulsar_environment` 里逐项说明原因。

还没安装脉冲星软件的,可以参考 [pulsar-installer](https://github.com/zhangyazhou416/pulsar-installer) —— 一键源码编译安装整套软件(dspsr / psrchive / tempo2 / tempo / pgplot / psrcat / fftw / cfitsio,可选 presto),装进 `~/Pulsar`,支持版本锁定、断点续跑和离线安装:

```bash
git clone https://github.com/zhangyazhou416/pulsar-installer.git
cd pulsar-installer
python3 install_pulsar_stack.py --dry-run   # 先看完整计划,零副作用
python3 install_pulsar_stack.py --yes       # 全栈源码编译进 ~/Pulsar
# 可选:加 --with-presto 连 PRESTO 一起装
```

装完后把 `$PREFIX/env.sh` 与 `selfcheck.json` 里的绝对路径填进配置的 `[backends]`(无需 source env.sh)。

### 从源码运行(uv)

```bash
uv sync
uv run psrmcp --init-config ~/.psrmcp.toml
```

客户端指向 uv 启动:

```json
{
  "mcpServers": {
    "psrmcp": {
      "command": "uv",
      "args": ["--directory", "/path/to/psrmcp", "run", "psrmcp"]
    }
  }
}
```

### 小模型部署(可选,`model_profile = "small"`)

标准模式(默认)面向顶级模型,暴露全部 52 个工具与完整指令。部署小模型时在配置里开启小模型模式即可,无需改客户端:

```toml
[server]
model_profile = "small"
```

- **能力与标准模式完全一致**:全部 52 个工具和全部参数都保留(小模型同样可以直接调用 `archive_merge`、`archive_transform`、`rfi_clean` 等任何工具),另外新增一个极简的 `run_plan(plan_id)`,用于执行 `plan_processing` 给出并经用户确认的方案;
- **把判断放在服务端**:`plan_processing` 一次调用即可完成意图匹配(同义词、否定、复合目标)、数据检查,并返回可直接展示的 `plan_text`;单工具请求(合并、格式转换、拆分)直接给出精确的工具调用(`direct_tool` / `direct_args`),不会给出错误的多步方案;
- **指令更短**:服务端指令约 2k 字符,只保留"问方案 → `plan_processing` → 展示 `plan_text` → 确认 → `run_plan` → `quality_check`"主线;
- **报错即可改**:工具名或参数写错时,错误信息列出最接近的名字、全部错误和可选值,一次即可改对。

## 开发

```bash
uv run pytest -q                        # 单元测试(不需要安装任何后端)
PSRMCP_CONTRACT=1 uv run pytest tests/contract   # 契约测试(需要已安装软件栈)

# golden 工作流回归:固定数据 + 期望约束(离线场景总会运行)
PSRMCP_GOLDEN_ARCHIVE=/path/to/archive.ar \
  PSRMCP_GOLDEN_PAR=/path/to/pulsar.par PSRMCP_GOLDEN_COMPARE=1 \
  uv run pytest tests/golden -q
```

golden 环境变量:`PSRMCP_GOLDEN_ARCHIVE`(必填,折叠后的 archive)、`PSRMCP_GOLDEN_PAR`(可选,启用 `pipeline_timing` 场景)、`PSRMCP_GOLDEN_COMPARE=1`(可选,同时运行 PINT 与 tempo2 对比)、`PSRMCP_CONFIG`(可选,默认 `~/.psrmcp.toml`)。

## 发布到 PyPI

CI 自动发布(PyPI Trusted Publishing / OIDC,CI 中无长期凭据):[.github/workflows/publish.yml](.github/workflows/publish.yml)。

```bash
git tag v0.1.0 && git push origin v0.1.0    # 打 tag 即构建并上传(tag 与 version 保持一致)
```

首次发布前需在 pypi.org 登记 pending publisher(Owner `zhangyazhou416`、Repository `psrmcp`、Workflow `publish.yml`),见 workflow 文件顶部注释。手动发布:`uv build && uv publish`。

## 状态

v0.1.8 — MVP(Phase 0–2):环境自检、数据发现、星表查询、archive 检查/转换/合并、消色散、质量优先 RFI、标准轮廓、TOA、PINT 计时拟合与诊断。近期增强:模糊意图匹配与快速方案、可操作的报错、按阶段拆分的可复现处理脚本,以及面向小模型的全功能 `model_profile = "small"`。

## 许可

[MIT](LICENSE)
