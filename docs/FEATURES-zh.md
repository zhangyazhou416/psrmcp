# psrmcp 功能总览

[English](FEATURES.md) | 简体中文

psrmcp 把脉冲星射电天文的专业处理软件栈(**dspsr / PSRCHIVE / tempo2 / psrcat / PINT**)封装成 MCP 服务器,让 AI 助手(Claude Code、Claude Desktop 等)能直接、安全地驱动它们,完成从原始观测数据到计时分析报告的完整流程。AI 不需要记忆各软件的命令行 flag,而是调用 31 个面向任务的高层工具;所有结果结构化、可溯源。

设计原则:**面向任务、参数受控、结果结构化、全程可追溯**(架构见 [DESIGN.md](DESIGN.md),逐工具 Schema 见 [TOOLS.md](TOOLS.md))。

## 六个后端

| 后端 | 作用 |
|---|---|
| PSRCHIVE | archive 检查/加工(vap / psrstat / psrconv / pam / psredit / psrsplit / psrdiff / pdmp / psrsmooth / psrspa / rmfit / psrmodel / pac / psrstability / psrpca / psrflux / pat / psradd / paz) |
| dspsr | 原始数据(filterbank / PSRFITS)消色散折叠 |
| tempo2 | 脉冲星计时(星历、相位预测) |
| psrcat | ATNF 脉冲星星表本地查询与星历导出 |
| PINT | Python 计时拟合与残差分析 |
| PRESTO | 搜索模式流程:RFI 掩膜(rfifind)、消色散(prepdata)、周期/加速搜索(accelsearch)、单脉冲搜索(single_pulse_search)、候选折叠(prepfold) |

后端缺失时服务器不崩溃:`pulsar_environment` 逐个报告 available/reason,依赖缺失后端的工具返回 `E_ENV_MISSING` 与提示。

## 52 个工具(按处理链路分组)

**环境与数据发现**

| 工具 | 作用 |
|---|---|
| `pulsar_environment` | 六后端版本探测与可用性自检,报告 workspace/limits |
| `data_find` | 在 read_roots 白名单目录中扫描识别观测数据(filterbank / PSRFITS / archive) |

**星表与星历**

| 工具 | 作用 |
|---|---|
| `catalog_search` | 按名字/条件(p0、DM、轨道周期、流量、银纬等)/位置半径查 ATNF 星表;`fields` 可追加 psrcat 列 |
| `catalog_query` | 高级查询:直接下发原始 psrcat `-l` 表达式(白名单列上的数值条件,如 `p0 < 0.005 && s1400 > 5`);仅本地 psrcat |
| `catalog_get` | 取单颗脉冲星的完整参数行 |
| `ephemeris_export` | 导出 TEMPO/TEMPO2 格式 par 星历(本地 psrcat `-e` 完整双星模型,支持字段覆盖) |

**Archive 加工**

| 工具 | 作用 |
|---|---|
| `archive_inspect` | 头信息与维度(nbin/nchan/npol/nsubint/频带) |
| `archive_convert` | PSRFITS ↔ PSRARCHIVE ↔ filterbank 格式转换 |
| `archive_merge` | 多 archive 合并(psradd);支持 glob 模式(最多 10000 个)、`append_frequency` + `const_phase` 保持相位跨子带合并 |
| `archive_transform` ⏱ | 堆积/清理:缩通道/缩子积分/缩 bin、合并偏振、去基线、居中(pam),目标计数自动推导整数因子 |
| `archive_edit` | psredit 元数据查询/修改(名字、DM、频率、带宽、子积分 MJD 等),写入新产物 |
| `archive_split` ⏱ | psrsplit 分块:按 sub-int 数和/或通道数分组输出,每个分块都是带溯源的产物 |
| `archive_compare` | psrdiff 两档案归约卡方(加权/未加权、逐极化;可选预 scrunch 调和维度) |

**消色散**

| 工具 | 作用 |
|---|---|
| `dedisperse` ⏱ | dspsr 折叠,完整暴露 dspsr 选项集(滤波器组 `-F N:D`、GPU `-cuda`、线程、内存限制、谱峰度 RFI、循环谱、检测、折叠、时间划分、输出版本选项);DM 取自星历文件或 `dm_override`,星历可由 artifact ID 或脉冲星名自动解析;多输出 archive 全部返回 |

