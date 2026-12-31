# 脉冲星数据处理 MCP Server 工具契约

[English](TOOLS.md) | 简体中文

- 文档版本：v0.1
- 日期：2026-10-17
- 配套文档：[DESIGN.md](./DESIGN.md)
- MCP 协议：2026-07-28
- Schema 方言：JSON Schema Draft 2020-12
- 状态：设计草案，尚未实现

---

## 1. 通用约定

### 1.1 命名与单位

- 工具名、参数名统一使用 `snake_case`
- 所有输入对象设置 `additionalProperties: false`
- 数值字段在名称中携带单位：
  - 时间：`_s`、`_ms`、`_us`
  - 频率：`_mhz`
  - 角度：`_deg`
  - 时间坐标：`_mjd`
  - 大小：`_bytes`
- 未注明时间系统的 MJD 默认是 UTC
- 时间字符串使用 RFC 3339 / ISO 8601
- 文本字段设置合理的 `minLength` / `maxLength`，拒绝控制字符

### 1.2 路径与 ID

- `artifact_id`：`art_` 前缀，工作区内的不可变产物
- `job_id`：`job_` 前缀，异步任务
- `archive`、`par`、`tim` 等参数可以接受：
  - artifact ID
  - 配置的 `read_roots` 下的相对路径
- 当相对路径可能匹配多个 root 时，用可选的 `root` 参数指定
- 绝对路径仅在 `allow_absolute_paths = true` 时接受，且仍必须位于白名单内
- `output_name` 只是人类可读标签，服务器生成唯一路径，不覆盖已有产物
- 路径参数禁止包含 `..`、控制字符、NUL

### 1.3 Tool 结果封装

MCP `tools/call` 返回：

```json
{
  "content": [
    {"type": "text", "text": "简短的人类可读摘要"}
  ],
  "structuredContent": {
    "result_type": "completed"
  },
  "isError": false
}
```

约定：

- `content`：Markdown 摘要，便于直接展示
- **调用流程与复现**：每条响应（成功或错误）末尾都追加终端友好的纯文本三段式 `**调用流程**` 箭头链 —— 📥 输入 → ⚙️ 工具 · 后端 → 📤 产物 / 📊 结果 / ❌ 错误 —— **并且**追加 `**复现命令**` 段落，逐条列出精确的 shell 命令行 —— 绝对 argv、工作目录、环境变量覆盖、退出码与耗时 —— 任何一步都能手动复现；未执行外部命令或异步任务仍在运行时，该段落会明确说明原因而非省略。工作区临时目录下的路径是输入副本，会附替换说明；异步任务完成后通过 `job_get` 报告其命令。末尾再附 `**处理流程**` 段落——逐步纯文本流程：①、②、③ …… 每一步写明执行的工具、做了什么（结果摘要，如“标记 11 个可疑通道”）以及关键参数；失败步骤标 ❌，一眼看出每步做了什么、在哪一步中断。流程图标题与标签会本地化：`server.language`（`auto` = `PSRMCP_LANG` 环境变量，否则取进程 locale；可选 `zh`/`en`）选择中/英文；客户端被要求在语言不一致时把标签翻译成用户提问的语言，同时保持命令/路径/ID 不变。会话级视图（按时间顺序的调用、紧凑输入/输出与步骤图）可从 `pulsar://calls` 资源读取
- `structuredContent`：严格符合本文件的 `outputSchema`
- 图像通过 `content` 中的 `image` block 或 `resource_link` 返回
- 错误时 `isError: true`，`structuredContent.error` 为 `ErrorBody`
- 不在错误信息中返回完整 stderr；完整日志放入 `log_artifact_id`

### 1.4 长任务

可能耗时较长的工具支持 `execution_mode`：

- `auto`（默认）：以后台任务方式执行，最多等待 `long_job_threshold_s`（默认 30 秒）；窗口内完成则直接返回结果，否则返回 `accepted` + `JobRef`，任务继续在后台运行
- `sync`：同步等待，超过 `job_timeout_s` 返回 `E_TIMEOUT`
- `async`：立即返回 `result_type: "accepted"` 和 `JobRef`

异步结果有两种承载方式：

1. **MCP Tasks 扩展可用**：协议层返回 `CreateTaskResult`，客户端通过 `tasks/get`、`tasks/cancel` 操作；最终 `result` 使用本文件的 completed schema
2. **Tasks 扩展不可用**：工具返回 `accepted` + `JobRef`，客户端用 `job_get` / `job_cancel` 轮询和取消

`JobRef.status`：

- `queued`
- `working`
- `input_required`
- `completed`
- `failed`
- `cancelled`
- `interrupted`（服务重启后本地进程丢失）

### 1.5 错误处理

错误结果：

```json
{
  "isError": true,
  "structuredContent": {
    "result_type": "failed",
    "error": {
      "code": "E_EPHEMERIS_MISMATCH",
      "message": "Ephemeris source J0437-4715 does not match archive source J1744-1134",
      "hint": "请提供与观测匹配的 .par 文件，或显式设置 dm_override",
      "retryable": false,
      "details": {},
      "log_artifact_id": "art_..."
    }
  }
}
```

原则：

- 错误码稳定，不随实现细节变化
- `retryable` 明确告诉客户端是否值得重试
- 用户可修复的问题必须给出 `hint`
- 科学数据不匹配属于错误，不静默继续

---

## 2. 公共类型

以下 `$defs` 由所有工具 schema 引用。实现时可用 Pydantic 模型生成并展开，文档中用 `$ref` 表示。

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/common.json",
  "$defs": {
    "ArtifactRef": {
      "type": "object",
      "required": [
        "artifact_id",
        "kind",
        "format",
        "size_bytes",
        "sha256",
        "created_at",
        "provenance"
      ],
      "properties": {
        "artifact_id": {
          "type": "string",
          "pattern": "^art_[A-Za-z0-9_-]{8,64}$"
        },
        "kind": {
          "enum": [
            "archive",
            "ephemeris",
            "tim",
            "par",
            "profile",
            "mask",
            "plot",
            "residuals",
            "log",
            "catalog",
            "json",
            "other"
          ]
        },
        "format": {"type": "string", "minLength": 1},
        "path": {
          "type": "string",
          "description": "工作区相对路径；客户端不应假设该路径可直接访问"
        },
        "size_bytes": {"type": "integer", "minimum": 0},
        "sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
        "created_at": {"type": "string", "format": "date-time"},
        "parents": {
          "type": "array",
          "items": {"type": "string"},
          "default": []
        },
        "provenance": {"$ref": "#/$defs/Provenance"}
      },
      "additionalProperties": false
    },

    "Provenance": {
      "type": "object",
      "required": [
        "tool",
        "tool_version",
        "backend",
        "params",
        "started_at",
        "duration_s"
      ],
      "properties": {
        "tool": {"type": "string"},
        "tool_version": {"type": "string"},
        "backend": {"type": "string"},
        "backend_version": {"type": ["string", "null"]},
        "params": {"type": "object", "additionalProperties": true},
        "command": {
          "type": "array",
          "items": {"type": "string"}
        },
        "input_hashes": {
          "type": "object",
          "additionalProperties": {
            "type": "string",
            "pattern": "^[a-f0-9]{64}$"
          }
        },
        "started_at": {"type": "string", "format": "date-time"},
        "duration_s": {"type": "number", "minimum": 0}
      },
      "additionalProperties": false
    },

    "Warning": {
      "type": "object",
      "required": ["code", "message", "severity"],
      "properties": {
        "code": {"type": "string", "pattern": "^W_[A-Z0-9_]+$"},
        "message": {"type": "string"},
        "severity": {"enum": ["info", "warning", "error"]},
        "details": {"type": "object", "additionalProperties": true}
      },
      "additionalProperties": false
    },

    "JobRef": {
      "type": "object",
      "required": ["job_id", "status", "phase", "progress", "created_at"],
      "properties": {
        "job_id": {
          "type": "string",
          "pattern": "^job_[A-Za-z0-9_-]{8,64}$"
        },
        "status": {
          "enum": [
            "queued",
            "working",
            "input_required",
            "completed",
            "failed",
            "cancelled",
            "interrupted"
          ]
        },
        "phase": {"type": "string"},
        "progress": {"type": "number", "minimum": 0, "maximum": 1},
        "message": {"type": "string"},
        "created_at": {"type": "string", "format": "date-time"},
        "started_at": {
          "type": ["string", "null"],
          "format": "date-time"
        },
        "finished_at": {
          "type": ["string", "null"],
          "format": "date-time"
        },
        "result": {"type": ["object", "null"]},
        "error": {
          "anyOf": [
            {"$ref": "#/$defs/ErrorBody"},
            {"type": "null"}
          ]
        }
      },
      "additionalProperties": false
    },

    "ErrorBody": {
      "type": "object",
      "required": ["code", "message", "retryable"],
      "properties": {
        "code": {
          "enum": [
            "E_CONFIG",
            "E_ENV_MISSING",
            "E_INVALID_INPUT",
            "E_NOT_FOUND",
            "E_PATH_DENIED",
            "E_FORMAT_UNSUPPORTED",
            "E_SOURCE_MISMATCH",
            "E_EPHEMERIS_MISMATCH",
            "E_OUTPUT_CONFLICT",
            "E_PROCESS_FAILED",
            "E_TIMEOUT",
            "E_CANCELLED",
            "E_QUOTA_EXCEEDED",
            "E_TASK_NOT_FOUND",
            "E_JOB_NOT_RUNNING",
            "E_VERSION_INCOMPATIBLE",
            "E_INTERNAL"
          ]
        },
        "message": {"type": "string"},
        "hint": {"type": "string"},
        "retryable": {"type": "boolean"},
        "details": {"type": "object", "additionalProperties": true},
        "log_artifact_id": {"type": "string"}
      },
      "additionalProperties": false
    },

    "BackendInfo": {
      "type": "object",
      "required": ["available"],
      "properties": {
        "available": {"type": "boolean"},
        "path": {"type": ["string", "null"]},
        "version": {"type": ["string", "null"]},
        "reason": {
          "type": ["string", "null"],
          "description": "不可用时的原因"
        },
        "capabilities": {
          "type": "array",
          "items": {"type": "string"},
          "default": []
        }
      },
      "additionalProperties": false
    },

    "CatalogRecord": {
      "type": "object",
      "required": ["name", "ra_deg", "dec_deg", "p0_s", "dm"],
      "properties": {
        "name": {"type": "string"},
        "aliases": {
          "type": "array",
          "items": {"type": "string"},
          "default": []
        },
        "ra_deg": {"type": "number", "minimum": 0, "maximum": 360},
        "dec_deg": {"type": "number", "minimum": -90, "maximum": 90},
        "p0_s": {"type": "number", "exclusiveMinimum": 0},
        "f0_hz": {"type": ["number", "null"]},
        "p1": {"type": ["number", "null"]},
        "dm": {"type": "number", "minimum": 0},
        "binary": {"type": "boolean"},
        "binary_model": {"type": ["string", "null"]},
        "observatory": {"type": ["string", "null"]},
        "catalog_version": {"type": "string"},
        "extra_fields": {
          "type": "object",
          "additionalProperties": true,
          "default": {},
          "description": "通过 catalog_search.fields / catalog_query.columns 请求的额外 psrcat 列，键为 psrcat 列名（age、bsurf、pb、s1400、gb 等）"
        }
      },
      "additionalProperties": false
    },

    "CatalogMeta": {
      "type": "object",
      "required": ["source", "version", "retrieved_at", "mode"],
      "properties": {
        "source": {"type": "string"},
        "version": {"type": "string"},
        "retrieved_at": {"type": "string", "format": "date-time"},
        "mode": {"enum": ["local", "online", "cache"]}
      },
      "additionalProperties": false
    },

    "AsyncAccepted": {
      "type": "object",
      "required": ["result_type", "job"],
      "properties": {
        "result_type": {"const": "accepted"},
        "job": {"$ref": "#/$defs/JobRef"}
      },
      "additionalProperties": false
    }
  }
}
```

---

## 3. 错误码

| 错误码 | 含义 | 可重试 | 典型处理 |
|---|---|---|---|
| `E_CONFIG` | 配置无效或缺失 | 否 | 修正配置文件并重启 |
| `E_ENV_MISSING` | 后端二进制/Python 包不可用 | 否 | 安装或启用对应后端 |
| `E_INVALID_INPUT` | Schema 或语义校验失败 | 否 | 修正参数 |
| `E_NOT_FOUND` | artifact、文件、脉冲星不存在 | 否 | 检查 ID、路径或名称 |
| `E_PATH_DENIED` | 路径不在白名单内 | 否 | 使用允许的 data root |
| `E_FORMAT_UNSUPPORTED` | 数据格式或版本不支持 | 否 | 转换格式或启用对应后端 |
| `E_SOURCE_MISMATCH` | 输入数据源名不一致 | 否 | 确认输入是否属于同一脉冲星 |
| `E_EPHEMERIS_MISMATCH` | ephemeris 与观测不匹配 | 否 | 提供正确的 `.par` |
| `E_OUTPUT_CONFLICT` | 输出命名冲突且不允许覆盖 | 视情况 | 换一个 `output_name` |
| `E_PROCESS_FAILED` | 后端命令执行失败 | 视情况 | 查看 `log_artifact_id` |
| `E_TIMEOUT` | 超过任务超时 | 是 | 改用 async 或减少数据量 |
| `E_CANCELLED` | 任务被取消 | 是 | 确认后重跑 |
| `E_QUOTA_EXCEEDED` | 磁盘/内存/文件大小超限 | 否 | 清理工作区或调整限额 |
| `E_TASK_NOT_FOUND` | job/task ID 不存在或已过期 | 否 | 重新提交任务 |
| `E_JOB_NOT_RUNNING` | 对已结束任务执行取消 | 否 | 查询状态即可 |
| `E_VERSION_INCOMPATIBLE` | 工具/数据版本不兼容 | 否 | 统一工具链版本 |
| `E_INTERNAL` | 未预期的服务器错误 | 视情况 | 携带日志报告问题 |

---

## 4. 工具索引与 Annotations

| 工具 | `readOnlyHint` | `destructiveHint` | `idempotentHint` | `openWorldHint` | 长任务 |
|---|---|---|---|---|---|
| `pulsar_environment` | true | false | true | false | 否 |
| `process_dir_new` | false | false | false | false | 否 |
| `data_find` | true | false | true | false | 否 |
| `catalog_search` | true | false | true | true | 否 |
| `catalog_query` | true | false | true | false | 否 |
| `catalog_get` | true | false | true | true | 否 |
| `ephemeris_export` | false | false | true | true | 否 |
| `archive_inspect` | true | false | true | false | 否 |
| `archive_convert` | false | false | true | false | 否 |
| `archive_merge` | false | false | true | false | 是 |
| `archive_transform` | false | false | true | false | 是 |
| `archive_edit` | false | false | true | false | 否 |
| `archive_split` | false | false | true | false | 是 |
| `archive_compare` | true | false | true | false | 否 |
| `dedisperse` | false | false | true | false | 是 |
| `rfi_scan` | true | false | true | false | 否 |
| `rfi_zap` | false | false | true | false | 否 |
| `rfi_clean` | false | false | true | false | 是 |
| `profile_standardize` | false | false | true | false | 否 |
| `profile_measure` | true | false | true | false | 否 |
| `profile_optimize` | true | false | true | false | 是 |
| `profile_smooth` | false | false | true | false | 是 |
| `profile_stability` | false | false | true | false | 是 |
| `profile_pca` | false | false | true | false | 是 |
| `single_pulse_analyze` | true | false | true | false | 是 |
| `dynamic_spectra` | false | false | true | false | 是 |
| `rotation_measure_fit` | true | false | true | false | 是 |
| `rvm_fit` | true | false | true | false | 否 |
| `polarization_calibrate` | false | false | true | false | 是 |
| `calibrator_database` | false | false | true | false | 是 |
| `toa_extract` | false | false | true | false | 是 |
| `toa_merge` | false | false | true | false | 否 |
| `timing_fit` | false | false | true | false | 是 |
| `timing_diagnose` | true | false | true | false | 否 |
| `compare_timing_models` | false | false | true | false | 是 |
| `pipeline_timing` | false | false | true | false | 是 |
| `pipeline_reduce` | false | false | true | false | 是 |
| `workflow_run` | false | false | true | false | 是 |
| `workflow_resume` | false | false | true | false | 是 |
| `plan_processing` | true | false | true | false | 否 |
| `quality_check` | true | false | true | false | 否 |
| `session_summary` | true | false | true | false | 否 |
| `artifact_list` | true | false | true | false | 否 |
| `artifact_delete` | false | true | false | false | 否 |
| `job_get` | true | false | true | false | 否 |
| `job_cancel` | false | false | false | false | 否 |

说明：

- `idempotentHint` 表示相同输入和参数会得到等价产物；产物 ID 可能不同，但内容可缓存复用
- 所有工具都**不会覆盖输入文件**
- `catalog_search` / `catalog_get` / `ephemeris_export` 在 online 模式下会访问外部星表，因此标记 `openWorldHint: true`；`catalog_query` 只访问本地 psrcat，因此标记 `openWorldHint: false`
- 未来 `artifact_delete` 将标记 `destructiveHint: true`

---

## 5. 工具详细契约

### 5.1 `pulsar_environment`

**用途**：返回服务器版本、MCP 协议版本、后端可用性、数据根目录、工作区和资源限额。建议作为每次会话的第一个调用。

**后端**：环境探测  
**长任务**：否  
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/pulsar_environment.input.json",
  "type": "object",
  "properties": {
    "refresh": {
      "type": "boolean",
      "default": false,
      "description": "重新探测后端，忽略启动时的缓存结果"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/pulsar_environment.output.json",
  "type": "object",
  "required": [
    "result_type",
    "server",
    "backends",
    "data_roots",
    "limits",
    "warnings"
  ],
  "properties": {
    "result_type": {"const": "completed"},
    "server": {
      "type": "object",
      "required": ["name", "version", "mcp_protocol_version"],
      "properties": {
        "name": {"type": "string"},
        "version": {"type": "string"},
        "mcp_protocol_version": {"type": "string"}
      },
      "additionalProperties": false
    },
    "backends": {
      "type": "object",
      "additionalProperties": {"$ref": "#/$defs/BackendInfo"}
    },
    "data_roots": {
      "type": "array",
      "items": {"type": "string"}
    },
    "workspace": {
      "type": "object",
      "required": ["root", "free_bytes", "quota_bytes"],
      "properties": {
        "root": {"type": "string"},
        "free_bytes": {"type": "integer", "minimum": 0},
        "quota_bytes": {"type": "integer", "minimum": 0}
      },
      "additionalProperties": false
    },
    "catalog": {"$ref": "#/$defs/CatalogMeta"},
    "limits": {
      "type": "object",
      "required": [
        "max_threads",
        "max_input_bytes",
        "max_output_bytes",
        "job_timeout_s"
      ],
      "properties": {
        "max_threads": {"type": "integer", "minimum": 1},
        "max_input_bytes": {"type": "integer", "minimum": 0},
        "max_output_bytes": {"type": "integer", "minimum": 0},
        "job_timeout_s": {"type": "integer", "minimum": 1}
      },
      "additionalProperties": false
    },
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_CONFIG`, `E_INTERNAL`

---

### 5.2 `data_find`

**用途**：在配置的 `read_roots` 内按 glob 查找数据文件，并给出格式初判。不会读取或修改文件内容。