**搜索模式(PRESTO)**

| 工具 | 用途 |
|---|---|
| `presto_rfifind` ⏱ | 搜索模式 .fil/.fits 数据的时间/频率 RFI 掩膜(二进制 .mask + 解析后的 zap 摘要 + PS 图) |
| `presto_prepdata` ⏱ | 按给定 DM 消色散/降采样为时间序列(.dat/.sdat + .inf),可应用 mask、降采样或去零 DM |
| `presto_accelsearch` ⏱ | 时间序列的傅里叶/加速搜索;返回按 sigma 排序的候选、JSON 候选产物及用于折叠的二进制 .cand 文件 |
| `presto_single_pulse_search` ⏱ | 时间序列单脉冲搜索;返回按 sigma 排序的事件与原始 .singlepulse 表 |
| `presto_prepfold` ⏱ | 折叠原始数据或候选(accel_file + accel_cand + inf)或已知周期;返回 .pfd archive、.bestprof 统计与候选诊断图(默认 PNG,可用 `plot_format=pdf`,PS 仅在 `keep_ps=true` 时保留) |
| `presto_candidate_plot` | 从 `.pfd` 和/或 `.bestprof` 生成候选诊断 PNG/PDF:优先复用 PRESTO `.pfd.ps` 候选图,否则用 matplotlib 绘制最佳轮廓与统计信息 |
| `search_mode_process` ⏱ | 一键组合流程:rfifind -> prepdata -> accelsearch -> single_pulse_search -> prepfold 最优候选,带每步状态。省略 `dm` 为 DM 盲搜:prepsubband 扫 DM 网格(按数据头自动步长)、多 worker 并行逐 DM 搜索、按 sigma 汇总去重、折叠最优候选并生成候选图 |

**射频干扰(RFI)**

| 工具 | 作用 |
|---|---|
| `rfi_scan` | 鲁棒通道扫描(snr/off:rms/off:rsd,psrstat chan 循环) + 逐 sub-int 离群扫描(`bad_subints`) |
| `rfi_zap` | 消 RFI:通道/频段/sub-int/带边手动掩膜 + 自动算法(`psrchive_median`、`channel_median`、`tfzap`、`lawn_mow`、`snr_cutoff`、`mean_offset`;paz/psrsh) |
| `rfi_clean` | 鲁棒 RFI 清洗:跨 sub-int 逐 bin median/MAD 截断 + TSUBINT 加权平均 + 逐通道逆方差权重(或 uniform),支持 zero_channels 与 off_phase_ranges,输出单 sub-int PSRFITS |

**轮廓分析**

| 工具 | 作用 |
|---|---|
| `profile_standardize` | 归一化/对齐到标准轮廓,输出轮廓图 |
| `profile_measure` | SNR、W50/W10 脉宽、峰值流量等测量,附 matplotlib 轮廓图 |
| `profile_optimize` ⏱ | pdmp 搜索最优周期与 DM(以 S/N 最大为准),报告改正量与误差,输入只读 |
| `profile_smooth` ⏱ | psrsmooth 自适应去噪(sinc/wavelet),用于 TOA 提取或计时之前;输出为新产物 |
| `single_pulse_analyze` ⏱ | psrspa 单脉冲分析:相位分辨流量/偏振直方图(每相位 bin 一个,打包为单个文本 artifact)、相位区间最大振幅、巨型脉冲搜索 |
| `dynamic_spectra` ⏱ | psrflux 逐脉冲流量动态谱(sub-int x 通道 ASCII 表)——调制指数与脉冲能量研究的基础数据 |
| `rotation_measure_fit` ⏱ | rmfit 旋转测量拟合(暴力搜索/双半频带精化/Noutsos+2008 二次法),需已校准数据,可写出 RM 改正后的 archive |
| `rvm_fit` | psrmodel 旋转矢量模型拟合:alpha/beta 或 zeta/psi0/phi0 与卡方;可指定包含/排除相位范围;可选 PA 或 Q/U 残差表 |
| `polarization_calibrate` ⏱ | pac 偏振(+流量)定标:匹配 PolnCal/FluxCal 扫描或直接应用 pcm/pacv 模型解;SingleAxis/Polar/Reception 模型,匹配判据可放宽 |
| `calibrator_database` ⏱ | pac 定标器数据库摘要(database.txt),由定标器扫描构建,条目索引后内联返回 |
| `profile_stability` ⏱ | psrstability 滑动均值稳定性研究(逐 sub-int 分块,配合 archive_split);`turns` 之后每块产出一个平均剖面 artifact |
| `profile_pca` ⏱ | psrpca 对逐 sub-int 剖面差异做特征分解(对标准轮廓);差异/特征向量 archive 与特征值表 |

**组合管线**

| Tool | Purpose |
|---|---|
| `pipeline_reduce` ⏱ | 一次调用完成归约:inspect -> 折叠(dspsr)-> RFI 扫描/自动消噪 -> 标准轮廓 -> 测量;逐步报告状态与产物,失败时保留已完成步骤以便重试 |
| `pipeline_timing` ⏱ | 多档案计时流水线:星历 -> 标准轮廓 -> 每档案 pat TOA 提取 -> toa_merge -> timing_fit -> timing_diagnose;单档案失败可容忍 |
| `workflow_run` ⏱ | 通用有序多工具工作流:步骤间用 ${id.path} 占位符串接产物/结果;`foreach` 支持 `parallel=true` + `max_concurrency` 及逐项 `steps` 子工作流;失败即中止链条,已完成步骤仍保留 |
| 过程记录 | 每次工具调用自动镜像到按数据集分目录的可读过程目录(`process_dir`,树形 `processed/<数据集编码>_<数据集>/<会话>/`(位于工作区 workspace 内)——数据集为本次调用的数据文件(同一目录下的不同文件,如 J0437-4715.dada 与 uwl_190415_081128_20.sf,各自独立),批处理/目录/glob 引用则以目录为数据集;每个数据集独占一棵树;调用引用其他数据集时自动切换并附带提示 `W_PROCESS_DATA_CHANGE`;仅引用 `art_*` 产物的调用回到产生它的数据集目录;`process_dir_unique=false` 保持单一固定目录;`process_dir_reuse_s`(默认 6 小时)内有写入的会话子层会被沿用,服务重启/子代理不再新开;`process_dir_new` 为当前数据集另起新子层):`summary.md`、`structure.md`、`process.jsonl`、`steps/NNN_<tool>.md`、`scripts/` 按流水线阶段拆分的可复现脚本(merge/scan/zap/clean/transform/compare/verify;`run_flow.py` 顺序运行,`--skip-verify` 跳过元数据校验)、`artifacts/` 可读文件名软链接、`work/` 临时目录软链接与 `reproduction.sh`(路径引用 `processed/` 软链接,不暴露内部 ID) |
| `workflow_resume` ⏱ | 从失败/跳过的步骤继续已停止的 workflow_run,保留已完成结果;step_args 可在续跑前为某步骤合并新参数 |
| `plan_processing` | 专家规划器:检查输入并为目标(fold/reduce/timing/polarization/…)返回可直接执行的 workflow_run 步骤计划,附理由、校验点与建议 |
| `quality_check` | archive 质量评估:S/N、维度、RFI 离群比例、标准轮廓卡方、par DM 一致性、TOA 数;返回问题与下一步建议 |
| `session_summary` | 会话总览:artifact 计数/最近列表与溯源、可复用最新产物、最近调用、规则化下一步建议 |

**计时**

| 工具 | 作用 |
|---|---|
| `toa_extract` ⏱ | pat 批量提取 TOA(自动生成标准轮廓),输出 .tim 与 .par 产物 |
| `toa_merge` | 多个 TEMPO .tim 合并为一个按 MJD 排序的 .tim 产物 |
| `timing_fit` ⏱ | PINT 加权拟合(1/σ² 或 uniform),输出参数表、reduced χ²、WRMS、残差图与拟合后 par |
| `timing_diagnose` | 残差诊断:离群 TOA(基于 MAD)、reduced χ² 高/低、JUMP 参数存在性、DM 信息、分布偏度/峰度,并给出处理建议 |
| `compare_timing_models` ⏱ | 同一 par/tim 分别用 PINT 与 tempo2 拟合,比较后端统计量、共有参数差异(PINT − tempo2)与残差 |