**后端**：文件系统  
**长任务**：否  
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/data_find.input.json",
  "type": "object",
  "required": ["pattern"],
  "properties": {
    "pattern": {
      "type": "string",
      "minLength": 1,
      "maxLength": 256,
      "description": "glob 模式，例如 '*.ar'、'J0437*'、'**/*.fits'"
    },
    "root": {
      "type": "string",
      "description": "read_roots 下的子目录；省略时搜索所有 root"
    },
    "max_depth": {
      "type": "integer",
      "minimum": 1,
      "maximum": 10,
      "default": 3
    },
    "max_results": {
      "type": "integer",
      "minimum": 1,
      "maximum": 1000,
      "default": 100
    },
    "extensions": {
      "type": "array",
      "items": {
        "type": "string",
        "pattern": "^\\.[A-Za-z0-9]+$"
      },
      "maxItems": 20
    },
    "modified_after": {
      "type": "string",
      "format": "date-time"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/data_find.output.json",
  "type": "object",
  "required": ["result_type", "files", "count", "truncated"],
  "properties": {
    "result_type": {"const": "completed"},
    "files": {
      "type": "array",
      "items": {
        "type": "object",
        "required": [
          "root",
          "relative_path",
          "size_bytes",
          "mtime",
          "detected_format"
        ],
        "properties": {
          "root": {"type": "string"},
          "relative_path": {"type": "string"},
          "size_bytes": {"type": "integer", "minimum": 0},
          "mtime": {"type": "string", "format": "date-time"},
          "detected_format": {
            "enum": [
              "psrfits",
              "psrarchive",
              "sigproc",
              "par",
              "tim",
              "unknown"
            ]
          }
        },
        "additionalProperties": false
      }
    },
    "count": {"type": "integer", "minimum": 0},
    "truncated": {"type": "boolean"},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_PATH_DENIED`, `E_NOT_FOUND`

---

### 5.3 `catalog_search`

**用途**：查询 ATNF/psrcat 星表。支持名称、位置锥、周期、DM、轨道周期、流量密度、银纬和双星筛选。至少提供一个筛选条件。

**后端**：psrcat / psrqpy / 本地缓存  
**长任务**：否  
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=true`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/catalog_search.input.json",
  "type": "object",
  "properties": {
    "name": {
      "type": "string",
      "minLength": 1,
      "maxLength": 64
    },
    "ra_deg": {"type": "number", "minimum": 0, "maximum": 360},
    "dec_deg": {"type": "number", "minimum": -90, "maximum": 90},
    "radius_deg": {
      "type": "number",
      "exclusiveMinimum": 0,
      "maximum": 180
    },
    "p0_min_s": {"type": "number", "exclusiveMinimum": 0},
    "p0_max_s": {"type": "number", "exclusiveMinimum": 0},
    "dm_min": {"type": "number", "minimum": 0},
    "dm_max": {"type": "number", "minimum": 0},
    "pb_min_s": {"type": "number", "exclusiveMinimum": 0},
    "pb_max_s": {"type": "number", "exclusiveMinimum": 0},
    "flux_min_mjy": {"type": "number", "minimum": 0},
    "gb_min": {"type": "number", "minimum": -90, "maximum": 90},
    "gb_max": {"type": "number", "minimum": -90, "maximum": 90},
    "binary_only": {"type": "boolean", "default": false},
    "fields": {
      "type": "array",
      "items": {"type": "string"},
      "description": "要以 extra_fields 返回的额外 psrcat 列：age bsurf edot dist s400 s1400 w50 w10 pb a1 ecc om gl gb"
    },
    "limit": {
      "type": "integer",
      "minimum": 1,
      "maximum": 200,
      "default": 50
    },
    "cursor": {"type": "string"}
  },
  "additionalProperties": false
}
```

语义校验（在 JSON Schema 之外）：

- `radius_deg` 必须与 `ra_deg`、`dec_deg` 同时出现
- `p0_min_s <= p0_max_s`、`dm_min <= dm_max`、`pb_min_s <= pb_max_s`、`gb_min <= gb_max`
- `fields` 接受默认列加上白名单中的额外列；未知列以 `E_INVALID_INPUT` 拒绝
- 至少提供 `name`、位置条件、周期/DM/轨道周期/流量/银纬条件或 `binary_only=true` 之一

说明：

- 流量筛选使用 `s1400` 列（1400 MHz 流量密度，mJy）；缺少该列的记录会被流量/`pb` 筛选排除
- 不提供 `type` / 双星模型的字符串筛选：星表取值带引用后缀（如 `HE[bt93],HE[aaa+09f]`），字符串等值无法匹配（已经实测验证）

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/catalog_search.output.json",
  "type": "object",
  "required": ["result_type", "records", "count", "catalog", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "records": {
      "type": "array",
      "items": {"$ref": "#/$defs/CatalogRecord"}
    },
    "count": {"type": "integer", "minimum": 0},
    "next_cursor": {"type": ["string", "null"]},
    "catalog": {"$ref": "#/$defs/CatalogMeta"},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_ENV_MISSING`, `E_NOT_FOUND`

---

### 5.4 `catalog_query`

**用途**：面向高级用户的逃生舱：把原始 psrcat `-l` 布尔表达式直接下发给本地星表——对白名单内的任意 psrcat 列做数值条件筛选，可用 `&&` / `||` 组合，例如 `p0 < 0.005 && s1400 > 5`。当 `catalog_search` 的结构化筛选未覆盖某个参数（如 `edot`、`w50`、`ecc`）时使用。

**后端**：仅本地 psrcat（psrcat 缺失或 `catalog.mode = "online"` 时返回 `E_ENV_MISSING`）  
**长任务**：否  
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/catalog_query.input.json",
  "type": "object",
  "required": [
    "expression"
  ],
  "properties": {
    "expression": {
      "type": "string",
      "minLength": 3,
      "maxLength": 500,
      "description": "原始 psrcat -l 条件，例如 'p0 < 0.005 && s1400 > 5'。仅支持已知 psrcat 列上的数值条件；未知列会被预先拒绝（psrcat 对未知参数静默返回空）。"
    },
    "columns": {
      "type": "array",
      "items": {"type": "string"},
      "maxItems": 10,
      "description": "返回的 psrcat 列（默认：name raj decj p0 f0 p1 dm binary assoc）。"
    },
    "limit": {
      "type": "integer",
      "minimum": 1,
      "maximum": 200,
      "default": 50
    },
    "cursor": {"type": "string"}
  },
  "additionalProperties": false
}
```

语义校验（在 JSON Schema 之外）：

- `expression` 只能包含可打印 ASCII（不允许控制字符）
- `expression` 中每个裸标识符必须是已知 psrcat 列（`name p0 f0 p1 dm binary assoc age bsurf edot dist s400 s1400 w50 w10 pb a1 ecc om gl gb`）；未知标识符在**执行前**以 `E_INVALID_INPUT` 拒绝，因为 psrcat 对未知 `-l` 参数会以退出码 0 且无任何输出结束，笔误否则会静默表现为“空结果”（已对 psrcat 2.6.1 实测验证）
- `-l` 中的字符串比较无法匹配：星表取值带引用后缀（如 `type` = `HE[bt93],HE[aaa+09f]`），且 `name` 等值比较不受支持——名称/位置查找请用 `catalog_search`

#### 输出 Schema

与 `catalog_search`（§5.3）相同的信封：`CatalogSearchResult`，含 `records`（每条为 `CatalogRecord`）、`count`、`next_cursor`、`catalog`、`warnings`。通过 `columns` 请求的超出默认的列放在每条记录的 `extra_fields` 中，键为 psrcat 列名。

#### 错误码

`E_INVALID_INPUT`, `E_ENV_MISSING`

---

### 5.5 `catalog_get`

**用途**：按名称精确获取单个脉冲星记录，并判断是否可以生成 ephemeris。

**后端**：psrcat / psrqpy / 本地缓存  
**长任务**：否  
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=true`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/catalog_get.input.json",
  "type": "object",
  "required": ["name"],
  "properties": {
    "name": {
      "type": "string",
      "minLength": 1,
      "maxLength": 64,
      "description": "例如 'J0437-4715' 或 'B1937+21'"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/catalog_get.output.json",
  "type": "object",
  "required": [
    "result_type",
    "record",
    "ephemeris_available",
    "catalog",
    "warnings"
  ],
  "properties": {
    "result_type": {"const": "completed"},
    "record": {"$ref": "#/$defs/CatalogRecord"},
    "ephemeris_available": {"type": "boolean"},
    "catalog": {"$ref": "#/$defs/CatalogMeta"},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`

---

### 5.6 `ephemeris_export`

**用途**：从星表记录或已有 `.par` 产物生成 TEMPO/TEMPO2 格式 ephemeris。转换可能丢失信息，必须返回 warnings。

**后端**：psrcat / PINT  
**长任务**：否  
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=true`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/ephemeris_export.input.json",
  "type": "object",
  "oneOf": [
    {"required": ["pulsar"]},
    {"required": ["artifact"]}
  ],
  "properties": {
    "pulsar": {
      "type": "string",
      "minLength": 1,
      "maxLength": 64
    },
    "artifact": {
      "type": "string",
      "description": "已有 .par artifact ID"
    },
    "format": {
      "enum": ["tempo1", "tempo2"],
      "default": "tempo1"
    },
    "overrides": {
      "type": "object",
      "properties": {
        "ra_deg": {"type": "number", "minimum": 0, "maximum": 360},
        "dec_deg": {"type": "number", "minimum": -90, "maximum": 90},
        "p0_s": {"type": "number", "exclusiveMinimum": 0},
        "f0_hz": {"type": "number", "exclusiveMinimum": 0},
        "dm": {"type": "number", "minimum": 0},
        "pepoch_mjd": {"type": "number"},
        "posepoch_mjd": {"type": "number"}
      },
      "additionalProperties": false
    },
    "output_name": {
      "type": "string",
      "maxLength": 128
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/ephemeris_export.output.json",
  "type": "object",
  "required": ["result_type", "artifact", "format", "warnings", "provenance"],
  "properties": {
    "result_type": {"const": "completed"},
    "artifact": {"$ref": "#/$defs/ArtifactRef"},
    "format": {"enum": ["tempo1", "tempo2"]},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    },
    "provenance": {"$ref": "#/$defs/Provenance"}
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_VERSION_INCOMPATIBLE`

---

### 5.7 `archive_inspect`

**用途**：读取 PSRFITS/PSRARCHIVE 的元数据、维度和基本统计，不修改文件。处理任何数据前应先调用。`include_integrations` 通过 psrstat 的 subint 循环返回逐 sub-int 行（S/N、nbin、nchan、中心频率）；装机版 psrstat 不暴露逐 sub-int 的 mjd/duration（保持 null），行数受 `max_integrations` 限制（超限带截断警告）。

**后端**：psrchive  
**长任务**：否  
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_inspect.input.json",
  "type": "object",
  "required": ["archive"],
  "properties": {
    "archive": {
      "type": "string",
      "description": "artifact ID 或 read root 下的相对路径"
    },
    "root": {
      "type": "string",
      "description": "当 archive 是相对路径时指定 data root"
    },
    "include_stats": {"type": "boolean", "default": true},
    "include_ephemeris": {"type": "boolean", "default": true},
    "include_integrations": {"type": "boolean", "default": false},
    "max_integrations": {
      "type": "integer",
      "minimum": 1,
      "maximum": 1000,
      "default": 100
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_inspect.output.json",
  "type": "object",
  "required": [
    "result_type",
    "format",
    "source",
    "observation",
    "dimensions",
    "warnings",
    "provenance"
  ],
  "properties": {
    "result_type": {"const": "completed"},
    "input": {
      "type": "object",
      "properties": {
        "artifact_id": {"type": "string"},
        "path": {"type": "string"}
      },
      "additionalProperties": false
    },
    "format": {"type": "string"},
    "format_version": {"type": ["string", "null"]},
    "source": {
      "type": "object",
      "required": ["name"],
      "properties": {
        "name": {"type": "string"},
        "ra_deg": {"type": ["number", "null"]},
        "dec_deg": {"type": ["number", "null"]}
      },
      "additionalProperties": false
    },
    "observation": {
      "type": "object",
      "properties": {
        "telescope": {"type": ["string", "null"]},
        "receiver": {"type": ["string", "null"]},
        "backend": {"type": ["string", "null"]},
        "start_mjd": {"type": ["number", "null"]},
        "end_mjd": {"type": ["number", "null"]},
        "duration_s": {"type": ["number", "null"]},
        "freq_mhz": {"type": ["number", "null"]},
        "bandwidth_mhz": {"type": ["number", "null"]}
      },
      "additionalProperties": false
    },
    "dimensions": {
      "type": "object",
      "required": ["nsubint", "nchan", "npol", "nbin"],
      "properties": {
        "nsubint": {"type": "integer", "minimum": 0},
        "nchan": {"type": "integer", "minimum": 0},
        "npol": {"type": "integer", "minimum": 0},
        "nbin": {"type": "integer", "minimum": 0}
      },
      "additionalProperties": false
    },
    "timing": {
      "type": "object",
      "properties": {
        "dm": {"type": ["number", "null"]},
        "rm": {"type": ["number", "null"]},
        "period_s": {"type": ["number", "null"]},
        "ephemeris_present": {"type": "boolean"}
      },
      "additionalProperties": false
    },
    "ephemeris": {
      "type": ["object", "null"],
      "properties": {
        "artifact_id": {"type": "string"},
        "source_name": {"type": ["string", "null"]},
        "format": {"type": ["string", "null"]}
      },
      "additionalProperties": false
    },
    "integrations": {
      "type": "array",
      "items": {
        "type": "object",
        "properties": {
          "index": {"type": "integer", "minimum": 0},
          "mjd": {"type": ["number", "null"]},
          "duration_s": {"type": ["number", "null"]},
          "snr": {"type": ["number", "null"]}
        },
        "additionalProperties": false
      },
      "maxItems": 1000
    },
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    },
    "provenance": {"$ref": "#/$defs/Provenance"}
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_PATH_DENIED`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`

---

### 5.8 `archive_convert`

**用途**：通过 psrconv 在 archive 格式之间转换。可写的目标格式:`psrfits`(PSRFITS)、`psrarchive`(原生 Timer 格式)、`ascii`(单轮廓文本)。EPN 文件 PSRCHIVE 只能读不能写(未实现 EPN unload);`sigproc` 不是 PSRCHIVE 格式,请求时直接拒绝。输入保持不变，输出为新 artifact。

**后端**：psrconv  
**长任务**：否（超大文件可转异步）  
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_convert.input.json",
  "type": "object",
  "required": ["archive", "output_format"],
  "properties": {
    "archive": {
      "type": "string",
      "description": "artifact ID 或 read root 下的相对路径"
    },
    "root": {"type": "string"},
    "output_format": {
      "enum": ["psrfits", "psrarchive", "sigproc", "ascii"]
    },
    "output_name": {
      "type": "string",
      "maxLength": 128
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_convert.output.json",
  "type": "object",
  "required": ["result_type", "artifact", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "artifact": {"$ref": "#/$defs/ArtifactRef"},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`, `E_QUOTA_EXCEEDED`

---

### 5.9 `archive_merge`

**用途**：通过 psradd 合并多个 archive。默认要求源名一致；不一致时返回 `E_SOURCE_MISMATCH`，除非显式关闭检查。`archives` 接受 artifact ID、相对路径或 read_roots 下的 glob 模式（如 `"4532/*.ar"`，展开为排序后的文件列表，最多 10000 个输入；单个模式可匹配多个文件）。默认按时间合并；`append_frequency=true` 传 `psradd -R`，`const_phase=true` 追加 `-const_phase` 用于跨子带保持相位的频率合并。源检查按批调用 `vap`，不再每个 archive 启动一次子进程。

**后端**：psradd  
**长任务**：是  
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_merge.input.json",
  "type": "object",
  "required": ["archives"],
  "properties": {
    "archives": {
      "type": "array",
      "minItems": 1,
      "maxItems": 10000,
      "items": {"type": "string"}
    },
    "root": {"type": "string"},
    "output_name": {"type": "string", "maxLength": 128},
    "weighting": {
      "enum": ["none", "time", "snr"],
      "default": "none"
    },
    "require_same_source": {"type": "boolean", "default": true},
    "append_frequency": {"type": "boolean", "default": false},
    "const_phase": {"type": "boolean", "default": false},
    "execution_mode": {
      "enum": ["auto", "sync", "async"],
      "default": "auto"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_merge.output.json",
  "oneOf": [
    {"$ref": "#/$defs/AsyncAccepted"},
    {
      "type": "object",
      "required": [
        "result_type",
        "artifact",
        "n_inputs",
        "dimensions",
        "warnings"
      ],
      "properties": {
        "result_type": {"const": "completed"},
        "artifact": {"$ref": "#/$defs/ArtifactRef"},
        "n_inputs": {"type": "integer", "minimum": 2},
        "dimensions": {
          "type": "object",
          "required": ["nsubint", "nchan", "npol", "nbin"],
          "properties": {
            "nsubint": {"type": "integer", "minimum": 0},
            "nchan": {"type": "integer", "minimum": 0},
            "npol": {"type": "integer", "minimum": 0},
            "nbin": {"type": "integer", "minimum": 0}
          },
          "additionalProperties": false
        },
        "warnings": {
          "type": "array",
          "items": {"$ref": "#/$defs/Warning"}
        }
      },
      "additionalProperties": false
    }
  ]
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_SOURCE_MISMATCH`, `E_PROCESS_FAILED`, `E_TIMEOUT`, `E_CANCELLED`, `E_QUOTA_EXCEEDED`

---

### 5.10 `archive_transform`

**用途**：堆积/清理已折叠的 archive——缩减频率通道 / 子积分 / 相位 bin、合并偏振、去除脉冲星外基线、或将轮廓居中。目标以最终计数给出，程序按原始维度自动推导整数缩减因子（不可整除的目标会跳过并给出警告）。输入文件永不被修改，输出为新 artifact。

**后端**：pam  
**长任务**：是  
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_transform.input.json",
  "type": "object",
  "required": ["archive"],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Artifact ID or relative path under a read root"
    },
    "root": {"type": "string"},
    "fscrunch_to": {"type": "integer", "minimum": 1, "maximum": 8192},
    "tscrunch_to": {"type": "integer", "minimum": 1, "maximum": 10000},
    "sum_pols": {"type": "boolean", "default": false},
    "binscrunch_to": {"type": "integer", "minimum": 1, "maximum": 1048576},
    "remove_baseline": {"type": "boolean", "default": false},
    "centre": {"type": "boolean", "default": false},
    "output_name": {"type": "string", "maxLength": 128},
    "execution_mode": {"enum": ["auto", "sync", "async"], "default": "auto"}
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_transform.output.json",
  "type": "object",
  "required": ["result_type", "artifact", "dimensions", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "artifact": {"$ref": "#/$defs/ArtifactRef"},
    "dimensions": {"$ref": "#/$defs/Dimensions"},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`, `E_QUOTA_EXCEEDED`

---

### 5.11 `archive_edit`

**用途**：通过 psredit 查询和/或修改 archive 元数据（如 `name`、`dm`、`freq`、`bw`、`int:mjd`、`int[0]:wt`）。查询值读自输入 archive（编辑前）；`set` 赋值写入新 artifact——输入保持不变。

**后端**：psredit  
**长任务**：否  
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_edit.input.json",
  "type": "object",
  "required": ["archive"],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Artifact ID or relative path under a read root"
    },
    "root": {"type": "string"},
    "query": {
      "type": "array",
      "maxItems": 64,
      "items": {"type": "string"},
      "description": "psredit attribute paths to read from the input archive (e.g. name, dm, int:mjd)"
    },
    "set": {
      "type": "object",
      "maxProperties": 64,
      "additionalProperties": {"type": "string"},
      "description": "psredit assignments written to the output artifact (e.g. {\"dm\": \"2.644\"})"
    },
    "output_name": {"type": "string", "maxLength": 128}
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_edit.output.json",
  "type": "object",
  "required": ["result_type", "values", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "artifact": {"anyOf": [{"$ref": "#/$defs/ArtifactRef"}, {"type": "null"}]},
    "values": {"type": "object", "additionalProperties": true},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.12 `archive_split`

**用途**：用 psrsplit 把一个档案拆成多个 archive artifact：`per_subint`（-n）按每个输出文件的 sub-int 数分组，`per_channel`（-c）按频率通道数分组（至少给一个，也可同时使用；尾块余数允许，最后一个文件可以更小）。`strip_extensions`（-e）从输出中剔除定标器扩展以节省磁盘。psrsplit 在内部捕获单文件错误后仍以 0 退出，因此以产出的分块文件为成功信号；每个文件的 sub-int/通道数超过档案实际值时报 `E_INVALID_INPUT`。输出文件顺序遵循 psrsplit 的命名（先 sub-int 块序号，用 `per_channel` 时其后是块内通道序号）；每个分块都以输入档案为 provenance 父提交。

**后端**：psrsplit
**长任务**：是
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_split.input.json",
  "type": "object",
  "required": [
    "archive"
  ],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Archive to split (read-only input)"
    },
    "root": {
      "type": "string"
    },
    "per_subint": {
      "type": "integer",
      "minimum": 1,
      "description": "Sub-integrations per output file (-n)"
    },
    "per_channel": {
      "type": "integer",
      "minimum": 1,
      "description": "Frequency channels per output file (-c)"
    },
    "strip_extensions": {
      "type": "boolean",
      "default": false,
      "description": "Strip calibrator extensions from the outputs to save disk space (-e)"
    },
    "output_name": {
      "type": "string",
      "maxLength": 128
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "default": "auto"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_split.output.json",
  "type": "object",
  "required": ["result_type", "archives", "n_files", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "archives": {"type": "array", "items": {"$ref": "#/$defs/ArtifactRef"}},
    "n_files": {"type": "integer", "minimum": 1},
    "per_subint": {"type": ["integer", "null"], "minimum": 1},
    "per_channel": {"type": ["integer", "null"], "minimum": 1},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.13 `archive_compare`

**用途**：用 psrdiff 测量两个档案的差异：以 `reference`（psrdiff 的文件 A，固定基准）逐 bin 测量 `archive`（文件 B）的归约卡方。`weighted` 使用方差加权卡方（`-W`，默认），`weighted=false` 用未加权卡方（`-X`），`per_polarization` 逐极化输出（`-w pol`；隐含加权）。可选的预 scrunch 在比较前调和维度差异（`pscrunch` -p、`fscrunch` -f、`tscrunch` -t）。档案不 mixable 时 psrdiff 打印 "files differ as follows:" 及原因并仍以 0 退出；psrmcp 把原因作为 `E_INVALID_INPUT` 上抛（提示：使用预 scrunch 旗标）。

**后端**：psrdiff
**长任务**：否
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_compare.input.json",
  "type": "object",
  "required": [
    "archive",
    "reference"
  ],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Archive under test (its profiles are measured against the reference)"
    },
    "reference": {
      "type": "string",
      "description": "Reference archive the chi^2 is measured against (psrdiff file A)"
    },
    "root": {
      "type": "string"
    },
    "weighted": {
      "type": "boolean",
      "default": true,
      "description": "Weight by profile variances (-W); false uses the unweighted chi^2 (-X)"
    },
    "per_polarization": {
      "type": "boolean",
      "default": false,
      "description": "Report the weighted reduced chi^2 for each polarization (-w pol)"
    },
    "pscrunch": {
      "type": "boolean",
      "default": false,
      "description": "Sum polarizations before comparing (-p)"
    },
    "fscrunch": {
      "type": "boolean",
      "default": false,
      "description": "Reduce to a common channel count before comparing (-f)"
    },
    "tscrunch": {
      "type": "boolean",
      "default": false,
      "description": "Sum sub-integrations before comparing (-t)"
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "default": "auto"
    },
    "generate_plot": {
      "default": true,
      "description": "Render a normalized profile overlay + difference plot artifact.",
      "title": "Generate Plot",
      "type": "boolean"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_compare.output.json",
  "type": "object",
  "required": [
    "result_type",
    "weighted",
    "warnings"
  ],
  "properties": {
    "result_type": {
      "const": "completed"
    },
    "reduced_chisq": {
      "type": [
        "number",
        "null"
      ]
    },
    "weighted": {
      "type": "boolean"
    },
    "per_polarization": {
      "type": "object",
      "additionalProperties": {
        "type": "number"
      }
    },
    "warnings": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/Warning"
      }
    },
    "plot_artifact": {
      "type": [
        "string",
        "null"
      ]
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.14 `dedisperse`

**用途**：使用 dspsr 对数据进行相干或非相干消色散并折叠。相干消色散需要匹配的 ephemeris。`nchan=N` 生成 `-F N:D`（在输出滤波器组内进行相干消色散；`filterbank_when` 选择 after/during/before）；`cuda` 传递 `-cuda <设备>`（如 `"0"`）用于 GPU 折叠——省略时自动检测：dspsr 编译了 `-cuda` 且有 NVIDIA 驱动即自动用第一块 GPU（`backends.dspsr_cuda=false` 关闭，`true` 强制，经 `W_CUDA_AUTO` 报告）；`threads` 映射到 `-t`；`nsubint` 映射到 `-nsub`（每个输出 archive 的积分个数）。纯折叠请求只需一次调用：input、ephemeris（或 dm_override）、nchan，需要 GPU 时加 cuda。除核心字段外，完整暴露 dspsr 选项集，按类别分组：输入处理（verbosity、fits_scale_offset、twobit_code、input_buffering、force_contiguity、repeat、seek_mjd、seek_seconds、total_seconds、set_attributes、disable_weights）；内存与处理（minram_mb、ram_limit、cpu_cores、fft_library、report_time、dump_before、mask_before）；消色散（filterbank_when、filterbank_freq_res、inverse_filterbank、deripple、temporal_taper、spectral_taper、interchan_dedispersion、fft_length、dynamic_response、zap_rfi、calibrator_database、coherent_derotation、rotation_measure、fft_bench）；源/时钟覆盖（bandwidth_mhz、frequency_mhz、telescope、source_name、clock_offset_s、start_mjd）；谱峰度 RFI（sk_zap、sk_omit_outliers、nosk_too、sk_m、sk_noverlap、sk_std_devs、sk_chan_start、sk_chan_end、sk_no_fscr、sk_no_tscr、sk_no_ft、sk_nthreads、sk_fold）；循环谱（plfb_nbin、cyclic_nchan、cyclic_oversample）；检测（npol、ndim、fourth_moment）；折叠（folding_period_s、reference_epoch、reference_phase、predictor、predictors_file、additional_pulsars、asynchronous_fold）；时间划分（single_archive、single_pulse、integration_turns、integration_length_s、integration_reference_epoch、minimum_integration_length_s、fractional_pulses）；输出 archive（archive_class、filename_convention、pdmp_output、dynamic_extensions、psrsh_jobs、psrsh_script）。时间划分选项可能产出多个 archive：`artifacts` 列出全部，`artifact` 为主产物。

**参数面**：工具只公布常用参数（`input`、`ephemeris`/`dm_override`、`nchan`、`nbin`、`cuda`、`threads`、`output_format`）和 `advanced`；其余 dspsr 选项按参数名放进 `advanced`（例如 `{"single_pulse": true, "nsubint": 4}`）。`advanced` 中的选项与顶层参数用同样的方式校验（类型检查，写错时给出最接近的名字）。全部选项及其类型和默认值（即旧版本中的 90 个字段）发布在 `pulsar://docs/dspsr_options`；以顶层方式传入这些字段仍然有效。

**后端**：dspsr  
**长任务**：是  
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/dedisperse.input.json",
  "additionalProperties": false,
  "properties": {
    "input": {
      "title": "Input",
      "type": "string"
    },
    "ephemeris": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "An artifact ID, a .par path under a read root, or a pulsar name (auto-exported); required unless dm_override is given (-E)",
      "title": "Ephemeris"
    },
    "dm_override": {
      "anyOf": [
        {
          "exclusiveMinimum": 0,
          "type": "number"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Explicit dispersion measure for dspsr (-D)",
      "title": "Dm Override"
    },
    "nchan": {
      "anyOf": [
        {
          "maximum": 8192,
          "minimum": 1,
          "type": "integer"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Create an N-channel output filterbank (-F N[:D|:B|:M]; nchan=1024 -> -F 1024:D)",
      "title": "Nchan"
    },
    "nbin": {
      "anyOf": [
        {
          "maximum": 1048576,
          "minimum": 1,
          "type": "integer"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Number of phase bins in the folded profile (-b)",
      "title": "Nbin"
    },
    "cuda": {
      "anyOf": [
        {
          "maxLength": 32,
          "pattern": "^\\d+(,\\d+)*$",
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Comma-separated CUDA device list, e.g. \"0\" or \"0,1\" (-cuda)",
      "title": "Cuda"
    },
    "threads": {
      "anyOf": [
        {
          "maximum": 64,
          "minimum": 1,
          "type": "integer"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Number of CPU processor threads (-t)",
      "title": "Threads"
    },
    "output_format": {
      "default": "psrfits",
      "enum": [
        "psrfits",
        "psrarchive"
      ],
      "title": "Output Format",
      "type": "string"
    },
    "root": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "title": "Root"
    },
    "output_name": {
      "anyOf": [
        {
          "maxLength": 128,
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "title": "Output Name"
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "title": "ExecutionMode",
      "type": "string"
    },
    "advanced": {
      "anyOf": [
        {
          "additionalProperties": true,
          "type": "object"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Any other dspsr option by its parameter name, e.g. {\"single_pulse\": true, \"sk_zap\": true, \"nsubint\": 4}. Every name with its type and default is listed in pulsar://docs/dspsr_options; a rejected name is answered with the closest valid names",
      "title": "Advanced"
    }
  },
  "required": [
    "input"
  ],
  "type": "object"
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/dedisperse.output.json",
  "oneOf": [
    {"$ref": "#/$defs/AsyncAccepted"},
    {
      "type": "object",
      "required": [
        "result_type",
        "artifact",
        "dm_used",
        "dimensions",
        "duration_s",
        "warnings"
      ],
      "properties": {
        "result_type": {"const": "completed"},
        "artifact": {"$ref": "#/$defs/ArtifactRef"},
        "artifacts": {"type": "array", "items": {"$ref": "#/$defs/ArtifactRef"}},
        "dm_used": {"type": "number", "minimum": 0},
        "dimensions": {
          "type": "object",
          "required": ["nsubint", "nchan", "npol", "nbin"],
          "properties": {
            "nsubint": {"type": "integer", "minimum": 0},
            "nchan": {"type": "integer", "minimum": 0},
            "npol": {"type": "integer", "minimum": 0},
            "nbin": {"type": "integer", "minimum": 0}
          },
          "additionalProperties": false
        },
        "duration_s": {"type": "number", "minimum": 0},
        "log_artifact": {"type": "string"},
        "warnings": {
          "type": "array",
          "items": {"$ref": "#/$defs/Warning"}
        }
      },
      "additionalProperties": false
    }
  ]
}
```

#### 错误码

`E_ENV_MISSING`, `E_INVALID_INPUT`, `E_NOT_FOUND`, `E_EPHEMERIS_MISMATCH`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`, `E_TIMEOUT`, `E_CANCELLED`, `E_QUOTA_EXCEEDED`

---

### 5.15 `rfi_scan`

**用途**：分析 archive 的逐通道 RFI 统计并给出建议坏通道掩膜。只读，不修改数据。`psrchive_median`（默认）用单次 psrstat chan 循环（`-Q -l 'chan=0-<n-1>' -c snr,off:rms,off:rsd`；装机栈实测 chan 上下文可解析 snr/off:rms/off:rsd，`wt` 输出 '-'）标记：(1) S/N 缺失或 `<=0` 的通道（死通道/不可解析）；(2) `off:rms` 的高侧 MAD 鲁棒离群通道：(off_rms - 中位数) > `threshold_sigma` * 1.4826*MAD。离脉冲 RMS 尖峰能发现仅靠 S/N 看不出的带通/RFI 通道；若 off:rms 不可用（旧输出/短输出）则回退到原先的双侧 S/N MAD 规则。`scan_subints=true`（默认）且 nsubint>1 时还会运行 psrstat 的 subint 循环（`snr,off:rms`），在 `statistics.subint_scan.bad_subints` 报告时间域 RFI 坏 sub-int（同样的死通道/off_rms 高侧判据）；可用 `rfi_zap.subints` 对其置零权重。`statistics` 返回 method、metrics、flagged_criteria、snr/off:rms/off:rsd 的中位数与 sigma 以及各判据计数。`spectral_kurtosis` 依赖 clfd（未安装：`E_ENV_MISSING`）；`bandpass` 在此 PSRCHIVE 构建中没有对应表达式（`E_PROCESS_FAILED` 附提示）。

**后端**：psrchive / clfd  
**长任务**：否  
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/rfi_scan.input.json",
  "type": "object",
  "required": ["archive"],
  "properties": {
    "archive": {"type": "string"},
    "root": {"type": "string"},
    "method": {
      "enum": ["psrchive_median", "spectral_kurtosis", "bandpass"],
      "default": "psrchive_median"
    },
    "threshold_sigma": {
      "type": "number",
      "minimum": 0.5,
      "maximum": 20,
      "default": 3.0
    },
    "scan_subints": {"type": "boolean", "default": true},
    "generate_plot": {"type": "boolean", "default": true}
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/rfi_scan.output.json",
  "type": "object",
  "required": ["result_type", "suggested_mask", "statistics", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "suggested_mask": {
      "type": "object",
      "required": ["channels", "fraction", "n_channels"],
      "properties": {
        "channels": {
          "type": "array",
          "items": {"type": "integer", "minimum": 0}
        },
        "fraction": {"type": "number", "minimum": 0, "maximum": 1},
        "n_channels": {"type": "integer", "minimum": 0}
      },
      "additionalProperties": false
    },
    "statistics": {
      "type": "object",
      "additionalProperties": true,
      "description": "随方法而定：method、metrics、flagged_criteria、snr/off:rms/off:rsd 中位数与 sigma、各判据计数；多 sub-int 档案还包含 subint_scan.bad_subints"
    },
    "plot_artifact": {"type": ["string", "null"]},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`

---


### 5.16 `rfi_zap`

**用途**：对 archive 应用 RFI 清洗并生成新 archive（绝不修改输入）。手动掩膜：显式 `channels`（paz -z）或 `mask.auto.method=psrchive_median`（rfi_scan 的同款鲁棒通道扫描），并可叠加 `frequency_ranges_mhz`（`paz -F`，可重复）、`subints`（`paz -w`）、`edge_percent`（`paz -E`）、`variable_baseline`（`paz -b`）、`negative_dropouts`（`paz -o`）。自动 `mask.auto.method`：`psrchive_median`（鲁棒 snr/off:rms 扫描）、`channel_median`（PSRCHIVE 中值平滑带通 `paz -r`，可选 `window` 映射 `-R`）、`tfzap`（通过 psrsh `zap tfzap` 的时间-频率离群消噪，将离群 subint/通道权重置零）、`lawn_mow`（相位 bin 尖峰替换 `paz -L`）、`snr_cutoff`（`paz -C`，threshold_sigma 即 S/N 截断）、`mean_offset`（`paz -d`）。`spectral_kurtosis` 依赖 clfd；`bandpass` 此构建不支持。精确 paz argv 写入 provenance；`n_profiles_zapped`/`algorithm` 报告非通道权重算法（基于权重的通道计数来自 psrstat 的 nzap 属性）。

**后端**：psrchive / clfd  
**长任务**：否  
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/rfi_zap.input.json",
  "type": "object",
  "required": ["archive", "mask"],
  "properties": {
    "archive": {"type": "string"},
    "root": {"type": "string"},
    "mask": {
      "oneOf": [
        {
          "type": "object",
          "required": ["channels"],
          "properties": {
            "channels": {
              "type": "array",
              "minItems": 1,
              "maxItems": 8192,
              "items": {"type": "integer", "minimum": 0}
            }
          },
          "additionalProperties": false
        },
        {
          "type": "object",
          "required": ["auto"],
          "properties": {
            "auto": {
              "type": "object",
              "required": ["method"],
              "properties": {
                "method": {
                  "enum": [
                    "psrchive_median",
                    "spectral_kurtosis",
                    "bandpass",
                    "channel_median",
                    "lawn_mow",
                    "snr_cutoff",
                    "mean_offset",
                    "tfzap"
                  ]
                },
                "threshold_sigma": {
                  "type": "number",
                  "minimum": 0.5,
                  "maximum": 20,
                  "default": 3.0
                },
                "window": {
                  "type": "integer",
                  "minimum": 3,
                  "maximum": 501
                }
              },
              "additionalProperties": false
            }
          },
          "additionalProperties": false
        }
      ]
    },
    "subints": {
      "type": "array",
      "minItems": 1,
      "maxItems": 10000,
      "items": {"type": "integer", "minimum": 0}
    },
    "frequency_ranges_mhz": {
      "type": "array",
      "maxItems": 16,
      "items": {
        "type": "array",
        "minItems": 2,
        "maxItems": 2,
        "items": {"type": "number"}
      }
    },
    "edge_percent": {"type": "number", "minimum": 0, "maximum": 50},
    "variable_baseline": {"type": "boolean", "default": false},
    "negative_dropouts": {"type": "number", "exclusiveMinimum": 0},
    "output_name": {"type": "string", "maxLength": 128}
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/rfi_zap.output.json",
  "type": "object",
  "required": [
    "result_type",
    "artifact",
    "n_channels_zapped",
    "zapped_fraction",
    "warnings"
  ],
  "properties": {
    "result_type": {"const": "completed"},
    "artifact": {"$ref": "#/$defs/ArtifactRef"},
    "n_channels_zapped": {"type": "integer", "minimum": 0},
    "zapped_fraction": {"type": "number", "minimum": 0, "maximum": 1},
    "n_profiles_zapped": {"type": "integer", "minimum": 0},
    "algorithm": {"type": ["string", "null"]},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`, `E_QUOTA_EXCEEDED`

---


### 5.17 `profile_standardize`

**用途**：从 archive 生成标准轮廓，供 TOA 提取使用。

**后端**：pas  
**长任务**：否  
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/profile_standardize.input.json",
  "type": "object",
  "required": ["archive"],
  "properties": {
    "archive": {"type": "string"},
    "root": {"type": "string"},
    "align": {
      "enum": ["profile", "peak", "none"],
      "default": "profile"
    },
    "smooth": {"type": "boolean", "default": false},
    "nbin": {
      "type": "integer",
      "minimum": 1,
      "maximum": 1048576
    },
    "output_name": {"type": "string", "maxLength": 128}
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/profile_standardize.output.json",
  "type": "object",
  "required": ["result_type", "artifact", "nbin", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "artifact": {"$ref": "#/$defs/ArtifactRef"},
    "nbin": {"type": "integer", "minimum": 1},
    "snr": {"type": ["number", "null"]},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`, `E_QUOTA_EXCEEDED`

---

### 5.18 `profile_measure`

**用途**：测量 archive 的轮廓指标。只读。S/N、width 与 psrplot `profile` 轮廓图都作用在总轮廓上：nchan>1 或 nsubint>1 的档案先做频率+时间压缩（pam -F -T，提示 `W_PROFILE_SCRUNCHED`；实测验证：1024 通道折叠档案 snr=4.8/width=0，压缩后 snr=276/width=0.53）；`phase_frequency` 与 `subbands` 图保留通道。`snr` 来自 psrstat `snr`；`width` 查询 psrstat `width`（以 turn 为单位的脉宽，峰值 50% 处的 FWHM），并用档案 nbin 与周期换算为 `fwhm_bins`/`fwhm_deg`/`fwhm_ms`（psrstat 无有效宽度时给 `W_WIDTH_UNAVAILABLE`——此 PSRCHIVE 构建没有 `w50` 属性）；`dm` 读档案头部 DM；`polarization` 需要 4 个 Stokes 参数（npol=4），报告 psrstat `sumI/sumP/sumL/sumV` 的 on-pulse 原始 Stokes 和以及 `degree_of_polarization`/`linear_fraction`/`circular_fraction`（未偏振定标时分数为仪器值；npol<4 给 `W_POLARIZATION_UNAVAILABLE`）；`flux` 返回 `flux_mjy=null` 并给 `W_FLUX_UNCALIBRATED`，因为流量密度需要已流量定标的档案（来自 pac 的系统 scale/SEFD）——可用带 calibrator 的 `polarization_calibrate`，或用 `dynamic_spectra` 获取相对流量。`generate_plot=true` 时用 psrplot 的免显示 PNG 设备渲染（`profile` -> 流量-相位图，`phase_frequency` -> 频率-相位图）；渲染失败降级为 `W_PLOT_UNAVAILABLE` 警告。`plot_type="subbands"` 时改用 matplotlib 绘制子带面板：每个面板上方为通道求和轮廓、下方为 afmhot 相位-频率图（pf3 绘图风格）。`plot_archives`（artifact ID、相对路径、read root 下的 glob 模式或目录；默认 `[archive]`）、`plot_n_subbands`（把单个 archive 的通道等分为多个子带面板）、`plot_layout`（`combined` = 所有面板画在一张网格图里，`separate` = 每个子带一张图）、`plot_format`（`png` 或 `pdf`）与 `plot_norm`（`raw`、`percentile`、`robust-z`、`freq-z`）控制输出。`plot_artifacts` 列出全部生成的图像 artifact（`plot_artifact` 为首个）。

**后端**：psrstat / vap / psrchive Python 绑定  
**长任务**：否  
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/profile_measure.input.json",
  "type": "object",
  "required": [
    "archive"
  ],
  "properties": {
    "archive": {
      "type": "string"
    },
    "root": {
      "type": "string"
    },
    "standard_profile": {
      "type": "string",
      "description": "可选，标准轮廓 artifact ID"
    },
    "metrics": {
      "type": "array",
      "items": {
        "enum": [
          "snr",
          "width",
          "flux",
          "polarization",
          "dm"
        ]
      },
      "default": [
        "snr",
        "width"
      ],
      "maxItems": 5
    },
    "generate_plot": {
      "type": "boolean",
      "default": true
    },
    "plot_type": {
      "enum": [
        "profile",
        "phase_frequency",
        "subbands",
        "polarization"
      ],
      "default": "profile"
    },
    "plot_archives": {
      "type": [
        "array",
        "null"
      ],
      "items": {
        "type": "string"
      },
      "minItems": 1,
      "maxItems": 256,
      "description": "多子带绘图输入：artifact ID、相对路径、read root 下的 glob 模式或目录；默认 [archive]"
    },
    "plot_layout": {
      "enum": [
        "combined",
        "separate"
      ],
      "default": "combined",
      "description": "combined = 一张网格图；separate = 每个子带一张图"
    },
    "plot_format": {
      "enum": [
        "png",
        "pdf",
        "svg"
      ],
      "default": "png"
    },
    "plot_norm": {
      "enum": [
        "raw",
        "percentile",
        "robust-z",
        "freq-z"
      ],
      "default": "raw",
      "description": "相位-频率图缩放方式"
    },
    "plot_n_subbands": {
      "type": [
        "integer",
        "null"
      ],
      "minimum": 1,
      "maximum": 64,
      "description": "把每个 archive 的通道等分为该数量的子带面板"
    },
    "compare_archive": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Optional second archive to compare against `archive` (normalized profile overlay + difference profile + phase-frequency difference map plots).",
      "title": "Compare Archive"
    },
    "plot_shared_scale": {
      "default": false,
      "description": "Use one common colour scale across all subband panels.",
      "title": "Plot Shared Scale",
      "type": "boolean"
    },
    "plot_overlay_weights": {
      "default": false,
      "description": "Plot each subband's normalized channel weights in a strip beside its phase-frequency image.",
      "title": "Plot Overlay Weights",
      "type": "boolean"
    },
    "plot_phase_range": {
      "anyOf": [
        {
          "items": {
            "type": "number"
          },
          "maxItems": 2,
          "minItems": 2,
          "type": "array"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Zoom phase range [start, end] in turns (0..1) for profile plots.",
      "title": "Plot Phase Range"
    },
    "plot_output_name": {
      "anyOf": [
        {
          "maxLength": 128,
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Basename for subband/polarization/compare plot files.",
      "title": "Plot Output Name"
    },
    "plot_dpi": {
      "default": 150,
      "description": "Raster DPI for matplotlib plot output.",
      "maximum": 600,
      "minimum": 50,
      "title": "Plot Dpi",
      "type": "integer"
    },
    "plot_annotate": {
      "default": true,
      "description": "Annotate subband profile panels with S/N and FWHM.",
      "title": "Plot Annotate",
      "type": "boolean"
    },
    "plot_off_phase_range": {
      "anyOf": [
        {
          "items": {
            "type": "number"
          },
          "maxItems": 2,
          "minItems": 2,
          "type": "array"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Off-pulse phase range [start, end] in turns (0..1): shaded on profile panels and used for the S/N noise estimate.",
      "title": "Plot Off Phase Range"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/profile_measure.output.json",
  "type": "object",
  "required": ["result_type", "metrics", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "metrics": {
      "type": "object",
      "properties": {
        "snr": {"type": ["number", "null"]},
        "width": {
          "type": ["object", "null"],
          "properties": {
            "fwhm_bins": {"type": ["number", "null"]},
            "fwhm_deg": {"type": ["number", "null"]},
            "fwhm_ms": {"type": ["number", "null"]}
          },
          "additionalProperties": false
        },
        "flux_mjy": {"type": ["number", "null"]},
        "polarization": {
          "type": ["object", "null"],
          "additionalProperties": true
        },
        "dm": {"type": ["number", "null"]}
      },
      "additionalProperties": false
    },
    "plot_artifact": {"type": ["string", "null"]},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`

---

### 5.19 `profile_optimize`

**用途**：以轮廓 S/N 最大为目标搜索周期与 DM（pdmp）。以改正量形式报告最优周期（ms）与 DM 及其不确定度；输入 archive 永不被修改。

**后端**：pdmp  
**长任务**：是  
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/profile_optimize.input.json",
  "type": "object",
  "required": ["archive"],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Artifact ID or relative path under a read root"
    },
    "root": {"type": "string"},
    "dm_offset": {"type": "number", "default": 0.0},
    "dm_half_range": {"type": "number", "minimum": 0},
    "dm_step": {"type": "number", "exclusiveMinimum": 0},
    "period_ms": {"type": "number", "exclusiveMinimum": 0},
    "period_offset_us": {"type": "number", "default": 0.0},
    "period_half_range_us": {"type": "number", "minimum": 0},
    "period_step_us": {"type": "number", "exclusiveMinimum": 0},
    "max_channels": {"type": "integer", "minimum": 1, "maximum": 8192},
    "max_subints": {"type": "integer", "minimum": 1, "maximum": 10000},
    "standard_profile": {"type": "string"},
    "execution_mode": {"enum": ["auto", "sync", "async"], "default": "auto"}
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/profile_optimize.output.json",
  "type": "object",
  "required": ["result_type", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "best_period_ms": {"anyOf": [{"type": "number"}, {"type": "null"}]},
    "period_error_ms": {"anyOf": [{"type": "number"}, {"type": "null"}]},
    "best_dm": {"anyOf": [{"type": "number"}, {"type": "null"}]},
    "dm_error": {"anyOf": [{"type": "number"}, {"type": "null"}]},
    "best_snr": {"anyOf": [{"type": "number"}, {"type": "null"}]},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.20 `profile_smooth`

**用途**：用 psrsmooth 的自适应滤波器为剖面档案去噪：`sinc`（默认；傅里叶域，保留最强谐波，同一滤波器应用到所有极化）或 `wavelet`（`-W`；`wavelet_type` 选族+阶数，如 UD8/D4/B103，`wavelet_cutoff` 保留高于 cutoff*sqrt(2*ln(nbin)) sigma 的分量）。`normalize` 把 pol 0 归一到单位平方和（其他极化按同一因子缩放）。去噪后的档案作为新 artifact 提交，以输入为 provenance 父——是 `toa_extract`/`timing_fit` 之前自然的一步。psrsmooth 成功时完全静默（stdout/stderr 均无输出），因此以 `.sm` 输出文件为成功信号。

**后端**：psrsmooth
**长任务**：是
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/profile_smooth.input.json",
  "type": "object",
  "required": [
    "archive"
  ],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Archive to denoise (read-only input)"
    },
    "root": {
      "type": "string"
    },
    "method": {
      "enum": [
        "sinc",
        "wavelet"
      ],
      "default": "sinc",
      "description": "Adaptive filter: sinc (Fourier-domain harmonic keeping) or wavelet (-W)"
    },
    "wavelet_type": {
      "type": "string",
      "pattern": "^[HDBU][A-Z0-9]{1,5}$",
      "default": "UD8",
      "description": "Wavelet family+order code (H/D/B families, U prefix = undecimated); only used with method=wavelet"
    },
    "wavelet_cutoff": {
      "type": "number",
      "exclusiveMinimum": 0,
      "default": 1.3,
      "description": "Keep wavelet components above cutoff*sqrt(2*ln(nbin)) sigma; only used with method=wavelet"
    },
    "normalize": {
      "type": "boolean",
      "default": false,
      "description": "Normalize pol 0 to unit sum-of-squares (other polarizations scaled by the same factor) (-n)"
    },
    "output_name": {
      "type": "string",
      "maxLength": 128
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "default": "auto"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/profile_smooth.output.json",
  "type": "object",
  "required": ["result_type", "smoothed_archive", "method", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "smoothed_archive": {"$ref": "#/$defs/ArtifactRef"},
    "method": {"enum": ["sinc", "wavelet"]},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.21 `profile_stability`

**用途**：用 psrstability 研究剖面稳定性：`archives` 是逐 sub-int 分块档案（先用 archive_split `per_subint=1` 切好）。psrstability 把前 `turns` 块聚成滑动均值，之后的每块各产出一个平均剖面 artifact，因此 `n_profiles = n_archives - turns`（各块以独立文件喂入，因为 psrstability 按输入文件计数而非 sub-int 数——已在装机版验证，默认 turns=52106 时无任何输出）。`form_invariant`（-i）构造 Stokes 不变量剖面；`preserve_time_resolution`（-F）跳过最终 tscrunch。每个输出以全部输入块为 provenance 父。

**后端**： psrstability
**长任务**： yes
**Annotations**： `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/profile_stability.input.json",
  "type": "object",
  "required": [
    "archives"
  ],
  "properties": {
    "archives": {
      "type": "array",
      "items": {
        "type": "string"
      },
      "minItems": 1,
      "maxItems": 128,
      "description": "Per-sub-integration chunk archives (e.g. from archive_split with per_subint=1); n_profiles = n_archives - turns"
    },
    "root": {
      "type": "string"
    },
    "turns": {
      "type": "integer",
      "minimum": 1,
      "default": 10,
      "description": "Chunks aggregated into the running mean before averaged profiles start being emitted (-t)"
    },
    "form_invariant": {
      "type": "boolean",
      "default": false,
      "description": "Form the invariant (Stokes-invariant) profile (-i)"
    },
    "preserve_time_resolution": {
      "type": "boolean",
      "default": false,
      "description": "Do not tscrunch the averaged profiles (-F)"
    },
    "output_name": {
      "type": "string",
      "maxLength": 128
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "default": "auto"
    },
    "generate_plot": {
      "default": true,
      "description": "Render a running-profile heatmap and noise-vs-index plot.",
      "title": "Generate Plot",
      "type": "boolean"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/profile_stability.output.json",
  "type": "object",
  "required": [
    "result_type",
    "profiles",
    "n_profiles",
    "turns",
    "warnings"
  ],
  "properties": {
    "result_type": {
      "const": "completed"
    },
    "profiles": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/ArtifactRef"
      }
    },
    "n_profiles": {
      "type": "integer",
      "minimum": 0
    },
    "turns": {
      "type": "integer",
      "minimum": 1
    },
    "warnings": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/Warning"
      }
    },
    "plot_artifact": {
      "type": [
        "string",
        "null"
      ]
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---


### 5.22 `profile_pca`

**用途**：用 psrpca 对逐 sub-int 剖面差异做主成分分析：archive（需多个 sub-int）对 `standard_profile` 拟合，差异剖面被分解，psrpca 写出的每个产物都提交为 artifact——差异剖面 archive、特征向量 archive、旋转/缩放 archive，以及特征值/分解/协方差/剖面文本表（特征值每个相位 bin 一个）。运行没有产出差异 archive 时 `diffs_archive` 为 null 并带 `W_PCA_NO_DIFFS` 警告。

**后端**： psrpca
**长任务**： yes
**Annotations**： `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/profile_pca.input.json",
  "type": "object",
  "required": [
    "archive",
    "standard_profile"
  ],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Archive with multiple sub-integrations to decompose"
    },
    "standard_profile": {
      "type": "string",
      "description": "Standard profile the sub-integrations are matched against (-s)"
    },
    "root": {
      "type": "string"
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "default": "auto"
    },
    "generate_plot": {
      "default": true,
      "description": "Render eigenvalue and decomposition plots when tables parse.",
      "title": "Generate Plot",
      "type": "boolean"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/profile_pca.output.json",
  "type": "object",
  "required": [
    "result_type",
    "warnings"
  ],
  "properties": {
    "result_type": {
      "const": "completed"
    },
    "diffs_archive": {
      "oneOf": [
        {
          "$ref": "#/$defs/ArtifactRef"
        },
        {
          "type": "null"
        }
      ]
    },
    "evecs_archive": {
      "oneOf": [
        {
          "$ref": "#/$defs/ArtifactRef"
        },
        {
          "type": "null"
        }
      ]
    },
    "rotated_scaled_archive": {
      "oneOf": [
        {
          "$ref": "#/$defs/ArtifactRef"
        },
        {
          "type": "null"
        }
      ]
    },
    "eigenvalues_artifact": {
      "type": [
        "string",
        "null"
      ]
    },
    "decomposition_artifact": {
      "type": [
        "string",
        "null"
      ]
    },
    "covariance_artifact": {
      "type": [
        "string",
        "null"
      ]
    },
    "profiles_artifact": {
      "type": [
        "string",
        "null"
      ]
    },
    "warnings": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/Warning"
      }
    },
    "plot_artifact": {
      "type": [
        "string",
        "null"
      ]
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.23 `single_pulse_analyze`

**用途**：单脉冲分析（psrspa）。至少选择一种分析模式，模式分为互斥两组：(a) 相位分辨直方图（流量/偏振度/偏振角/线偏振/圆偏振）、相位区间最大振幅、线偏振-偏振角散点数据；(b) 逐脉冲检测（`find_pulses`，巨型脉冲搜索，算法来自白名单）——psrspa 的 `-a` 会提前返回并静默跳过 (a) 组，因此工具在入口直接拒绝该组合。相位分辨直方图是**每个相位 bin 一个文件**（如 nbin=1024 上取 0.3-0.7 区间会产出 411 个文件），工具把它们打包成单个文本 artifact（用 `# >>> <文件名>` 分节）。最大振幅条目携带的是相位 bin 索引（不是 turns），已对装机版本验证。直方图模式需要带 GSL 支持的 psrspa 构建。

**后端**：psrspa  
**长任务**：是  
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/single_pulse_analyze.input.json",
  "type": "object",
  "required": [
    "archive"
  ],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Artifact ID or relative path under a read root"
    },
    "root": {
      "type": "string"
    },
    "histograms": {
      "type": "array",
      "items": {
        "enum": [
          "flux",
          "poldeg",
          "polang",
          "linear",
          "circular"
        ],
        "type": "string"
      },
      "maxItems": 5,
      "default": []
    },
    "find_max_amplitude": {
      "type": "boolean",
      "default": false
    },
    "scatter_linear_pa": {
      "type": "boolean",
      "default": false
    },
    "find_pulses": {
      "type": "boolean",
      "default": false
    },
    "pulse_algorithm": {
      "type": "string",
      "default": "above"
    },
    "min_pulse_bins": {
      "type": "integer",
      "minimum": 16,
      "maximum": 65536
    },
    "phase_ranges": {
      "type": "array",
      "items": {
        "type": "number"
      },
      "minItems": 2,
      "maxItems": 16
    },
    "hist_bins": {
      "type": "integer",
      "minimum": 2,
      "maximum": 10000
    },
    "flux_hist_max": {
      "type": "number",
      "exclusiveMinimum": 0
    },
    "pol_threshold": {
      "type": "number",
      "exclusiveMinimum": 0
    },
    "log_scale": {
      "type": "boolean",
      "default": false
    },
    "mean_offset": {
      "type": "number"
    },
    "std_profile": {
      "type": "string"
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "default": "auto"
    },
    "generate_plot": {
      "default": false,
      "description": "Render a single-pulse stack plot (detected pulses overlaid) artifact.",
      "title": "Generate Plot",
      "type": "boolean"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/single_pulse_analyze.output.json",
  "type": "object",
  "required": ["result_type", "n_histogram_files", "pulses", "max_amplitudes", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "histograms_artifact": {"anyOf": [{"$ref": "#/$defs/ArtifactRef"}, {"type": "null"}]},
    "n_histogram_files": {"type": "integer", "minimum": 0},
    "pulses_artifact": {"anyOf": [{"$ref": "#/$defs/ArtifactRef"}, {"type": "null"}]},
    "pulses": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["archive_file", "subint", "flux", "phase", "width_bins", "bscrunch_factor"],
        "properties": {
          "archive_file": {"type": "string"},
          "subint": {"type": "integer", "minimum": 0},
          "flux": {"type": "number"},
          "phase": {"type": "number"},
          "width_bins": {"type": "number", "minimum": 0},
          "bscrunch_factor": {"type": "integer", "minimum": 1}
        },
        "additionalProperties": false
      }
    },
    "max_amplitudes": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["archive_file", "subint", "bscrunch_factor", "bin_min", "bin_max", "max_bin", "max_amplitude"],
        "properties": {
          "archive_file": {"type": "string"},
          "subint": {"type": "integer", "minimum": 0},
          "bscrunch_factor": {"type": "integer", "minimum": 1},
          "bin_min": {"type": "integer", "minimum": 0},
          "bin_max": {"type": "integer", "minimum": 0},
          "max_bin": {"type": "integer", "minimum": 0},
          "max_amplitude": {"type": "number"},
          "b_sigma": {"anyOf": [{"type": "number"}, {"type": "null"}]}
        },
        "additionalProperties": false
      }
    },
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.24 `dynamic_spectra`

**用途**：用 psrflux 提取逐脉冲流量动态谱：每个 sub-int 对 `standard_profile` 匹配，逐通道流量密度写成 ASCII 表（列 `isub ichan time(min) freq(MHz) flux flux_err`，头部为 #-注释；表作为文本 artifact 提交，以 archive 与标准轮廓为 provenance 父）。`align=per_profile` 逐剖面单独对齐标准（-a）；`align=none` 不做对齐拟合（-A）。解析摘要（行数、去重 sub-int/通道数、MJD0、流量方法）随结果返回——是调制指数与脉冲能量研究的基础数据（与 `single_pulse_analyze`、`profile_stability` 配套）。

**后端**： psrflux
**长任务**： yes
**Annotations**： `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/dynamic_spectra.input.json",
  "type": "object",
  "required": [
    "archive",
    "standard_profile"
  ],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Archive to extract the per-pulse flux table from (read-only input)"
    },
    "standard_profile": {
      "type": "string",
      "description": "Standard profile each sub-integration is matched against (-s)"
    },
    "root": {
      "type": "string"
    },
    "align": {
      "enum": [
        "default",
        "per_profile",
        "none"
      ],
      "default": "default",
      "description": "Standard alignment: per_profile aligns the standard to each profile separately (-a), none disables alignment fitting (-A)"
    },
    "output_name": {
      "type": "string",
      "maxLength": 128
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "default": "auto"
    },
    "generate_plot": {
      "default": true,
      "description": "Render a dynamic-spectrum heatmap (time vs frequency) artifact.",
      "title": "Generate Plot",
      "type": "boolean"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/dynamic_spectra.output.json",
  "type": "object",
  "required": [
    "result_type",
    "ds_artifact",
    "n_rows",
    "n_subints",
    "n_channels",
    "warnings"
  ],
  "properties": {
    "result_type": {
      "const": "completed"
    },
    "ds_artifact": {
      "$ref": "#/$defs/ArtifactRef"
    },
    "n_rows": {
      "type": "integer",
      "minimum": 0
    },
    "n_subints": {
      "type": "integer",
      "minimum": 0
    },
    "n_channels": {
      "type": "integer",
      "minimum": 0
    },
    "mjd0": {
      "type": [
        "number",
        "null"
      ]
    },
    "flux_method": {
      "type": [
        "string",
        "null"
      ]
    },
    "warnings": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/Warning"
      }
    },
    "plot_artifact": {
      "type": [
        "string",
        "null"
      ]
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.25 `rotation_measure_fit`

**用途**：对已校准、已 tscrunch、已消色散的 archive 拟合旋转测量（rmfit）。方法（至少一种）：暴力搜索试验 RM（`brute_force` 自动边界，或 `rm_range` 给出显式 `min,max,steps` 边界——两者互斥）、双半频带迭代精化（`refine`）、或 Noutsos+2008 二次拟合（`quadratic_window` / `quadratic_per_bin`，相位窗口单位为 turns）。`save_rm_archive=true` 时额外写出一个带每子积分辅助 RM 的新 archive artifact。rmfit 的文本输出做防御性解析；无法解析的 RM 值通过 `W_RMFIT_UNPARSED` 报告。

**后端**：rmfit  
**长任务**：是  
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/rotation_measure_fit.input.json",
  "type": "object",
  "required": [
    "archive"
  ],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Artifact ID or relative path under a read root"
    },
    "root": {
      "type": "string"
    },
    "brute_force": {
      "type": "boolean",
      "default": false
    },
    "rm_range": {
      "type": "array",
      "items": {
        "type": "number"
      },
      "minItems": 3,
      "maxItems": 3
    },
    "refine": {
      "type": "boolean",
      "default": false
    },
    "quadratic_window": {
      "type": "array",
      "items": {
        "type": "number"
      },
      "minItems": 2,
      "maxItems": 2
    },
    "quadratic_per_bin": {
      "type": "array",
      "items": {
        "type": "number"
      },
      "minItems": 2,
      "maxItems": 2
    },
    "threshold_sigma": {
      "type": "number",
      "exclusiveMinimum": 0
    },
    "rm_max_upper": {
      "type": "number",
      "minimum": 0
    },
    "rm_per_dm": {
      "type": "number",
      "exclusiveMinimum": 0
    },
    "rm_initial": {
      "type": "number"
    },
    "save_rm_archive": {
      "type": "boolean",
      "default": false
    },
    "output_name": {
      "type": "string",
      "maxLength": 128
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "default": "auto"
    },
    "generate_plot": {
      "default": false,
      "description": "Render a PA vs lambda^2 RM fit plot artifact.",
      "title": "Generate Plot",
      "type": "boolean"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/rotation_measure_fit.output.json",
  "type": "object",
  "required": [
    "result_type",
    "data_artifacts",
    "warnings"
  ],
  "properties": {
    "result_type": {
      "const": "completed"
    },
    "best_rm": {
      "anyOf": [
        {
          "type": "number"
        },
        {
          "type": "null"
        }
      ]
    },
    "best_rm_error": {
      "anyOf": [
        {
          "type": "number"
        },
        {
          "type": "null"
        }
      ]
    },
    "search_rm": {
      "anyOf": [
        {
          "type": "number"
        },
        {
          "type": "null"
        }
      ]
    },
    "search_rm_error": {
      "anyOf": [
        {
          "type": "number"
        },
        {
          "type": "null"
        }
      ]
    },
    "refined_rm": {
      "anyOf": [
        {
          "type": "number"
        },
        {
          "type": "null"
        }
      ]
    },
    "converged_iterations": {
      "anyOf": [
        {
          "type": "integer"
        },
        {
          "type": "null"
        }
      ]
    },
    "chi2_reduced": {
      "anyOf": [
        {
          "type": "number"
        },
        {
          "type": "null"
        }
      ]
    },
    "rm_archive": {
      "anyOf": [
        {
          "$ref": "#/$defs/ArtifactRef"
        },
        {
          "type": "null"
        }
      ]
    },
    "data_artifacts": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/ArtifactRef"
      }
    },
    "warnings": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/Warning"
      }
    },
    "plot_artifact": {
      "type": [
        "string",
        "null"
      ]
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.26 `rvm_fit`

**用途**：用 psrmodel 对偏振档案的位置角摆动拟合旋转矢量模型（RVM）。档案在内部被 tscrunch/fscrunch、转为 Stokes，并用头部 RM 把位置角改正到无穷频率；拟合返回 `alpha`（磁轴余纬）、`beta`（`use_beta=true`）或 `zeta`（视线余纬）、`psi0`/`phi0` 以及拟合卡方（`chisq`、`nfree`、`reduced_chisq`），单位均为度。相位范围（`include`/`exclude`/`opm`，每个为 "deg0:deg1" 脉冲经度度数）选择约束 bin 并标记正交模范围；`ortho` 切换到正交参数化；`mlgain` 使用极大似然增益；`residuals` 把拟合后的 PA（`psi`）或 Q/U（`stokes`）残差表存为文本 artifact。需要可恢复的 Stokes Q/U：不满足时（npol<4、未定标）psrmodel 以 0 退出且 stderr 只有 InvalidState 注记，psrmcp 将其映射为 `E_INVALID_INPUT`（"incomplete polarization information"）；其余情况以 `chisq=` 行而非退出码判定成功。

**后端**：psrmodel
**长任务**：否
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/rvm_fit.input.json",
  "type": "object",
  "required": [
    "archive"
  ],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Polarimetric archive with recoverable Stokes Q/U (npol>=4 or calibrated)"
    },
    "root": {
      "type": "string"
    },
    "threshold_sigma": {
      "type": "number",
      "exclusiveMinimum": 0,
      "description": "Cutoff threshold when selecting PA bins (-t)"
    },
    "guess_smooth_bins": {
      "type": "integer",
      "minimum": 1,
      "description": "Smoothing window (phase bins) used to stabilize the first guess (-smooth)"
    },
    "include": {
      "type": "array",
      "items": {
        "type": "string"
      },
      "maxItems": 8,
      "description": "Pulse-longitude degree ranges to include in the fit, 'deg0:deg1' each (--include)"
    },
    "exclude": {
      "type": "array",
      "items": {
        "type": "string"
      },
      "maxItems": 8,
      "description": "Pulse-longitude degree ranges to exclude from the fit, 'deg0:deg1' each (--exclude)"
    },
    "opm": {
      "type": "array",
      "items": {
        "type": "string"
      },
      "maxItems": 8,
      "description": "Pulse-longitude degree ranges dominated by an orthogonal polarization mode, 'deg0:deg1' each (-o)"
    },
    "ortho": {
      "type": "boolean",
      "default": false,
      "description": "Use the orthometric RVM parameterization (--ortho)"
    },
    "ml_gain": {
      "type": "boolean",
      "default": false,
      "description": "Use maximum-likelihood gains (--mlgain)"
    },
    "use_beta": {
      "type": "boolean",
      "default": false,
      "description": "Vary the impact angle beta instead of the line-of-sight colatitude zeta (--use_beta)"
    },
    "residuals": {
      "enum": [
        "none",
        "psi",
        "stokes"
      ],
      "default": "none",
      "description": "Save post-fit residuals as a text artifact: psi (position angle) or stokes (Q/U)"
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "default": "auto"
    },
    "generate_plot": {
      "default": true,
      "description": "Render a polarization profile with the fitted RVM PA curve and PA residuals.",
      "title": "Generate Plot",
      "type": "boolean"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/rvm_fit.output.json",
  "type": "object",
  "required": [
    "result_type",
    "warnings"
  ],
  "properties": {
    "result_type": {
      "const": "completed"
    },
    "psi0_deg": {
      "type": [
        "number",
        "null"
      ]
    },
    "phi0_deg": {
      "type": [
        "number",
        "null"
      ]
    },
    "alpha_deg": {
      "type": [
        "number",
        "null"
      ]
    },
    "beta_deg": {
      "type": [
        "number",
        "null"
      ]
    },
    "zeta_deg": {
      "type": [
        "number",
        "null"
      ]
    },
    "chisq": {
      "type": [
        "number",
        "null"
      ]
    },
    "nfree": {
      "type": [
        "integer",
        "null"
      ]
    },
    "reduced_chisq": {
      "type": [
        "number",
        "null"
      ]
    },
    "residuals_artifact": {
      "oneOf": [
        {
          "$ref": "#/$defs/ArtifactRef"
        },
        {
          "type": "null"
        }
      ]
    },
    "warnings": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/Warning"
      }
    },
    "plot_artifact": {
      "type": [
        "string",
        "null"
      ]
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.27 `polarization_calibrate`

**用途**：用 pac 对脉冲星 archive 做偏振（可选流量）定标。定标源二选一：`calibrators`（PolnCal / FluxCal-On / FluxCal-Off 扫描；每次调用在内存中重建定标器数据库，单次调用自包含）或 `model`（直接应用 pcm/pacv 的模型解）。模型：`singleaxis`（默认）、`polar`(`-s`)、`reception`(`-S`)。`*_match` 标志只能放宽 pac 的匹配判据（每个标志关闭一条判据）；`match_sequence` 限定只用脉冲星观测之前/之后的定标器。pac 内部会捕获单文件错误并仍以 0 退出，因此以校准输出文件是否产出判定成败；当偏振定标成功而流量定标失败时，pac 在输出名末尾追加 `P`，并报告 `W_PAC_POLN_ONLY` / `W_PAC_FLUXCAL_FAILED`（`flux_calibration=false` 时 `P` 后缀属预期，不告警）。模型解没有定标器数据库可用，流量定标被跳过并给出 `W_PAC_NO_FLUXDB`。

**后端**：pac  
**长任务**：是  
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/polarization_calibrate.input.json",
  "type": "object",
  "required": [
    "archive"
  ],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Pulsar observation: artifact ID or relative path under a read root"
    },
    "root": {
      "type": "string"
    },
    "calibrators": {
      "type": "array",
      "items": {
        "type": "string"
      },
      "minItems": 1,
      "maxItems": 64,
      "description": "Calibrator scan archives (PolnCal / FluxCal-On / FluxCal-Off); exclusive with model"
    },
    "model": {
      "type": "string",
      "description": "pcm/pacv calibrator solution archive applied directly (-A); exclusive with calibrators"
    },
    "model_type": {
      "enum": [
        "singleaxis",
        "polar",
        "reception"
      ],
      "default": "singleaxis"
    },
    "flux_calibration": {
      "type": "boolean",
      "default": true
    },
    "match_time": {
      "type": "boolean",
      "default": true,
      "description": "false disables pac's time matching criterion (-T)"
    },
    "match_coordinates": {
      "type": "boolean",
      "default": true,
      "description": "false disables pac's sky-coordinate matching criterion (-c)"
    },
    "match_instrument": {
      "type": "boolean",
      "default": true,
      "description": "false disables pac's instrument matching criterion (-Z)"
    },
    "match_frequency": {
      "type": "boolean",
      "default": true,
      "description": "false disables pac's centre-frequency matching criterion (-F)"
    },
    "match_bandwidth": {
      "type": "boolean",
      "default": true,
      "description": "false disables pac's bandwidth matching criterion (-b)"
    },
    "allow_opposite_sideband": {
      "type": "boolean",
      "default": false
    },
    "match_sequence": {
      "enum": [
        "any",
        "before",
        "after"
      ],
      "default": "any"
    },
    "per_channel_matching": {
      "type": "boolean",
      "default": false
    },
    "fscrunch_to_cal": {
      "type": "boolean",
      "default": false
    },
    "gain_normalize": {
      "type": "boolean",
      "default": false
    },
    "output_name": {
      "type": "string",
      "maxLength": 128
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "default": "auto"
    },
    "generate_plot": {
      "default": false,
      "description": "Render a polarization profile plot of the calibrated archive.",
      "title": "Generate Plot",
      "type": "boolean"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/polarization_calibrate.output.json",
  "type": "object",
  "required": [
    "result_type",
    "calibrated_archive",
    "poln_calibrated",
    "flux_calibrated",
    "warnings"
  ],
  "properties": {
    "result_type": {
      "const": "completed"
    },
    "calibrated_archive": {
      "$ref": "#/$defs/ArtifactRef"
    },
    "poln_calibrated": {
      "type": "boolean"
    },
    "flux_calibrated": {
      "type": "boolean"
    },
    "poln_calibrator_source": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ]
    },
    "flux_calibrator_source": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ]
    },
    "mean_sefd_jy": {
      "anyOf": [
        {
          "type": "number"
        },
        {
          "type": "null"
        }
      ]
    },
    "warnings": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/Warning"
      }
    },
    "plot_artifact": {
      "type": [
        "string",
        "null"
      ]
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.28 `calibrator_database`

**用途**：从定标器扫描 archive 构建 pac 定标器数据库摘要（`database.txt` artifact）。条目按头部元数据（时间、位置、频率、接收机）索引，供 pac 与脉冲星观测匹配；全部条目解析后内联返回（`entries` 的 `obs_type` 来自 archive 头部，如 PolnCal / FluxCal-On / FluxCal-Off，各类型计数在 `entry_types`）。pac 按扩展名识别定标器文件，因此列出的每个文件都必须有扩展名（否则 `E_INVALID_INPUT`）；所给扩展名会通过 `-u` 追加到 pac 默认扫描集（cf/pcal/fcal/pfit）之后。"找不到定标器"以非零码退出，表现为 `E_PROCESS_FAILED`。

**后端**：pac  
**长任务**：是  
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/calibrator_database.input.json",
  "type": "object",
  "required": [
    "calibrators"
  ],
  "properties": {
    "calibrators": {
      "type": "array",
      "items": {
        "type": "string"
      },
      "minItems": 1,
      "maxItems": 64,
      "description": "Calibrator scan archives (PolnCal / FluxCal-On / FluxCal-Off / pfit solutions); each file must have an extension"
    },
    "root": {
      "type": "string"
    },
    "output_name": {
      "type": "string",
      "maxLength": 128
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "default": "auto"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/calibrator_database.output.json",
  "type": "object",
  "required": ["result_type", "database_artifact", "n_calibrators", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "database_artifact": {"$ref": "#/$defs/ArtifactRef"},
    "n_calibrators": {"type": "integer", "minimum": 0},
    "entry_types": {"type": "object", "additionalProperties": {"type": "integer"}},
    "entries": {"type": "array", "items": {"$ref": "#/$defs/CalibratorDatabaseEntry"}},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.29 `toa_extract`

**用途**：使用标准轮廓从 archive 提取 TOA，生成 TEMPO `.tim` 文件。`include_snr=true` 时 pat 以 `-C snr` 运行，每条 TOA 行携带 `-snr <值>` 旗标；`min_snr` 按实测 S/N 过滤（否则退回启发式幅度列，`snr` 统计也基于幅度）。

**后端**：pat  
**长任务**：是  
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/toa_extract.input.json",
  "type": "object",
  "required": ["archive", "standard_profile"],
  "properties": {
    "archive": {"type": "string"},
    "root": {"type": "string"},
    "standard_profile": {"type": "string"},
    "algorithm": {
      "enum": ["PGS", "GIS", "PIS", "ZPS", "SIS", "FDM"],
      "default": "PGS"
    },
    "mjd_range": {
      "type": "array",
      "minItems": 2,
      "maxItems": 2,
      "items": {"type": "number"}
    },
    "freq_range_mhz": {
      "type": "array",
      "minItems": 2,
      "maxItems": 2,
      "items": {"type": "number", "minimum": 0}
    },
    "min_snr": {
      "type": "number",
      "minimum": 0,
      "default": 0
    },
    "include_snr": {
      "type": "boolean",
      "default": false,
      "description": "Ask pat to report each TOA's S/N (-C snr, appended as a -snr flag in tempo2 format); min_snr then filters on the measured S/N"
    },
    "output_name": {"type": "string", "maxLength": 128},
    "execution_mode": {
      "enum": ["auto", "sync", "async"],
      "default": "auto"
    }
  },
  "additionalProperties": false
}
```

语义校验：

- `mjd_range[0] <= mjd_range[1]`
- `freq_range_mhz[0] <= freq_range_mhz[1]`

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/toa_extract.output.json",
  "oneOf": [
    {"$ref": "#/$defs/AsyncAccepted"},
    {
      "type": "object",
      "required": [
        "result_type",
        "tim_artifact",
        "n_toas",
        "warnings"
      ],
      "properties": {
        "result_type": {"const": "completed"},
        "tim_artifact": {"$ref": "#/$defs/ArtifactRef"},
        "n_toas": {"type": "integer", "minimum": 0},
        "mjd_range": {
          "type": ["array", "null"],
          "items": {"type": "number"},
          "minItems": 2,
          "maxItems": 2
        },
        "snr": {
          "type": ["object", "null"],
          "properties": {
            "min": {"type": ["number", "null"]},
            "median": {"type": ["number", "null"]},
            "max": {"type": ["number", "null"]}
          },
          "additionalProperties": false
        },
        "warnings": {
          "type": "array",
          "items": {"$ref": "#/$defs/Warning"}
        }
      },
      "additionalProperties": false
    }
  ]
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`, `E_TIMEOUT`, `E_CANCELLED`, `E_QUOTA_EXCEEDED`

---

### 5.30 `timing_fit`

**用途**：使用 PINT 或 tempo2 对 `.par` + `.tim` 做计时拟合，返回更新后的 `.par`、拟合统计、残差和残差图。

**后端**：PINT worker / tempo2  
**长任务**：是  
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/timing_fit.input.json",
  "type": "object",
  "required": ["par", "tim"],
  "properties": {
    "par": {
      "type": "string",
      "description": "artifact ID 或 read root 下的 .par 相对路径"
    },
    "tim": {
      "type": "string",
      "description": "artifact ID 或 read root 下的 .tim 相对路径"
    },
    "root": {"type": "string"},
    "backend": {
      "enum": ["pint", "tempo2"],
      "default": "pint"
    },
    "fit_params": {
      "type": "array",
      "items": {
        "type": "string",
        "pattern": "^[A-Za-z0-9_]+$"
      },
      "maxItems": 50,
      "description": "缺省使用 par 文件中的 fit flags；显式提供时必须能在 par 中解析"
    },
    "weighting": {
      "enum": ["uniform", "1/sigma^2"],
      "default": "1/sigma^2"
    },
    "generate_plot": {"type": "boolean", "default": true},
    "max_iterations": {
      "type": "integer",
      "minimum": 1,
      "maximum": 1000,
      "default": 100
    },
    "output_name": {"type": "string", "maxLength": 128},
    "execution_mode": {
      "enum": ["auto", "sync", "async"],
      "default": "auto"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/timing_fit.output.json",
  "oneOf": [
    {"$ref": "#/$defs/AsyncAccepted"},
    {
      "type": "object",
      "required": [
        "result_type",
        "par_artifact",
        "fit",
        "parameters",
        "warnings"
      ],
      "properties": {
        "result_type": {"const": "completed"},
        "par_artifact": {"$ref": "#/$defs/ArtifactRef"},
        "fit": {
          "type": "object",
          "required": [
            "n_toas",
            "chi2",
            "dof",
            "reduced_chi2",
            "rms_us",
            "wrms_us"
          ],
          "properties": {
            "n_toas": {"type": "integer", "minimum": 0},
            "chi2": {"type": "number", "minimum": 0},
            "dof": {"type": "integer", "minimum": 0},
            "reduced_chi2": {"type": "number", "minimum": 0},
            "rms_us": {"type": "number", "minimum": 0},
            "wrms_us": {"type": "number", "minimum": 0}
          },
          "additionalProperties": false
        },
        "parameters": {
          "type": "array",
          "items": {
            "type": "object",
            "required": ["name", "value", "fitted"],
            "properties": {
              "name": {"type": "string"},
              "value": {"type": "number"},
              "uncertainty": {"type": ["number", "null"]},
              "units": {"type": ["string", "null"]},
              "fitted": {"type": "boolean"}
            },
            "additionalProperties": false
          }
        },
        "residuals_artifact": {"type": ["string", "null"]},
        "plot_artifacts": {
          "type": "array",
          "items": {"type": "string"}
        },
        "warnings": {
          "type": "array",
          "items": {"$ref": "#/$defs/Warning"}
        }
      },
      "additionalProperties": false
    }
  ]
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_VERSION_INCOMPATIBLE`, `E_PROCESS_FAILED`, `E_TIMEOUT`, `E_CANCELLED`

---

### 5.31 `timing_diagnose`

**用途**：对已有 `.par` + `.tim` 做残差和模型诊断，不重新拟合。可检查离群点、DM 变化、JUMP 和残差分布。

**后端**：PINT / tempo2  
**长任务**：否  
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/timing_diagnose.input.json",
  "type": "object",
  "required": ["par", "tim"],
  "properties": {
    "par": {"type": "string"},
    "tim": {"type": "string"},
    "root": {"type": "string"},
    "backend": {
      "enum": ["pint", "tempo2"],
      "default": "pint"
    },
    "checks": {
      "type": "array",
      "items": {
        "enum": [
          "outliers",
          "dm",
          "jumps",
          "reduced_chi2",
          "residual_distribution"
        ]
      },
      "default": [
        "outliers",
        "dm",
        "jumps",
        "reduced_chi2",
        "residual_distribution"
      ],
      "maxItems": 5
    },
    "outlier_sigma": {
      "type": "number",
      "minimum": 1,
      "maximum": 20,
      "default": 5
    },
    "generate_plot": {"type": "boolean", "default": true}
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/timing_diagnose.output.json",
  "type": "object",
  "required": [
    "result_type",
    "summary",
    "findings",
    "recommendations",
    "warnings"
  ],
  "properties": {
    "result_type": {"const": "completed"},
    "summary": {
      "type": "object",
      "properties": {
        "n_toas": {"type": "integer", "minimum": 0},
        "reduced_chi2": {"type": ["number", "null"]},
        "rms_us": {"type": ["number", "null"]},
        "n_outliers": {"type": "integer", "minimum": 0}
      },
      "additionalProperties": false
    },
    "findings": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["code", "severity", "message"],
        "properties": {
          "code": {"type": "string"},
          "severity": {"enum": ["info", "warning", "error"]},
          "message": {"type": "string"},
          "details": {"type": "object", "additionalProperties": true}
        },
        "additionalProperties": false
      }
    },
    "plots": {
      "type": "array",
      "items": {"type": "string"}
    },
    "recommendations": {
      "type": "array",
      "items": {"type": "string"}
    },
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_VERSION_INCOMPATIBLE`, `E_PROCESS_FAILED`

---

### 5.32 `artifact_delete`

**用途**：删除工作区 artifact：文件移动到工作区的回收站（根目录 `trash/`，保留 7 天后清除），并从会话索引中移除（`artifact_list` 不再显示）。必须 `confirm=true` —— 这是全套工具中唯一的破坏性工具；否则以 `E_INVALID_INPUT` 拒绝。父级保护：仍被其他 artifact 作为 provenance 父引用的 artifact 会以 `E_OUTPUT_CONFLICT` 拒绝，直到先删除其后代。同一 id 重复删除返回 `E_NOT_FOUND`（`idempotentHint=false`）。manifest 记录删除（append-only 日志）。

**后端**：psrmcp（workspace 存储）
**长任务**：否
**Annotations**：`readOnlyHint=false`, `destructiveHint=true`, `idempotentHint=false`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/artifact_delete.input.json",
  "type": "object",
  "required": [
    "artifact_id"
  ],
  "properties": {
    "artifact_id": {
      "type": "string",
      "pattern": "^art_[A-Za-z0-9_-]{8,64}$",
      "description": "Artifact to delete (moved to the workspace trash area, kept 7 days)"
    },
    "confirm": {
      "type": "boolean",
      "default": false,
      "description": "Must be true to execute the deletion"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/artifact_delete.output.json",
  "type": "object",
  "required": ["result_type", "artifact_id", "kind", "size_bytes", "trashed", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "artifact_id": {"type": "string"},
    "kind": {"type": "string"},
    "size_bytes": {"type": "integer", "minimum": 0},
    "trashed": {"const": true},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_OUTPUT_CONFLICT`

---


### 5.33 `pipeline_reduce`

**用途**：一次调用完成归约链，组合现有工具：`inspect`（archive_inspect）-> `fold`（dedisperse/dspsr；DM 来自 `pulsar_name`（自动从目录导出 ephemeris）、`ephemeris`（par 文件/artifact）或显式 `dm`；`fold=false` 时跳过，用于已折叠输入）-> RFI 阶段由 `rfi_strategy` 决定：默认 `scan` 只测量并报告，不消除（未要求消干扰时使用）；`clean` 运行质量优先 `rfi_scan` -> `rfi_clean`（zero_channels 来自 scan、时间维 median/MAD 裁切、逆方差权重；清洗前禁止 tscrunch）——仅在用户要求消干扰时传入；`zap` 为旧版自动 `rfi_zap`；`none` 全部跳过 -> `standard`（profile_standardize，`build_standard=true` 时）-> `measure`（profile_measure，`measure=true` 时）。组合工具规则：每一步在 `steps` 里报告自身 `status`（`ok`/`skipped`/`failed`）与 artifact；某步失败即停止链条，后续步骤报 skipped，`succeeded=false` 并以 `W_PIPELINE_STEP_FAILED` 警告携带原因——已完成的 artifact 仍然可用，直接重试相同输入即可。`final_archive` 是链上最后一个 archive artifact（折叠 -> 清洗/消噪后）；`standard_profile` 与测量指标/图一并返回。

**后端**：组合（archive_inspect / dspsr / paz / pam / psrstat）
**长任务**：是
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/pipeline_reduce.input.json",
  "type": "object",
  "required": [
    "archive"
  ],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Raw observation (PSRFITS/filterbank folded by dspsr) or an already-folded archive"
    },
    "root": {
      "type": "string"
    },
    "pulsar_name": {
      "type": "string",
      "description": "Pulsar name (e.g. J0332+5454): the ephemeris is auto-exported from the catalogue for folding"
    },
    "ephemeris": {
      "type": "string",
      "description": "Par file / par artifact ID to fold with (alternative to pulsar_name)"
    },
    "dm": {
      "type": "number",
      "exclusiveMinimum": 0,
      "description": "Direct DM override for folding (alternative to pulsar_name/ephemeris)"
    },
    "cuda": {
      "type": "string",
      "pattern": "^\\d+(,\\d+)*$",
      "description": "CUDA device list passed to the fold step (-cuda, e.g. \"0\")"
    },
    "fold": {
      "type": "boolean",
      "default": true,
      "description": "Run the dspsr folding step (false when the input is already a folded archive)"
    },
    "rfi_strategy": {
      "enum": [
        "none",
        "scan",
        "clean",
        "zap"
      ],
      "default": "scan",
      "description": "Default 'scan': rfi_scan measures and reports only, no cleaning (use when RFI removal was not requested). Pass 'clean' when the user asked for RFI removal: quality-first rfi_scan -> rfi_clean (time-aware median/MAD clipping + TSUBINT averaging + inverse-variance weights, never tscrunch before cleaning); 'zap' = legacy scan + rfi_zap channel zapping; 'none' disables RFI steps"
    },
    "rfi_method": {
      "enum": [
        "psrchive_median",
        "spectral_kurtosis",
        "bandpass",
        "channel_median",
        "lawn_mow",
        "snr_cutoff",
        "mean_offset",
        "tfzap"
      ],
      "default": "psrchive_median"
    },
    "rfi_threshold_sigma": {
      "type": "number",
      "minimum": 0.5,
      "maximum": 20,
      "default": 3.0
    },
    "build_standard": {
      "type": "boolean",
      "default": true,
      "description": "Build a standard-profile artifact from the reduced archive"
    },
    "measure": {
      "type": "boolean",
      "default": true,
      "description": "Measure profile metrics (S/N, width) on the reduced archive"
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "default": "auto"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/pipeline_reduce.output.json",
  "type": "object",
  "required": ["result_type", "succeeded", "steps", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "succeeded": {"type": "boolean"},
    "final_archive": {"oneOf": [{"$ref": "#/$defs/ArtifactRef"}, {"type": "null"}]},
    "standard_profile": {"oneOf": [{"$ref": "#/$defs/ArtifactRef"}, {"type": "null"}]},
    "rfi_report_artifact": {"type": ["string", "null"]},
    "measure_metrics": {"oneOf": [{"$ref": "#/$defs/MeasureMetrics"}, {"type": "null"}]},
    "measure_plot_artifact": {"type": ["string", "null"]},
    "steps": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["step", "status", "duration_s"],
        "properties": {
          "step": {"enum": ["inspect", "fold", "rfi_scan", "rfi_zap", "standard", "measure"]},
          "status": {"enum": ["ok", "skipped", "failed"]},
          "artifact_id": {"type": ["string", "null"]},
          "detail": {"type": ["string", "null"]},
          "duration_s": {"type": "number", "minimum": 0}
        },
        "additionalProperties": false
      }
    },
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`, `E_TIMEOUT`

---

### 5.34 `artifact_list`

**用途**：列出当前工作区的 artifact，支持按类型、时间和游标分页。

**后端**：ArtifactStore  
**长任务**：否  
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/artifact_list.input.json",
  "type": "object",
  "properties": {
    "kind": {
      "enum": [
        "archive",
        "ephemeris",
        "tim",
        "par",
        "profile",
        "mask",
        "plot",
        "residuals",
        "log",
        "catalog",
        "json",
        "other"
      ]
    },
    "limit": {
      "type": "integer",
      "minimum": 1,
      "maximum": 500,
      "default": 50
    },
    "cursor": {"type": "string"},
    "created_after": {"type": "string", "format": "date-time"}
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/artifact_list.output.json",
  "type": "object",
  "required": ["result_type", "artifacts", "count"],
  "properties": {
    "result_type": {"const": "completed"},
    "artifacts": {
      "type": "array",
      "items": {"$ref": "#/$defs/ArtifactRef"}
    },
    "count": {"type": "integer", "minimum": 0},
    "next_cursor": {"type": ["string", "null"]}
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_INTERNAL`

---

### 5.35 `job_get`

**用途**：查询异步任务状态和结果。仅在客户端不支持 MCP Tasks 扩展时作为兜底使用。可传 `wait_s`（0-600 秒）阻塞等待任务完成或超时，避免快速轮询。

**后端**：JobManager  
**长任务**：否  
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/job_get.input.json",
  "type": "object",
  "required": ["job_id"],
  "properties": {
    "job_id": {
      "type": "string",
      "pattern": "^job_[A-Za-z0-9_-]{8,64}$"
    },
    "wait_s": {
      "type": "number",
      "minimum": 0.0,
      "maximum": 600.0,
      "default": 0.0
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/job_get.output.json",
  "type": "object",
  "required": ["result_type", "job"],
  "properties": {
    "result_type": {"const": "completed"},
    "job": {"$ref": "#/$defs/JobRef"}
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_TASK_NOT_FOUND`

---

### 5.36 `job_cancel`

**用途**：请求取消异步任务。取消是协作式的：服务器先发送 `SIGTERM`，宽限期后如仍运行则 `SIGKILL` 进程组。

**后端**：JobManager  
**长任务**：否  
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=false`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/job_cancel.input.json",
  "type": "object",
  "required": ["job_id"],
  "properties": {
    "job_id": {
      "type": "string",
      "pattern": "^job_[A-Za-z0-9_-]{8,64}$"
    },
    "force": {
      "type": "boolean",
      "default": false,
      "description": "跳过宽限期，直接终止进程组"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/job_cancel.output.json",
  "type": "object",
  "required": ["result_type", "job"],
  "properties": {
    "result_type": {"const": "completed"},
    "job": {"$ref": "#/$defs/JobRef"}
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_TASK_NOT_FOUND`, `E_JOB_NOT_RUNNING`

---

### 5.37 `workflow_run`

**用途**：面向复杂多步任务的一次性有序工作流。每个步骤为 `{id?, tool, args}`；参数中整个字符串为占位符时保留 JSON 类型，内嵌占位符按文本插值。后一步用 `${<步骤id>.<点分路径>}` 引用前一步的结构化结果，通配符列表 `${id.path[*].field}` 解析为列表。步骤控制：`when`（条件；为假跳过）、`expect`（步骤后断言；失败标记 failed）、`foreach` + `item_var`（对列表每项调用一次；可用 `parallel=true` + `max_concurrency` 并发执行且保持顺序；也可给出逐项 `steps` 子工作流，子步骤可引用 `${<item_var>}` 和更早子步骤 id，外层 result 为每项最后一个子步骤的结果）、`on_error` = `stop` | `skip` | `retry` 配合 `retries`。长任务步骤强制内联执行（`execution_mode=sync`）。运行状态持久化为 JSON artifact（`run_artifact`、`run_id` `wf_...`）供 `workflow_resume` 续跑。成功时 `final_result` 为最后一个已完成步骤的结构化结果。并发/子工作流保持 result 与 `items` 顺序；`on_error=stop` 时未开始的并发元素报告为 skipped。

**小模型模式**：配置 `[server] model_profile = "small"` 时，工具列表额外包含 `run_plan`（参数 `plan_id`、`execution_mode`；输出 `WorkflowRunResult`），即 `workflow_run(plan_id=...)` 的简单封装；其余工具与参数与标准模式完全相同。

`plan_id`：可代替 `steps` 传入 `plan_processing` 返回的计划句柄，服务端直接展开已保存的计划（与 `steps` 互斥），无需客户端复制完整步骤列表。

**后端**：组合（任意已注册工具）
**长任务**：是
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/workflow_run.input.json",
  "additionalProperties": false,
  "description": "Run an ordered sequence of tool calls in a single request. Each step's\nstructured result is available to later steps through `${id.path}`\nplaceholders; long-running step tools are forced to run inline so the\nchain completes deterministically. Composite-tool rule: by default the\nfirst failure stops the chain (later steps are reported as skipped),\ncompleted artifacts stay available in `steps`, and `succeeded=false`\nreports exactly which step failed and why. Steps can be conditional\n(`when`), asserted (`expect`), batched over lists (`foreach`, optionally\n`parallel=true` with `max_concurrency`, or a per-item `steps` sub-workflow),\nand can choose an `on_error` policy (stop/skip/retry). The run state is\npersisted as a JSON artifact (`run_artifact`); use workflow_resume to\ncontinue it. Provide either `steps` or, when executing a plan returned by\nplan_processing, just its `plan_id` (the server expands the stored plan,\navoiding a copy of the full step list).",
  "properties": {
    "steps": {
      "items": {
        "additionalProperties": false,
        "description": "One step of a workflow_run chain: a registered tool plus its\narguments. Any string argument (recursively inside lists/dicts) may\nreference an earlier step's structured result with the placeholder\n`${<step-id>.<dotted.path>}`, e.g. `\"${fold.artifact.artifact_id}\"` or\n`\"${scan.suggested_mask.channels}\"`. When the whole string is a\nplaceholder the resolved value keeps its JSON type; otherwise it is\ninterpolated as text. Wildcard list expansion `${id.path[*].field}`\nresolves to a list of the field over every element (e.g.\n`\"${split.archives[*].artifact_id}\"`). Optional `when`/`expect` conditions,\n`on_error` strategies and `foreach` batching extend the step.",
        "properties": {
          "id": {
            "anyOf": [
              {
                "maxLength": 32,
                "pattern": "^[A-Za-z_][A-Za-z0-9_-]*$",
                "type": "string"
              },
              {
                "type": "null"
              }
            ],
            "default": null,
            "description": "Step name used by later ${id.path} placeholders (default: step0, step1, ...)",
            "title": "Id"
          },
          "tool": {
            "anyOf": [
              {
                "type": "string"
              },
              {
                "type": "null"
              }
            ],
            "default": null,
            "description": "Registered tool name to invoke (omit when `steps` is given)",
            "title": "Tool"
          },
          "args": {
            "additionalProperties": true,
            "description": "Tool arguments; string values may reference earlier step outputs as ${id.path.to.field} or ${id.path[*].field}",
            "title": "Args",
            "type": "object"
          },
          "when": {
            "anyOf": [
              {
                "type": "string"
              },
              {
                "type": "null"
              }
            ],
            "default": null,
            "description": "Condition evaluated BEFORE the step; when false the step is reported as skipped and the chain continues. Syntax: ${id.path} operands with == != > >= < <= joined by and/or (left-to-right); a bare placeholder is truthy-tested. Example: \"${scan.suggested_mask.n_channels} > 0\"",
            "title": "When"
          },
          "expect": {
            "anyOf": [
              {
                "type": "string"
              },
              {
                "type": "null"
              }
            ],
            "default": null,
            "description": "Post-step assertion (same syntax as when, evaluated after the step succeeds, with the step's own result in scope); a failing assertion marks the step as failed with E_PROCESS_FAILED",
            "title": "Expect"
          },
          "on_error": {
            "default": "stop",
            "description": "Failure policy: stop (end the workflow, later steps skipped), skip (record the failure but continue; the workflow is still considered completed), retry (retry the step `retries` extra times, then stop)",
            "enum": [
              "stop",
              "skip",
              "retry"
            ],
            "title": "On Error",
            "type": "string"
          },
          "retries": {
            "default": 1,
            "description": "Extra attempts used when on_error=retry (default 1)",
            "maximum": 5,
            "minimum": 0,
            "title": "Retries",
            "type": "integer"
          },
          "foreach": {
            "anyOf": [
              {
                "type": "string"
              },
              {
                "type": "null"
              }
            ],
            "default": null,
            "description": "Placeholder expression resolving to a list (e.g. \"${split.archives}\" or \"${split.archives[*].artifact_id}\"); the tool is invoked once per element with ${<item_var>...} bound to the current element. The step result is the list of per-element results (failed entries are null) and `items` reports each element; a literal JSON list string like '[\"4532\",\"4660\"]' is also accepted",
            "title": "Foreach"
          },
          "item_var": {
            "default": "item",
            "description": "Name bound to the current foreach element in args placeholders (default: item)",
            "pattern": "^[A-Za-z_][A-Za-z0-9_]*$",
            "title": "Item Var",
            "type": "string"
          },
          "steps": {
            "anyOf": [
              {
                "items": {
                  "additionalProperties": false,
                  "description": "One inner step of a foreach sub-workflow (no nested steps/foreach).",
                  "properties": {
                    "id": {
                      "anyOf": [
                        {
                          "maxLength": 32,
                          "pattern": "^[A-Za-z_][A-Za-z0-9_-]*$",
                          "type": "string"
                        },
                        {
                          "type": "null"
                        }
                      ],
                      "default": null,
                      "description": "Substep name for ${id.path} placeholders within the item",
                      "title": "Id"
                    },
                    "tool": {
                      "description": "Registered tool name to invoke",
                      "title": "Tool",
                      "type": "string"
                    },
                    "args": {
                      "additionalProperties": true,
                      "description": "Tool arguments; ${<item_var>...} and earlier substep results are available",
                      "title": "Args",
                      "type": "object"
                    },
                    "when": {
                      "anyOf": [
                        {
                          "type": "string"
                        },
                        {
                          "type": "null"
                        }
                      ],
                      "default": null,
                      "description": "Skip this substep when the condition is false",
                      "title": "When"
                    },
                    "expect": {
                      "anyOf": [
                        {
                          "type": "string"
                        },
                        {
                          "type": "null"
                        }
                      ],
                      "default": null,
                      "description": "Post-substep assertion",
                      "title": "Expect"
                    },
                    "on_error": {
                      "default": "stop",
                      "enum": [
                        "stop",
                        "skip",
                        "retry"
                      ],
                      "title": "On Error",
                      "type": "string"
                    },
                    "retries": {
                      "default": 1,
                      "maximum": 5,
                      "minimum": 0,
                      "title": "Retries",
                      "type": "integer"
                    }
                  },
                  "required": [
                    "tool"
                  ],
                  "title": "WorkflowSubStepInput",
                  "type": "object"
                },
                "maxItems": 50,
                "type": "array"
              },
              {
                "type": "null"
              }
            ],
            "default": null,
            "description": "Per-item sub-workflow for a foreach step (without `tool`): a list of {id?, tool, args?, when?, expect?, on_error?, retries?} steps executed sequentially for each element, with ${<item_var>...} and earlier substep results visible as placeholders. The outer step result is the list of each item's final substep result; all substep artifacts are reported. Requires foreach; nesting and foreach inside substeps are not supported",
            "title": "Steps"
          },
          "parallel": {
            "default": false,
            "description": "For foreach: run elements concurrently (bounded by max_concurrency). Order of `items` and `result` is preserved; with on_error=stop, unstarted elements are reported as skipped",
            "title": "Parallel",
            "type": "boolean"
          },
          "max_concurrency": {
            "default": 8,
            "description": "Maximum concurrent foreach elements when parallel=true (default 8)",
            "maximum": 64,
            "minimum": 1,
            "title": "Max Concurrency",
            "type": "integer"
          }
        },
        "title": "WorkflowStepInput",
        "type": "object"
      },
      "maxItems": 20,
      "title": "Steps",
      "type": "array"
    },
    "plan_id": {
      "anyOf": [
        {
          "maxLength": 64,
          "pattern": "^plan_[A-Za-z0-9_-]+$",
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Handle returned by plan_processing; expands the stored plan into steps (mutually exclusive with steps)",
      "title": "Plan Id"
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "title": "ExecutionMode",
      "type": "string"
    }
  },
  "type": "object"
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/workflow_run.output.json",
  "type": "object",
  "required": ["result_type", "succeeded", "steps", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "succeeded": {"type": "boolean"},
    "steps": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["id", "tool", "status", "duration_s", "artifacts"],
        "properties": {
          "id": {"type": "string"},
          "tool": {"type": "string"},
          "status": {"enum": ["ok", "failed", "skipped"]},
          "duration_s": {"type": "number", "minimum": 0},
          "summary": {"type": ["string", "null"]},
          "artifacts": {"type": "array", "items": {"type": "string"}},
          "error": {"oneOf": [{"$ref": "#/$defs/ErrorBody"}, {"type": "null"}]},
          "result": {},
          "detail": {"type": ["string", "null"]},
          "attempts": {"type": "integer", "minimum": 1},
          "tolerated": {"type": "boolean"},
          "items": {
            "type": ["array", "null"],
            "items": {
              "type": "object",
              "required": ["index", "status", "duration_s", "artifacts"],
              "properties": {
                "index": {"type": "integer", "minimum": 0},
                "status": {"enum": ["ok", "failed", "skipped"]},
                "duration_s": {"type": "number", "minimum": 0},
                "summary": {"type": ["string", "null"]},
                "artifacts": {"type": "array", "items": {"type": "string"}},
                "error": {"oneOf": [{"$ref": "#/$defs/ErrorBody"}, {"type": "null"}]},
                "result": {},
                "attempts": {"type": "integer", "minimum": 1}
              },
              "additionalProperties": false
            }
          }
        },
        "additionalProperties": false
      }
    },
    "final_result": {},
    "run_id": {"type": ["string", "null"]},
    "run_artifact": {"oneOf": [{"$ref": "#/$defs/ArtifactRef"}, {"type": "null"}]},
    "resumed": {"type": "boolean"},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`, `E_TIMEOUT`, `E_CANCELLED`

---


### 5.38 `plan_processing`

**用途**：专家规划器 + 模糊意图匹配器，用于复杂流程。给定 `goal`（`auto`、`fold`、`reduce`、`timing`、`polarization`、`single_pulse`、`stability`、`rfi_scan`、`rfi_clean`）、实际输入数据（archive、原始数据、artifact ID 或子带目录）以及可选的用户原始表述 `request`，它会用同义词关键词与流程特征（多子带、时间累加、逐通道、前后对比）模糊匹配含糊/口语化的中英文请求（如 `消干扰`、`弄干净点`、`合并子带出成品`、`前后对比`），返回 `intent`（`matched_goal`、`confidence`、`ambiguous`、`matched_keywords`、`features`、`workflow`、`recommended_tools`、`sequence`、`notes`、`alternatives`）。`goal=auto` 时以匹配到的目标生成计划；无法确定时返回空步骤与 `W_PLAN_AMBIGUOUS`，让助手先做简短澄清。它会检查已折叠 archive（格式/维度/源/频率/DM）、推断脉冲星名，并返回可直接传给 `workflow_run` 的 `steps` 列表，附 `rationale`、`validation` 检查点与 `suggestions`。简单步骤使用 `id`/`tool`/`args`；子带目录输入生成并行 `foreach` 步骤及每项子流程：逐子带 `archive_merge`（保留 sub-integration）-> 并行 `rfi_scan -> rfi_clean`（质量优先 RFI；清洗前禁止 tscrunch）-> 跨子带 `archive_merge append_frequency=true + const_phase=true` -> 未清洗时间压缩基线 -> 前后 `profile_measure` + RFI 掩码图 + `quality_check` -> 可选 `archive_split per_channel=1`。单文件原始输入会加入 dspsr `fold` 步骤；RFI 目标默认质量优先顺序（`rfi_scan -> rfi_clean`，`zero_channels` 来自 scan，逆方差权重，`rfi_zap` 仅用于坏 subint/边带）；`goal=rfi_scan` 为只读诊断；timing/polarization/single_pulse/stability 遵循手册配方。警告会提示缺少脉冲星名/DM 来源、输入已折叠、缺少校准文件、子积分过少以及逐通道拆分数量。`goal='auto'` 时，仅当请求措辞表明要消除 RFI（消干扰/RFI/clean）才加入清洗步骤；纯合并/时间累加措辞只生成合并/压缩计划。只读：不执行处理也不产生 artifact。

**方案交接**：结果携带 `plan_id`（传给 `workflow_run(plan_id=...)`；小模型模式下用 `run_plan(plan_id=...)`）、`plan_text`（服务端语言、可直接展示的方案文本：编号步骤、关键参数、输入、需确认项、检查点与确认提示）；对于单工具请求（合并文件 / 格式转换 / 拆分），返回 `direct_tool` + `direct_args` 给出精确的工具调用，此时 `steps` 为空。显式的 `goal` 和 `features` 是首选输入（最可靠）；`request` 的关键词匹配只是 `goal='auto'` 时的兜底，`features` 中每个开关都会覆盖原话（不填表示推断）。

**后端**：psrmcp（规划器；元数据检查委托 psrchive/psrcat）
**长任务**：否
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/plan_processing.input.json",
  "additionalProperties": false,
  "description": "Produce an executable workflow_run plan (step list with ${id.path}\nplaceholders) for a pulsar-processing goal, tailored to the actual input\ndata. The planner inspects the input (metadata/dimensions when it is a\nfolded archive), infers the pulsar name from the header or filename,\nand returns steps + rationale + validation checkpoints. With goal=\"auto\"\nand request=<the user's original wording>, it fuzzy-matches vague Chinese/\nEnglish phrasing (e.g. 消干扰 / 弄干净 / 合并子带出成品) to a canonical goal\nand recommended workflow (quality-first RFI by default). Read-only: it\ndoes not run any processing.",
  "properties": {
    "goal": {
      "default": "auto",
      "description": "Processing goal; 'auto' infers it from request via fuzzy natural-language matching (Chinese/English synonyms, vague wording)",
      "enum": [
        "auto",
        "fold",
        "reduce",
        "timing",
        "polarization",
        "single_pulse",
        "stability",
        "rfi_scan",
        "rfi_clean"
      ],
      "title": "Goal",
      "type": "string"
    },
    "input": {
      "description": "Data file (raw .dada/.fil or folded archive), subband directory (for multi-subband plans), or artifact ID",
      "title": "Input",
      "type": "string"
    },
    "request": {
      "anyOf": [
        {
          "maxLength": 4000,
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Original user request in natural language (may be vague/colloquial, Chinese or English). Used for fuzzy intent matching when goal='auto' and to attach recommended-workflow guidance for explicit goals",
      "title": "Request"
    },
    "features": {
      "anyOf": [
        {
          "additionalProperties": false,
          "description": "Explicit request features for plan_processing. Every flag is tri-state:\nunset (null) means \"infer from `request`\"; true/false override the wording.\nPassing the flags explicitly is more reliable than keyword matching.",
          "properties": {
            "rfi_clean": {
              "anyOf": [
                {
                  "type": "boolean"
                },
                {
                  "type": "null"
                }
              ],
              "default": null,
              "description": "Remove RFI: rfi_scan -> rfi_clean; false = no cleaning steps",
              "title": "Rfi Clean"
            },
            "rfi_scan": {
              "anyOf": [
                {
                  "type": "boolean"
                },
                {
                  "type": "null"
                }
              ],
              "default": null,
              "description": "Include a read-only rfi_scan diagnosis step",
              "title": "Rfi Scan"
            },
            "multi_subband": {
              "anyOf": [
                {
                  "type": "boolean"
                },
                {
                  "type": "null"
                }
              ],
              "default": null,
              "description": "Data is split over subbands (per-subband parallel plan)",
              "title": "Multi Subband"
            },
            "time_accumulate": {
              "anyOf": [
                {
                  "type": "boolean"
                },
                {
                  "type": "null"
                }
              ],
              "default": null,
              "description": "Time-accumulate to one sub-integration",
              "title": "Time Accumulate"
            },
            "per_channel": {
              "anyOf": [
                {
                  "type": "boolean"
                },
                {
                  "type": "null"
                }
              ],
              "default": null,
              "description": "Also produce per-channel archives",
              "title": "Per Channel"
            },
            "comparison": {
              "anyOf": [
                {
                  "type": "boolean"
                },
                {
                  "type": "null"
                }
              ],
              "default": null,
              "description": "Also produce before/after comparison products",
              "title": "Comparison"
            },
            "merge_files": {
              "anyOf": [
                {
                  "type": "boolean"
                },
                {
                  "type": "null"
                }
              ],
              "default": null,
              "description": "Merge several archives (single-tool request)",
              "title": "Merge Files"
            },
            "convert": {
              "anyOf": [
                {
                  "type": "boolean"
                },
                {
                  "type": "null"
                }
              ],
              "default": null,
              "description": "Convert the archive format (single-tool request)",
              "title": "Convert"
            },
            "split": {
              "anyOf": [
                {
                  "type": "boolean"
                },
                {
                  "type": "null"
                }
              ],
              "default": null,
              "description": "Split the archive (single-tool request)",
              "title": "Split"
            }
          },
          "title": "PlanFeatures",
          "type": "object"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Explicit request features (recommended when the request is clear); unset flags are inferred from `request`"
    },
    "root": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "title": "Root"
    },
    "pulsar_name": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Pulsar name; inferred from the archive header or filename when omitted",
      "title": "Pulsar Name"
    },
    "ephemeris": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": ".par path/artifact or pulsar name to fold/timing with",
      "title": "Ephemeris"
    },
    "dm": {
      "anyOf": [
        {
          "exclusiveMinimum": 0,
          "type": "number"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Explicit DM override for folding",
      "title": "Dm"
    },
    "nchan": {
      "anyOf": [
        {
          "maximum": 8192,
          "minimum": 1,
          "type": "integer"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Output channels for folding (default 1024)",
      "title": "Nchan"
    },
    "nbin": {
      "anyOf": [
        {
          "maximum": 1048576,
          "minimum": 1,
          "type": "integer"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Phase bins for folding (default 1024)",
      "title": "Nbin"
    },
    "cuda": {
      "anyOf": [
        {
          "maxLength": 32,
          "pattern": "^\\d+(,\\d+)*$",
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "CUDA device list for GPU folding (-cuda)",
      "title": "Cuda"
    },
    "calibrators": {
      "anyOf": [
        {
          "items": {
            "type": "string"
          },
          "maxItems": 64,
          "type": "array"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Polarization goal: PolnCal/FluxCal calibrator files (alternative to model)",
      "title": "Calibrators"
    },
    "model": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Polarization goal: pcm/pacv solution archive (alternative to calibrators)",
      "title": "Model"
    }
  },
  "required": [
    "input"
  ],
  "type": "object"
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/plan_processing.output.json",
  "type": "object",
  "required": ["result_type", "goal", "steps", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "goal": {"type": "string"},
    "input_summary": {"type": "object", "additionalProperties": true},
    "steps": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["id"],
        "properties": {
          "id": {"type": "string"},
          "tool": {"anyOf": [{"type": "string"}, {"type": "null"}]},
          "args": {"type": "object", "additionalProperties": true},
          "foreach": {"anyOf": [{"type": "string"}, {"type": "null"}]},
          "item_var": {"type": "string"},
          "parallel": {"type": "boolean"},
          "max_concurrency": {"type": "integer"},
          "steps": {"anyOf": [{"type": "array", "items": {"type": "object", "additionalProperties": true}}, {"type": "null"}]}
        },
        "additionalProperties": false
      }
    },
    "rationale": {"type": "array", "items": {"type": "string"}},
    "validation": {"type": "array", "items": {"type": "string"}},
    "suggestions": {"type": "array", "items": {"type": "string"}},
    "intent": {"type": "object", "additionalProperties": true},
    "warnings": {"type": "array", "items": {"$ref": "#/$defs/Warning"}},
    "plan_id": {
      "anyOf": [{"type": "string"}, {"type": "null"}],
      "default": null,
      "description": "Short handle for this plan; pass it to workflow_run(plan_id=...) to execute the returned steps without re-typing them"
    },
    "plan_text": {
      "anyOf": [{"type": "string"}, {"type": "null"}],
      "default": null,
      "description": "Ready-to-present plan (numbered steps, key arguments, inputs, assumptions, checks and a confirmation prompt) in the server language; show it to the user directly and ask for confirmation"
    },
    "direct_tool": {
      "anyOf": [{"type": "string"}, {"type": "null"}],
      "default": null,
      "description": "Set when the request is a single archive-level operation (merge files / convert format / split): the tool to call directly instead of running a multi-step plan (steps is then empty)"
    },
    "direct_args": {
      "anyOf": [{"type": "object", "additionalProperties": true}, {"type": "null"}],
      "default": null,
      "description": "Schema-valid arguments for direct_tool, derived from the request wording"
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_FORMAT_UNSUPPORTED`

---

### 5.39 `quality_check`

**用途**：评估 archive（可选标准轮廓、par、tim）的处理质量并给出可执行的下一步建议。内部委托 `archive_inspect`（维度/源/频率/DM）、`profile_measure`（S/N、宽度）、`rfi_scan`（逐通道 S/N 离群比例）、`archive_compare`（给定 `standard_profile` 时给出加权归约卡方），读取 `par` 的 DM 行并与头部 DM 比较（差异 >1% 报 `W_QC_DM_MISMATCH`），统计 `tim` 中可解析的 TOA 数（0 个报 `E_QC_NO_TOAS`）。规则化问题及级别：`W_QC_VERY_LOW_SNR`（S/N<4，error）/`W_QC_LOW_SNR`（<8，warning）、`W_QC_SINGLE_CHANNEL`（nchan<=1）、`W_QC_NO_FULL_STOKES`（npol<4）、`W_QC_SINGLE_SUBINT`（nsub<2）、`W_QC_MANY_RFI`（>20% 通道被标）/`W_QC_MOSTLY_RFI`（>50%，error）、`W_QC_STANDARD_MISMATCH`（chi^2>2）。存在 error 级问题时 `ok=false`。只读：只调用只读检查，不产生 artifact。在 `workflow_run`/`pipeline_reduce` 之后调用，并按 `recommendations` 行动（如低 S/N → `profile_optimize` pdmp；高 RFI → `rfi_scan` -> `rfi_clean`，仅坏 subint/边带再用 `rfi_zap`）。

**后端**：组合（archive_inspect / profile_measure / rfi_scan / archive_compare）
**长任务**：否
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/quality_check.input.json",
  "type": "object",
  "required": [
    "archive"
  ],
  "properties": {
    "archive": {
      "description": "Archive file or artifact ID to assess",
      "type": "string"
    },
    "root": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null
    },
    "standard_profile": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Optional standard profile: adds a template chi^2 comparison"
    },
    "par": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Optional .par file/artifact: checks DM consistency with the header"
    },
    "tim": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Optional .tim file/artifact: checks TOA count and format"
    },
    "generate_plot": {
      "default": true,
      "description": "Render a compact quality-summary plot artifact.",
      "title": "Generate Plot",
      "type": "boolean"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/quality_check.output.json",
  "type": "object",
  "required": [
    "result_type",
    "ok",
    "metrics",
    "issues",
    "recommendations",
    "warnings"
  ],
  "properties": {
    "result_type": {
      "const": "completed"
    },
    "ok": {
      "type": "boolean"
    },
    "metrics": {
      "type": "object",
      "additionalProperties": true
    },
    "issues": {
      "type": "array",
      "items": {
        "type": "object",
        "required": [
          "severity",
          "code",
          "message"
        ],
        "properties": {
          "severity": {
            "enum": [
              "info",
              "warning",
              "error"
            ]
          },
          "code": {
            "type": "string"
          },
          "message": {
            "type": "string"
          },
          "suggestion": {
            "type": [
              "string",
              "null"
            ]
          }
        },
        "additionalProperties": false
      }
    },
    "recommendations": {
      "type": "array",
      "items": {
        "type": "string"
      }
    },
    "warnings": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/Warning"
      }
    },
    "plot_artifact": {
      "type": [
        "string",
        "null"
      ]
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`

---


### 5.40 `workflow_resume`

**用途**：从停止处继续已持久化的 `workflow_run`。加载工作流状态 artifact（`state_artifact`：`run_artifact` 的 `art_...` ID 或路径），保留已完成步骤的报告/结果，只重跑未完成的步骤：失败的步骤以及因链条中止而被跳过的所有步骤（条件跳过的步骤和容忍的失败视为已完成，不会重跑）。由于恢复了已存储的结构化结果，续跑步骤中的 `${id.path}` 占位符继续有效。`step_args` 把步骤 id 映射到一组参数，在续跑前合并进该步骤的 args（例如修正失败步骤的参数或补上缺失项）。续跑保持同一 `run_id`，提交新的状态 artifact，并返回 `resumed=true`；若没有待执行步骤则返回已存结果并带 `W_WORKFLOW_NOTHING_TO_RESUME` info 警告。长任务；支持异步与取消。

**后端**：psrmcp（工作流引擎）
**长任务**：是
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/workflow_resume.input.json",
  "type": "object",
  "required": [
    "state_artifact"
  ],
  "properties": {
    "state_artifact": {
      "description": "The workflow_run run_artifact ID (art_...) or a path to the saved state JSON",
      "type": "string"
    },
    "root": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null
    },
    "step_args": {
      "anyOf": [
        {
          "additionalProperties": {
            "additionalProperties": true,
            "type": "object"
          },
          "maxProperties": 20,
          "type": "object"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Mapping step-id -> arguments merged into that step's args before resuming"
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "type": "string"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/workflow_resume.output.json",
  "type": "object",
  "required": ["result_type", "succeeded", "steps", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "succeeded": {"type": "boolean"},
    "steps": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["id", "tool", "status", "duration_s", "artifacts"],
        "properties": {
          "id": {"type": "string"},
          "tool": {"type": "string"},
          "status": {"enum": ["ok", "failed", "skipped"]},
          "duration_s": {"type": "number", "minimum": 0},
          "summary": {"type": ["string", "null"]},
          "artifacts": {"type": "array", "items": {"type": "string"}},
          "error": {"oneOf": [{"$ref": "#/$defs/ErrorBody"}, {"type": "null"}]},
          "result": {},
          "detail": {"type": ["string", "null"]},
          "attempts": {"type": "integer", "minimum": 1},
          "tolerated": {"type": "boolean"},
          "items": {
            "type": ["array", "null"],
            "items": {
              "type": "object",
              "required": ["index", "status", "duration_s", "artifacts"],
              "properties": {
                "index": {"type": "integer", "minimum": 0},
                "status": {"enum": ["ok", "failed", "skipped"]},
                "duration_s": {"type": "number", "minimum": 0},
                "summary": {"type": ["string", "null"]},
                "artifacts": {"type": "array", "items": {"type": "string"}},
                "error": {"oneOf": [{"$ref": "#/$defs/ErrorBody"}, {"type": "null"}]},
                "result": {},
                "attempts": {"type": "integer", "minimum": 1}
              },
              "additionalProperties": false
            }
          }
        },
        "additionalProperties": false
      }
    },
    "final_result": {},
    "run_id": {"type": ["string", "null"]},
    "run_artifact": {"oneOf": [{"$ref": "#/$defs/ArtifactRef"}, {"type": "null"}]},
    "resumed": {"type": "boolean"},
    "warnings": {
      "type": "array",
      "items": {"$ref": "#/$defs/Warning"}
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_PROCESS_FAILED`, `E_TIMEOUT`, `E_CANCELLED`

---


### 5.41 `toa_merge`

**用途**：把一个或多个 TEMPO 格式 `.tim` 文件（读根下的路径或 TIM artifact ID）合并为单个 `.tim` artifact。TOA 行使用与 `toa_extract` 相同的 tempo 格式解析启发式，原文保留在同一个 `FORMAT 1` 头下，默认按 MJD 排序（`sort_by_mjd=false` 保持输入顺序）。没有可解析 TOA 的文件跳过并给出 `W_TOA_MERGE_EMPTY` 警告；全部无可解析 TOA 时以 `E_INVALID_INPUT` 失败。输入的 artifact 作为 provenance 父。

**后端**：psrmcp（tim 合并）
**长任务**：否
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/toa_merge.input.json",
  "type": "object",
  "required": [
    "tims"
  ],
  "properties": {
    "tims": {
      "description": ".tim files (paths under a read root) or TIM artifact IDs to merge",
      "items": {
        "type": "string"
      },
      "maxItems": 200,
      "minItems": 1,
      "type": "array"
    },
    "root": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null
    },
    "sort_by_mjd": {
      "default": true,
      "description": "Sort the merged TOAs by MJD (stable)",
      "type": "boolean"
    },
    "output_name": {
      "anyOf": [
        {
          "maxLength": 128,
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/toa_merge.output.json",
  "type": "object",
  "required": ["result_type", "artifact", "n_inputs", "n_toas", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "artifact": {"$ref": "#/$defs/ArtifactRef"},
    "n_inputs": {"type": "integer", "minimum": 1},
    "n_toas": {"type": "integer", "minimum": 0},
    "mjd_range": {"type": ["array", "null"], "items": {"type": "number"}},
    "warnings": {"type": "array", "items": {"$ref": "#/$defs/Warning"}}
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`

---

### 5.42 `pipeline_timing`

**用途**：一次调用完成多档案计时流水线：星历（`.par` 路径/artifact 直接使用；脉冲星名通过 `ephemeris_export` 导出）-> 标准轮廓（给定 `standard_profile` 则复用，否则用第一个档案经 `profile_standardize` 生成）-> 每个档案 `toa_extract`（pat）-> `toa_merge` -> `timing_fit`（默认 PINT 或 tempo2）-> `timing_diagnose`。单个档案的 TOA 失败（如档案不可读）在 `archives` 中带错误报告并被容忍，只要至少一个档案产出 TOA；产出 0 个 TOA 的档案被排除并给 `W_TIMING_NO_TOAS` 警告。无任何 TOA 或拟合失败时 `succeeded=false`，已产出的 artifact 仍保留在结果中。成功时结果携带标准轮廓、导出的 par、合并后的 tim、拟合后 par、拟合统计（`fit`）、参数表、残差/图以及诊断摘要/发现/建议。`output_name` 作为生成 artifact 名称前缀。

**后端**：组合（catalog / psrchive pam+pat / psrmcp tim 合并 / PINT 或 tempo2）
**长任务**：是
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/pipeline_timing.input.json",
  "type": "object",
  "required": [
    "archives"
  ],
  "properties": {
    "archives": {
      "description": "Folded archive files or artifact IDs (one per epoch)",
      "items": {
        "type": "string"
      },
      "maxItems": 200,
      "minItems": 1,
      "type": "array"
    },
    "root": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null
    },
    "pulsar_name": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Pulsar name (for ephemeris export when ephemeris is omitted)"
    },
    "ephemeris": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": ".par path/artifact or pulsar name (exported)"
    },
    "standard_profile": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Standard profile shared by all archives; built from the first archive when omitted"
    },
    "toa_algorithm": {
      "default": "PGS",
      "enum": [
        "PGS",
        "GIS",
        "PIS",
        "ZPS",
        "SIS",
        "FDM"
      ],
      "type": "string"
    },
    "min_snr": {
      "default": 0,
      "minimum": 0,
      "type": "number"
    },
    "include_snr": {
      "default": false,
      "type": "boolean"
    },
    "backend": {
      "default": "pint",
      "enum": [
        "pint",
        "tempo2"
      ],
      "type": "string"
    },
    "fit_params": {
      "anyOf": [
        {
          "items": {
            "type": "string"
          },
          "maxItems": 50,
          "type": "array"
        },
        {
          "type": "null"
        }
      ],
      "default": null
    },
    "weighting": {
      "default": "1/sigma^2",
      "enum": [
        "uniform",
        "1/sigma^2"
      ],
      "type": "string"
    },
    "max_iterations": {
      "default": 100,
      "maximum": 1000,
      "minimum": 1,
      "type": "integer"
    },
    "output_name": {
      "anyOf": [
        {
          "maxLength": 128,
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "type": "string"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/pipeline_timing.output.json",
  "type": "object",
  "required": ["result_type", "succeeded", "n_archives", "archives", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "succeeded": {"type": "boolean"},
    "n_archives": {"type": "integer", "minimum": 0},
    "archives": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["archive", "status"],
        "properties": {
          "archive": {"type": "string"},
          "status": {"enum": ["ok", "failed"]},
          "tim_artifact": {"type": ["string", "null"]},
          "n_toas": {"type": ["integer", "null"]},
          "error": {"oneOf": [{"$ref": "#/$defs/ErrorBody"}, {"type": "null"}]}
        },
        "additionalProperties": false
      }
    },
    "standard_profile": {"oneOf": [{"$ref": "#/$defs/ArtifactRef"}, {"type": "null"}]},
    "ephemeris_par": {"oneOf": [{"$ref": "#/$defs/ArtifactRef"}, {"type": "null"}]},
    "merged_tim_artifact": {"oneOf": [{"$ref": "#/$defs/ArtifactRef"}, {"type": "null"}]},
    "fit_par_artifact": {"oneOf": [{"$ref": "#/$defs/ArtifactRef"}, {"type": "null"}]},
    "fit": {
      "oneOf": [
        {
          "type": "object",
          "required": ["n_toas", "chi2", "dof", "reduced_chi2", "rms_us", "wrms_us"],
          "properties": {
            "n_toas": {"type": "integer", "minimum": 0},
            "chi2": {"type": "number", "minimum": 0},
            "dof": {"type": "integer", "minimum": 0},
            "reduced_chi2": {"type": "number", "minimum": 0},
            "rms_us": {"type": "number", "minimum": 0},
            "wrms_us": {"type": "number", "minimum": 0}
          },
          "additionalProperties": false
        },
        {"type": "null"}
      ]
    },
    "parameters": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["name", "value", "fitted"],
        "properties": {
          "name": {"type": "string"},
          "value": {"type": "number"},
          "uncertainty": {"type": ["number", "null"]},
          "units": {"type": ["string", "null"]},
          "fitted": {"type": "boolean"}
        },
        "additionalProperties": false
      }
    },
    "residuals_artifact": {"type": ["string", "null"]},
    "plot_artifacts": {"type": "array", "items": {"type": "string"}},
    "diagnose_summary": {
      "oneOf": [
        {
          "type": "object",
          "required": ["n_toas", "n_outliers"],
          "properties": {
            "n_toas": {"type": "integer", "minimum": 0},
            "reduced_chi2": {"type": ["number", "null"]},
            "rms_us": {"type": ["number", "null"]},
            "n_outliers": {"type": "integer", "minimum": 0}
          },
          "additionalProperties": false
        },
        {"type": "null"}
      ]
    },
    "diagnose_findings": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["code", "severity", "message"],
        "properties": {
          "code": {"type": "string"},
          "severity": {"enum": ["info", "warning", "error"]},
          "message": {"type": "string"},
          "details": {"type": "object"}
        },
        "additionalProperties": false
      }
    },
    "diagnose_recommendations": {"type": "array", "items": {"type": "string"}},
    "warnings": {"type": "array", "items": {"$ref": "#/$defs/Warning"}}
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_EPHEMERIS_MISMATCH`, `E_PROCESS_FAILED`, `E_TIMEOUT`

---


### 5.43 `compare_timing_models`

**用途**：对同一组 par/tim 分别用 PINT 和 tempo2 拟合后比较结果。两次拟合都通过 `timing_fit` 执行（PINT worker；tempo2 使用已验证的 `-outpar`/`-residuals` 契约——统计量来自 stdout 与 residuals 表，参数来自 stdout 参数表）。结果包含各后端摘要（`pint`、`tempo2`：n_toas、chi2、dof、reduced_chi2、rms_us、wrms_us、拟合后 par artifact、残差 artifact、图、参数表、警告）、两套输出共有参数的差异 `parameter_differences`（PINT − tempo2，含相对差异与不确定度）以及残差统计差异（`rms_difference_us`、`wrms_difference_us`、`reduced_chi2_difference`）。任一后端失败时 `succeeded=false`，另一后端的结果仍返回并附 `W_COMPARE_BACKEND_FAILED` 警告。推荐项会标出 RMS 差异超过 10% 或两者一致。

**后端**：PINT + tempo2
**长任务**：是
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/compare_timing_models.input.json",
  "type": "object",
  "required": [
    "par",
    "tim"
  ],
  "properties": {
    "par": {
      "description": "Initial timing model .par (path or par artifact ID)",
      "type": "string"
    },
    "tim": {
      "description": "TOA .tim file (path or tim artifact ID)",
      "type": "string"
    },
    "root": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null
    },
    "fit_params": {
      "anyOf": [
        {
          "items": {
            "type": "string"
          },
          "maxItems": 50,
          "type": "array"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Parameters to fit (default: the par's FIT flags)"
    },
    "weighting": {
      "default": "1/sigma^2",
      "enum": [
        "uniform",
        "1/sigma^2"
      ],
      "type": "string"
    },
    "max_iterations": {
      "default": 100,
      "maximum": 1000,
      "minimum": 1,
      "type": "integer"
    },
    "generate_plot": {
      "default": true,
      "type": "boolean"
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "type": "string"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/compare_timing_models.output.json",
  "type": "object",
  "required": ["result_type", "succeeded", "parameter_differences", "recommendations", "warnings"],
  "properties": {
    "result_type": {"const": "completed"},
    "succeeded": {"type": "boolean"},
    "pint": {
      "oneOf": [
        {
          "type": "object",
          "required": ["backend"],
          "properties": {
            "backend": {"const": "pint"},
            "n_toas": {"type": ["integer", "null"]},
            "chi2": {"type": ["number", "null"]},
            "dof": {"type": ["integer", "null"]},
            "reduced_chi2": {"type": ["number", "null"]},
            "rms_us": {"type": ["number", "null"]},
            "wrms_us": {"type": ["number", "null"]},
            "par_artifact": {"oneOf": [{"$ref": "#/$defs/ArtifactRef"}, {"type": "null"}]},
            "residuals_artifact": {"type": ["string", "null"]},
            "plot_artifacts": {"type": "array", "items": {"type": "string"}},
            "parameters": {"type": "array", "items": {"type": "object"}},
            "warnings": {"type": "array", "items": {"$ref": "#/$defs/Warning"}}
          },
          "additionalProperties": false
        },
        {"type": "null"}
      ]
    },
    "tempo2": {
      "oneOf": [
        {
          "type": "object",
          "required": ["backend"],
          "properties": {
            "backend": {"const": "tempo2"},
            "n_toas": {"type": ["integer", "null"]},
            "chi2": {"type": ["number", "null"]},
            "dof": {"type": ["integer", "null"]},
            "reduced_chi2": {"type": ["number", "null"]},
            "rms_us": {"type": ["number", "null"]},
            "wrms_us": {"type": ["number", "null"]},
            "par_artifact": {"oneOf": [{"$ref": "#/$defs/ArtifactRef"}, {"type": "null"}]},
            "residuals_artifact": {"type": ["string", "null"]},
            "plot_artifacts": {"type": "array", "items": {"type": "string"}},
            "parameters": {"type": "array", "items": {"type": "object"}},
            "warnings": {"type": "array", "items": {"$ref": "#/$defs/Warning"}}
          },
          "additionalProperties": false
        },
        {"type": "null"}
      ]
    },
    "parameter_differences": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["name", "pint_value", "tempo2_value", "difference"],
        "properties": {
          "name": {"type": "string"},
          "pint_value": {"type": "number"},
          "tempo2_value": {"type": "number"},
          "difference": {"type": "number"},
          "relative_difference": {"type": ["number", "null"]},
          "pint_uncertainty": {"type": ["number", "null"]},
          "tempo2_uncertainty": {"type": ["number", "null"]},
          "units": {"type": ["string", "null"]}
        },
        "additionalProperties": false
      }
    },
    "rms_difference_us": {"type": ["number", "null"]},
    "wrms_difference_us": {"type": ["number", "null"]},
    "reduced_chi2_difference": {"type": ["number", "null"]},
    "recommendations": {"type": "array", "items": {"type": "string"}},
    "warnings": {"type": "array", "items": {"$ref": "#/$defs/Warning"}}
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`, `E_TIMEOUT`

---

### 5.44 `session_summary`

**用途**：一次只读调用总结当前会话：artifact 总数与 `counts_by_kind`；最近 `limit` 个 artifact（最新在前，含文件名、类型、格式、大小、provenance 工具与父级）；`reusable` —— 各可复用角色的最新 artifact ID（`latest_archive`、`latest_standard_profile`、`latest_ephemeris`（含 ephemeris/par）、`latest_tim`、`latest_mask`、`latest_plot`、`latest_workflow_state`（workflow-state artifact））；`include_calls=true` 时最近 10 次调用的 `recent_calls`（工具、成功标志、摘要、输出 artifact ID、时间）；以及规则化的 `suggested_next`（最新 workflow 状态 `succeeded=false` 时建议 `workflow_resume`；对最新 archive 建议 `quality_check`/`plan_processing`；有标准轮廓但无 tim 时建议 `toa_extract`；有 tim 与星历时建议 `timing_fit`/`compare_timing_models`；空会话给起步提示）。列表省略旧 artifact 时附 `W_SESSION_TRUNCATED` info 警告。

**后端**：psrmcp（工作区存储 + 调用日志）
**长任务**：否
**Annotations**：`readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/session_summary.input.json",
  "type": "object",
  "required": [],
  "properties": {
    "limit": {
      "default": 100,
      "description": "Maximum number of recent artifacts to list (counts cover all artifacts)",
      "maximum": 500,
      "minimum": 1,
      "type": "integer"
    },
    "include_calls": {
      "default": true,
      "description": "Include the most recent tool calls",
      "type": "boolean"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/session_summary.output.json",
  "type": "object",
  "required": [
    "result_type",
    "total_artifacts",
    "counts_by_kind",
    "artifacts",
    "reusable",
    "recent_calls",
    "suggested_next",
    "warnings"
  ],
  "properties": {
    "result_type": {
      "const": "completed"
    },
    "total_artifacts": {
      "type": "integer",
      "minimum": 0
    },
    "counts_by_kind": {
      "type": "object",
      "additionalProperties": {
        "type": "integer"
      }
    },
    "artifacts": {
      "type": "array",
      "items": {
        "type": "object",
        "required": [
          "artifact_id",
          "filename",
          "kind",
          "format",
          "size_bytes"
        ],
        "properties": {
          "artifact_id": {
            "type": "string"
          },
          "filename": {
            "type": "string"
          },
          "kind": {
            "type": "string"
          },
          "format": {
            "type": "string"
          },
          "size_bytes": {
            "type": "integer",
            "minimum": 0
          },
          "tool": {
            "type": [
              "string",
              "null"
            ]
          },
          "parents": {
            "type": "array",
            "items": {
              "type": "string"
            }
          },
          "created_at": {
            "type": [
              "string",
              "null"
            ]
          }
        },
        "additionalProperties": false
      }
    },
    "reusable": {
      "type": "object",
      "properties": {
        "latest_archive": {
          "type": [
            "string",
            "null"
          ]
        },
        "latest_standard_profile": {
          "type": [
            "string",
            "null"
          ]
        },
        "latest_ephemeris": {
          "type": [
            "string",
            "null"
          ]
        },
        "latest_tim": {
          "type": [
            "string",
            "null"
          ]
        },
        "latest_mask": {
          "type": [
            "string",
            "null"
          ]
        },
        "latest_plot": {
          "type": [
            "string",
            "null"
          ]
        },
        "latest_workflow_state": {
          "type": [
            "string",
            "null"
          ]
        }
      },
      "additionalProperties": false
    },
    "recent_calls": {
      "type": "array",
      "items": {
        "type": "object",
        "required": [
          "tool",
          "ok"
        ],
        "properties": {
          "tool": {
            "type": "string"
          },
          "ok": {
            "type": "boolean"
          },
          "summary": {
            "type": [
              "string",
              "null"
            ]
          },
          "outputs": {
            "type": "array",
            "items": {
              "type": "string"
            }
          },
          "at": {
            "type": [
              "string",
              "null"
            ]
          }
        },
        "additionalProperties": false
      }
    },
    "suggested_next": {
      "type": "array",
      "items": {
        "type": "string"
      }
    },
    "warnings": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/Warning"
      }
    },
    "process_summary": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Path of the human-readable process summary (summary.md) when the process directory is enabled; it holds the step list, artifact links and reproduction.sh"
    }
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`

---


### 5.45 `rfi_clean`

**用途**：对已折叠 archive（PSRFITS 或 PSRARCHIVE，经 psrconv 规范化为 PSRFITS）做鲁棒 RFI 清洗：对每个（偏振、通道、相位 bin）跨 sub-integration 计算中位数与 MAD，截断偏离超过 `threshold_sigma` * 1.4826 * MAD 的样本（默认 3），对保留样本按 TSUBINT 加权平均（尊重已有零权重通道/sub-int），压缩为单个 sub-integration，并写入逐通道权重，输出新的 PSRFITS archive artifact。`weighting=inverse_variance`（默认）按清洗后总强度离脉冲噪声的 `1/noise^2` 加权（归一化到好通道权重中位数=1）；`weighting=uniform` 好通道权重为 1。`zero_channels` 强制通道权重为 0（可传入 `rfi_scan` 的 `suggested_mask.channels`）；`off_phase_ranges` 为 `[start, end]` 相位（0-1，如 `[[0.0, 0.38], [0.47, 1.0]]`），留空则从模板轮廓自动检测离脉冲区。内部流程：psrconv -> pam -T 模板 -> 隔离的 astropy/numpy worker（rfi_worker）；输出单 sub-int，含逐（偏振, 通道）DAT_SCL、零 DAT_OFFS 与 DAT_WTS。绝不修改输入。`generate_plot=true`（默认）时还会生成消除 RFI 前后轮廓对比 PNG artifact（`plot_artifact`）：两条轮廓均为通道求和并按峰值归一化，清洗前为蓝色虚线，清洗后为红色实线。长任务；支持异步与取消。

**后端**：psrchive + astropy/numpy worker
**长任务**：是
**Annotations**：`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### 输入 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/rfi_clean.input.json",
  "type": "object",
  "required": [
    "archive"
  ],
  "properties": {
    "archive": {
      "type": "string"
    },
    "root": {
      "type": "string"
    },
    "threshold_sigma": {
      "type": "number",
      "minimum": 0.5,
      "maximum": 20.0,
      "default": 3.0
    },
    "off_phase_ranges": {
      "type": "array",
      "maxItems": 8,
      "items": {
        "type": "array",
        "items": {
          "type": "number"
        }
      }
    },
    "weighting": {
      "enum": [
        "inverse_variance",
        "uniform"
      ],
      "default": "inverse_variance"
    },
    "zero_channels": {
      "type": "array",
      "maxItems": 8192,
      "items": {
        "type": "integer",
        "minimum": 0
      }
    },
    "output_name": {
      "type": "string",
      "maxLength": 128
    },
    "generate_plot": {
      "type": "boolean",
      "default": true
    },
    "execution_mode": {
      "enum": [
        "auto",
        "sync",
        "async"
      ],
      "default": "auto"
    }
  },
  "additionalProperties": false
}
```

#### 输出 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/rfi_clean.output.json",
  "type": "object",
  "required": [
    "result_type", "artifact", "n_subints_in", "threshold_sigma", "off_mode",
    "off_bins", "weighting", "zero_channels", "weights", "warnings"
  ],
  "properties": {
    "result_type": {"const": "completed"},
    "artifact": {"$ref": "#/$defs/ArtifactRef"},
    "n_subints_in": {"type": "integer", "minimum": 0},
    "threshold_sigma": {"type": "number"},
    "off_mode": {"type": "string"},
    "off_bins": {"type": "integer", "minimum": 0},
    "weighting": {"type": "string"},
    "zero_channels": {"type": "array", "items": {"type": "integer", "minimum": 0}},
    "weights": {
      "type": "object",
      "required": ["n_zero", "n_channels"],
      "properties": {
        "min": {"type": ["number", "null"]},
        "median": {"type": ["number", "null"]},
        "max": {"type": ["number", "null"]},
        "n_zero": {"type": "integer", "minimum": 0},
        "n_channels": {"type": "integer", "minimum": 0}
      },
      "additionalProperties": false
    },
    "median_keep_fraction": {"type": ["number", "null"]},
    "min_keep_fraction": {"type": ["number", "null"]},
    "noise_median": {"type": ["number", "null"]},
    "plot_artifact": {"type": ["string", "null"]},
    "warnings": {"type": "array", "items": {"$ref": "#/$defs/Warning"}}
  },
  "additionalProperties": false
}
```

#### 错误码

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`, `E_QUOTA_EXCEEDED`

---

### 5.46 `presto_rfifind`

- **用途**：用 `rfifind` 为搜索模式原始数据（`.fil` filterbank 或 `.fits` PSRFITS）生成时间/频率 RFI 掩膜。返回二进制 `.mask` 产物（供 `presto_prepdata`/`presto_prepfold` 的 `mask=...` 使用）、解析后的 zap 摘要（`mask`）、可选的 `.inf` 产物与 PostScript 掩膜图。伴随的 `.stats` 文件保存在 mask 同目录，供 PRESTO 计算 padding 值。
- **输入**：`input`（.fil/.fits 路径或 artifact ID）、`root`、`time_s`、`blocks`、`clip_sigma`、`zerodm`、`threads`、`execution_mode`
- **输出**：`mask_artifact`、`inf_artifact`、`plot_artifact`（默认 PNG，可用 `plot_format=pdf`）、`ps_artifact`（仅 `keep_ps=true` 或转换失败时保留）、`mask`（`PrestoMaskInfo`）、`log_artifact`、`duration_s`、`warnings`

### 5.47 `presto_prepdata`

- **用途**：用 `prepdata` 在给定 DM 上对搜索模式原始数据消色散，生成浮点时间序列（`.dat`，`shorts=true` 时为 `.sdat`）与元数据（`.inf`）；可应用 rfifind 掩膜、降采样、去零 DM 或经典 tempo 质心化（默认 `barycenter=false` -> `-nobary`）。
- **输入**：`input`、`root`、`dm`（必填）、`mask`、`downsamp`、`numout`、`shorts`、`barycenter`、`zerodm`、`threads`、`output_name`、`execution_mode`
- **输出**：`dat_artifact`、`inf_artifact`、`dm`、`n_samples`、`n_padding_samples`、`mean`、`std`、`min_value`、`max_value`、`log_artifact`、`duration_s`、`warnings`

### 5.48 `presto_accelsearch`

- **用途**：用 `accelsearch` 对消色散时间序列（`.dat/.sdat` + `.inf`）做傅里叶周期/加速搜索。返回按 sigma 排序的候选、JSON 候选产物、原始 ACCEL 文本表和用于折叠的二进制 `.cand` 产物（`accel_file_artifact`）。`zmax=0` 为快速周期搜索；`zmax>0` 搜索加速度（双星脉冲星）。注意 accelsearch 从输入文件名派生输出前缀（没有 `-o`）。
- **输入**：`dat`、`inf`、`root`、`numharm`、`zmax`、`wmax`、`sigma`、`rlo`、`rhi`、`flo`、`fhi`、`threads`、`noharmpolish`、`noharmremove`、`output_name`、`execution_mode`
- **输出**：`candidate_files`（`text_artifact`、`cand_artifact`、`candidates`）、`candidates_artifact`、`accel_file_artifact`、`accel_text_artifact`、`candidates`、`best_candidate`、`n_candidates`、`log_artifact`、`duration_s`、`warnings`

### 5.49 `presto_single_pulse_search`

- **用途**：用 `single_pulse_search.py -p` 对消色散时间序列（`.dat/.sdat` + `.inf`）做单脉冲搜索。返回按 sigma 排序的事件（内联最多 200 条）、原始 `.singlepulse` 表产物与 JSON 事件产物。
- **输入**：`dat`、`inf`、`root`、`threshold`、`maxwidth_s`、`fast`、`nobadblocks`、`output_name`、`execution_mode`
- **输出**：`singlepulse_artifact`、`events_artifact`、`events`（`dm`、`sigma`、`time_s`、`sample`、`downfactor`）、`n_events`、`max_sigma`、`log_artifact`、`duration_s`、`warnings`

### 5.50 `presto_prepfold`

- **用途**：用 `prepfold` 折叠搜索模式原始数据（`.fil/.fits`）或时间序列（`.dat/.sdat`），可指定已知周期（`period_s`，可选 `period_dot`/`period_dotdot`）或 accelsearch 候选（`accel_file` = 二进制 `.cand` 产物 + `accel_cand` = 从 1 开始的候选序号 + `inf` = 对应 `.inf` 元数据）。输出折叠 `.pfd` archive 产物、解析后的 `.bestprof` 统计（`best_profile`）、`.bestprof` 文本产物，以及由 PRESTO 生成的候选诊断图（`.pfd.ps` 经 Ghostscript + pdftoppm 转为 PNG（默认）或 PDF（`plot_format=png|pdf`），`plot_artifact` 为对应 plot 产物；转换不可用时回退为 `.ps`）；原始 PostScript 仅在 `keep_ps=true` 或回退时保留为 `ps_artifact`。默认天顶心折叠（`-topo`）；`topocentric=false` 使用经典 tempo 质心化。`search=false` 添加 `-nosearch` 进行快速固定参数折叠。
- **输入**：`input`、`root`、`dm`、`period_s`、`period_dot`、`period_dotdot`、`accel_file`、`accel_cand`、`inf`、`mask`、`nbin`、`nsub`、`npart`、`topocentric`、`zerodm`、`search`、`threads`、`output_name`、`plot_format`、`keep_ps`、`execution_mode`
- **输出**：`folded_artifact`、`bestprof_artifact`、`plot_artifact`（默认 PNG，可用 `plot_format=pdf` 输出 PDF，转换不可用时为 .ps）、`ps_artifact`（仅 `keep_ps=true` 或回退时保留）、`best_profile`、`log_artifact`、`duration_s`、`warnings`
- **错误码**：`E_INVALID_INPUT`（周期/候选参数缺失或冲突、accel_file 缺少 `.inf`、非 `.cand` 文件）、`E_ENV_MISSING`、`E_FORMAT_UNSUPPORTED`、`E_PROCESS_FAILED`、`E_CANCELLED`

### 5.52 `presto_candidate_plot`

- **用途**：从已折叠候选（`.pfd` 和/或 `.bestprof` 产物/路径）生成 PRESTO 候选诊断图。若有 PRESTO `.pfd.ps` 候选图（作为 `.pfd` 的子产物或外部文件的同目录文件），用 Ghostscript + pdftoppm 转为正向 PNG/PDF；否则用 matplotlib 绘制最佳轮廓与统计信息。返回 plot 产物。
- **输入**：`pfd`、`bestprof`（至少提供一个）、`root`、`title`、`plot_format`（png|pdf，默认 png）、`dpi`、`output_name`、`execution_mode`
- **输出**：`plot_artifact`、`plot_format`、`source`（`presto_ps` | `bestprof_matplotlib`）、`best_profile`、`ps_artifact`、`pfd_artifact`、`bestprof_artifact`、`warnings`
- **错误码**：`E_INVALID_INPUT`、`E_FORMAT_UNSUPPORTED`、`E_ENV_MISSING`、`E_NOT_FOUND`

### 5.51 `search_mode_process`

- **用途**：一键 PRESTO 搜索模式流程。给出 `dm` 时为单 DM 定向搜索（`rfifind` -> `prepdata` -> `accelsearch` -> `single_pulse_search` -> `prepfold`）；不给出 `dm` 时为 DM 盲搜（`rfifind` -> `prepsubband` 在 `dm_min`..`dm_max` 上按 `dm_step` 生成 DM trial，`dm_step` 省略时按数据头自动 DDplan 式估算 -> 多 worker 并行运行每个 DM trial 的 accelsearch + single_pulse_search（`workers`，默认 limits.max_threads）-> 按 sigma 汇总去重候选 -> 在最优候选的 DM 上 prepfold 并生成候选图）。返回每步状态；后续步骤失败时已完成步骤的产物仍保留。输入为 `.fil/.fits`。
- **输入**：`input`、`root`、`dm`（盲搜时省略）、`dm_min`、`dm_max`、`dm_step`、`nsub`、`downsamp`、`max_dm_trials`、`workers`、`use_rfifind`、`time_s`、`numharm`、`zmax`、`wmax`、`sigma`、`search_single_pulse`、`singlepulse_threshold`、`fold_best`、`top_candidate`、`nbin`、`nsub`、`npart`、`topocentric`、`fold_search`、`threads`、`output_name`、`execution_mode`
- **输出**：`succeeded`、`input`、`dm`（盲搜时为最优候选 DM）、`blind_search`、`dm_min`、`dm_max`、`dm_step`、`n_dm_trials`、`steps`（`PipelineStepReport`）、`rfi_mask_artifact`、`mask`、`dat_artifact`、`inf_artifact`、`candidates_artifact`、`accel_file_artifact`、`candidates`、`best_candidate`、`n_candidates`、`singlepulse_artifact`、`singlepulse_events`、`n_single_pulse_events`、`folded_artifact`、`bestprof_artifact`、`plot_artifact`、`ps_artifact`、`best_profile`、`duration_s`、`warnings`

### 5.53 `process_dir_new`

- **用途**：在当前数据集的过程目录（`processed/<数据集编码>_<数据集>/<会话>_<n>`）内为后续工具调用新建一个全新的会话子层，原子层保持不动。数据集切换是自动的（响应标记 `W_PROCESS_DATA_CHANGE`）；仅在用户明确要求为重跑分开记录时调用。
- **输入**：`reason`（可选，记录到过程日志）
- **输出**：`previous_dir`、`process_dir`、`reason`、`note`、`duration_s`、`warnings`
- **说明**：过程日志关闭（`process_dir = ""`）或 `process_dir_unique=false` 保持固定目录时为空操作；`reason` 会作为上下文写入原目录的日志。

---

## 6. 未来工具

以下工具不进入 MVP，但预留接口方向。

### 6.1 `search_mode_process`（已实现为 5.51）

- **用途**：搜索模式数据处理（PRESTO / SIGPROC / heimdall）
- **输入**：`filterbank`、`dm_range`、`algorithm`
- **输出**：候选列表、折叠 archive
- **注意**：与现有 dspsr/psrchive 流程差异较大，建议独立模块

---

## 7. 版本与兼容性

- 服务器版本遵循 SemVer
- 工具名、参数名变更属于破坏性变更，需要 major 版本
- 新增可选参数和输出字段属于 minor 版本
- 输出 schema 使用 `result_type` 区分同步完成和异步接受；新增 `result_type` 值需要 minor 版本
- 所有 artifact 的 `provenance.tool_version` 记录生成时的服务器版本
- 后端版本变化不影响工具契约，但会影响科学结果；必须记录在 `provenance.backend_version`
- 工具 schema 的 `$id` 可用于客户端缓存和兼容性检查

---

## 8. 实现检查清单

- [ ] 所有输入 schema 设置 `additionalProperties: false`
- [ ] 所有路径参数经过白名单和 `..` 校验
- [ ] 所有命令使用 argv 数组，不使用 shell
- [ ] 所有长任务支持取消和进度上报
- [ ] 所有输出带 `provenance`
- [ ] 所有错误使用统一 `ErrorBody`
- [ ] 所有工具标注正确的 annotations
- [ ] 图像结果同时提供 image content 和 artifact ID
- [ ] 大文件不进入 MCP resource 的 base64 返回路径
- [ ] 集成测试覆盖 inspect → dedisperse → RFI → profile → TOA → fit