**产物与任务管理**

| 工具 | 作用 |
|---|---|
| `artifact_list` | 列出 workspace 产物(支持按 kind 过滤) |
| `artifact_delete` | 删除产物(移入保留 7 天的回收站;仍有后代引用的父产物受保护) |
| `job_get` | 查询异步任务状态/结果（`wait_s` 可阻塞等待完成） |
| `job_cancel` | 取消运行中的任务(进程组级) |

⏱ = 长任务:超过阈值自动转异步(返回 `job_id` 轮询),支持取消,状态 SQLite 持久化,服务器重启后 working → interrupted。

## 工程特性

- **产物溯源**:每个结果都是 `art_xxx` 产物,记录 sha256、完整 provenance(命令 argv、参数、后端版本、父子谱系),工具间用 artifact ID 串流水线。
- **调用流程与可复现命令**:每次工具响应末尾都附终端友好的纯文本 `调用流程` 流程(📥 输入 → ⚙️ 工具 · 后端 → 📤 输出/结果),并有始终存在的 `复现命令` 段落逐条列出实际执行的 shell 命令行(argv、工作目录、环境变量、退出码、耗时;未执行外部命令时明确说明),用户可手动复现任意一步;`处理流程` 步骤图逐步展示每步做了什么(工具、结果摘要、关键参数),会话级时间顺序视图与步骤图见 `pulsar://calls` 资源;流程图标签跟随 `server.language`/`PSRMCP_LANG`(auto/zh/en,默认按 locale),语言不一致时由客户端翻译为用户语言。
- **安全沙盒**:路径白名单(拒 `..`/控制字符/symlink 逃逸)、命令只走 argv 数组不进 shell、rlimits、超时先 SIGTERM 后 SIGKILL 进程组、stderr 尾部落 log 产物。
- **结构化输出**:每个工具返回 Markdown 摘要(content)+ 结构化 JSON(structuredContent);错误统一信封 `code/message/hint/retryable/log_artifact_id`,不暴露裸 traceback。
- **绘图**:所有图走 Python matplotlib,以 PNG plot artifact 交付(轮廓、残差等),无 PGPLOT 依赖。
- **资源与提示**:`pulsar://environment`(与工具一致的运行环境快照)、`pulsar://docs/reduction`(标准处理流程);5 个预设 prompt:观测流程、计时分析、RFI 诊断、星表转星历、计时模型对比。
- **配置**:`--init-config` 生成 TOML 模板(五段:server/data/backends/catalog/limits),环境变量 `PSRMCP_CONFIG` 指定路径;stdio 冷启动无 shell 环境也可用绝对路径直接配置后端。

## 一次完整处理链

对 AI 说"处理这批观测数据",它可以自主完成:

```
pulsar_environment   确认后端可用
data_find            找到 ws/synth.fil
ephemeris_export     查 psrcat 取 J0437-4715 的完整 par 星历
dedisperse           dspsr 消色散折叠(-E 星历生成相位预测器)
rfi_zap              剔除干扰通道
profile_standardize  建立标准轮廓(SNR 133.9)
toa_extract          提取 128 个 TOA
timing_fit           PINT 拟合,得 reduced χ² 与残差图
timing_diagnose      诊断:离群 TOA、是否需要 DMX/JUMP
```

每一步的产物(archive、.tim/.par、图、日志)都带 provenance,可回溯、可复现。

## 相关文档

- [TUTORIAL.md](TUTORIAL.md) — 使用教程(从安装到完整处理链实战)
- [DESIGN.md](DESIGN.md) — 架构与执行模型
- [TOOLS.md](TOOLS.md) — 52 个工具的完整 JSON Schema 契约
- [INSTALL.md](INSTALL.md) — 软件栈一键安装
