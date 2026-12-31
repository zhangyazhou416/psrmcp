# Pulsar Data Processing MCP Server Tool Contracts

English | [简体中文](TOOLS-zh.md)

- Document version: v0.1
- Date: 2026-10-17
- Companion document: [DESIGN.md](./DESIGN.md)
- MCP protocol: 2026-07-28
- Schema dialect: JSON Schema Draft 2020-12
- Status: design draft, not yet implemented

---

## 1. General Conventions

### 1.1 Naming and Units

- Tool names and parameter names uniformly use `snake_case`
- All input objects set `additionalProperties: false`
- Numeric fields carry their unit in the name:
  - Time: `_s`, `_ms`, `_us`
  - Frequency: `_mhz`
  - Angle: `_deg`
  - Time coordinate: `_mjd`
  - Size: `_bytes`
- MJD values default to UTC unless the time system is stated otherwise
- Time strings use RFC 3339 / ISO 8601
- Text fields set sensible `minLength` / `maxLength` and reject control characters

### 1.2 Paths and IDs

- `artifact_id`: `art_` prefix; an immutable artifact inside the workspace
- `job_id`: `job_` prefix; an asynchronous job
- Parameters such as `archive`, `par`, `tim` accept:
  - an artifact ID
  - a relative path under the configured `read_roots`
- When a relative path could match multiple roots, use the optional `root` parameter to disambiguate
- Absolute paths are accepted only when `allow_absolute_paths = true`, and must still be inside the allowlist
- `output_name` is only a human-readable label; the server generates a unique path and never overwrites an existing artifact
- Path parameters must not contain `..`, control characters, or NUL

### 1.3 Tool Result Envelope

An MCP `tools/call` returns:

```json
{
  "content": [
    {"type": "text", "text": "Brief human-readable summary"}
  ],
  "structuredContent": {
    "result_type": "completed"
  },
  "isError": false
}
```

Conventions:

- `content`: a Markdown summary, suitable for direct display
- **Call flow and reproduction**: every response (success or error) appends a terminal-friendly plain-text `**调用流程**` arrow chain — 📥 input → ⚙️ tool · backend → 📤 output / 📊 result / ❌ error — **and** a `**复现命令**` section listing the exact shell command lines — absolute argv, working directory, env overrides, exit code and duration — so any step can be reproduced by hand; when no external command ran (or an async job is still pending) the section states that explicitly instead of being omitted. Paths under the workspace tmp dir are staged input copies and are flagged with a substitution note. Async jobs report their commands through `job_get` once finished. A `**处理流程**` section follows with a step-by-step plain-text chain — ①, ②, ③ … — where each step names the tool that ran, what it did (the outcome summary, e.g. "Suggested mask: 11 bad channels"), and its key parameters; failed steps are marked ❌, so the chart shows exactly what each processing step did and where it stopped. Flow headings and labels are localized: `server.language` (`auto` = `PSRMCP_LANG` env, else the process locale; `zh`/`en` available) selects Chinese or English; the client is instructed to translate the labels into the user's question language when they differ, keeping commands/paths/IDs intact. The accumulated session view (calls in chronological order with compact inputs/outputs, plus the step chart) is readable from the `pulsar://calls` resource
- `structuredContent`: strictly conforms to the `outputSchema` in this document
- Images are returned via an `image` block or `resource_link` in `content`
- On error, `isError: true` and `structuredContent.error` is an `ErrorBody`
- Full stderr is never returned in the error message; the complete log goes into `log_artifact_id`

### 1.4 Long-Running Tasks

Tools that may take a long time support `execution_mode`:

- `auto` (default): submits the work as a background job and waits up to `long_job_threshold_s` (30 s by default); if the job finishes within that window the completed result is returned directly, otherwise an `accepted` JobRef is returned while the job keeps running
- `sync`: waits synchronously; returns `E_TIMEOUT` once `job_timeout_s` is exceeded
- `async`: returns `result_type: "accepted"` and a `JobRef` immediately

Async results are carried in one of two ways:

1. **MCP Tasks extension available**: the protocol layer returns a `CreateTaskResult`; the client operates via `tasks/get` and `tasks/cancel`; the final `result` uses the completed schema in this document
2. **Tasks extension unavailable**: the tool returns `accepted` + `JobRef`; the client polls and cancels with `job_get` / `job_cancel`

`JobRef.status`:

- `queued`
- `working`
- `input_required`
- `completed`
- `failed`
- `cancelled`
- `interrupted` (local process lost after a server restart)

### 1.5 Error Handling

An error result:

```json
{
  "isError": true,
  "structuredContent": {
    "result_type": "failed",
    "error": {
      "code": "E_EPHEMERIS_MISMATCH",
      "message": "Ephemeris source J0437-4715 does not match archive source J1744-1134",
      "hint": "Provide a .par file that matches the observation, or set dm_override explicitly",
      "retryable": false,
      "details": {},
      "log_artifact_id": "art_..."
    }
  }
}
```

Principles:

- Error codes are stable and do not change with implementation details
- `retryable` tells the client explicitly whether a retry is worthwhile
- Problems the user can fix must include a `hint`
- Scientific data mismatches are errors; never continue silently

---

## 2. Common Types

The following `$defs` are referenced by all tool schemas. Implementations may generate and expand them from Pydantic models; this document expresses them with `$ref`.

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
          "description": "Workspace-relative path; clients must not assume the path is directly accessible"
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
          "description": "Reason when unavailable"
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
          "description": "Additional psrcat columns requested via catalog_search.fields / catalog_query.columns, keyed by psrcat column name (age, bsurf, pb, s1400, gb, ...)"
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

## 3. Error Codes

| Error code | Meaning | Retryable | Typical handling |
|---|---|---|---|
| `E_CONFIG` | Invalid or missing configuration | No | Fix the configuration file and restart |
| `E_ENV_MISSING` | Backend binary / Python package unavailable | No | Install or enable the corresponding backend |
| `E_INVALID_INPUT` | Schema or semantic validation failed | No | Correct the parameters |
| `E_NOT_FOUND` | Artifact, file, or pulsar does not exist | No | Check the ID, path, or name |
| `E_PATH_DENIED` | Path is not inside the allowlist | No | Use an allowed data root |
| `E_FORMAT_UNSUPPORTED` | Data format or version unsupported | No | Convert the format or enable the corresponding backend |
| `E_SOURCE_MISMATCH` | Input data source names disagree | No | Confirm the inputs belong to the same pulsar |
| `E_EPHEMERIS_MISMATCH` | Ephemeris does not match the observation | No | Provide the correct `.par` |
| `E_OUTPUT_CONFLICT` | Output name conflicts and overwriting is not allowed | Depends | Use a different `output_name` |
| `E_PROCESS_FAILED` | Backend command execution failed | Depends | Inspect `log_artifact_id` |
| `E_TIMEOUT` | Job exceeded its timeout | Yes | Switch to async or reduce the data volume |
| `E_CANCELLED` | Job was cancelled | Yes | Confirm and rerun |
| `E_QUOTA_EXCEEDED` | Disk / memory / file-size quota exceeded | No | Clean up the workspace or adjust the limits |
| `E_TASK_NOT_FOUND` | job/task ID does not exist or has expired | No | Resubmit the job |
| `E_JOB_NOT_RUNNING` | Cancel requested on a job that already finished | No | Just query its status |
| `E_VERSION_INCOMPATIBLE` | Tool/data version incompatible | No | Align toolchain versions |
| `E_INTERNAL` | Unexpected server error | Depends | Report the issue with the logs attached |

---

## 4. Tool Index and Annotations

| Tool | `readOnlyHint` | `destructiveHint` | `idempotentHint` | `openWorldHint` | Long-running |
|---|---|---|---|---|---|
| `pulsar_environment` | true | false | true | false | no |
| `process_dir_new` | false | false | false | false | no |
| `data_find` | true | false | true | false | no |
| `catalog_search` | true | false | true | true | no |
| `catalog_query` | true | false | true | false | no |
| `catalog_get` | true | false | true | true | no |
| `ephemeris_export` | false | false | true | true | no |
| `archive_inspect` | true | false | true | false | no |
| `archive_convert` | false | false | true | false | no |
| `archive_merge` | false | false | true | false | yes |
| `archive_transform` | false | false | true | false | yes |
| `archive_edit` | false | false | true | false | no |
| `archive_split` | false | false | true | false | yes |
| `archive_compare` | true | false | true | false | no |
| `dedisperse` | false | false | true | false | yes |
| `rfi_scan` | true | false | true | false | no |
| `rfi_zap` | false | false | true | false | no |
| `rfi_clean` | false | false | true | false | yes |
| `profile_standardize` | false | false | true | false | no |
| `profile_measure` | true | false | true | false | no |
| `profile_optimize` | true | false | true | false | yes |
| `profile_smooth` | false | false | true | false | yes |
| `profile_stability` | false | false | true | false | yes |
| `profile_pca` | false | false | true | false | yes |
| `single_pulse_analyze` | true | false | true | false | yes |
| `dynamic_spectra` | false | false | true | false | yes |
| `rotation_measure_fit` | true | false | true | false | yes |
| `rvm_fit` | true | false | true | false | no |
| `polarization_calibrate` | false | false | true | false | yes |
| `calibrator_database` | false | false | true | false | yes |
| `toa_extract` | false | false | true | false | yes |
| `toa_merge` | false | false | true | false | no |
| `timing_fit` | false | false | true | false | yes |
| `timing_diagnose` | true | false | true | false | no |
| `compare_timing_models` | false | false | true | false | yes |
| `pipeline_timing` | false | false | true | false | yes |
| `pipeline_reduce` | false | false | true | false | yes |
| `workflow_run` | false | false | true | false | yes |
| `workflow_resume` | false | false | true | false | yes |
| `plan_processing` | true | false | true | false | no |
| `quality_check` | true | false | true | false | no |
| `session_summary` | true | false | true | false | no |
| `artifact_list` | true | false | true | false | no |
| `artifact_delete` | false | true | false | false | no |
| `job_get` | true | false | true | false | no |
| `job_cancel` | false | false | false | false | no |
| `presto_rfifind` | false | false | true | false | yes |
| `presto_prepdata` | false | false | true | false | yes |
| `presto_accelsearch` | false | false | true | false | yes |
| `presto_single_pulse_search` | false | false | true | false | yes |
| `presto_prepfold` | false | false | true | false | yes |
| `presto_candidate_plot` | true | false | true | false | no |
| `search_mode_process` | false | false | true | false | yes |

Notes:

- `idempotentHint` means identical inputs and parameters yield equivalent artifacts; artifact IDs may differ, but the content is cacheable and reusable
- No tool **ever overwrites an input file**
- `catalog_search` / `catalog_get` / `ephemeris_export` access the external catalogue in online mode, hence `openWorldHint: true`; `catalog_query` runs against the local psrcat only, hence `openWorldHint: false`
- The future `artifact_delete` will be marked `destructiveHint: true`

---

## 5. Detailed Tool Contracts

### 5.1 `pulsar_environment`

**Purpose**: Returns the server version, MCP protocol version, backend availability, data roots, workspace, and resource limits. Recommended as the first call of every session.

**Backend**: environment probing  
**Long-running**: no  
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/pulsar_environment.input.json",
  "type": "object",
  "properties": {
    "refresh": {
      "type": "boolean",
      "default": false,
      "description": "Re-probe the backends, ignoring results cached at startup"
    }
  },
  "additionalProperties": false
}
```

#### Output Schema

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

#### Error Codes

`E_CONFIG`, `E_INTERNAL`

---

### 5.2 `data_find`

**Purpose**: Finds data files by glob within the configured `read_roots` and makes a first-pass format guess. Never reads or modifies file contents.

**Backend**: filesystem  
**Long-running**: no  
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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
      "description": "Glob pattern, e.g. '*.ar', 'J0437*', '**/*.fits'"
    },
    "root": {
      "type": "string",
      "description": "Subdirectory under read_roots; omit to search all roots"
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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_PATH_DENIED`, `E_NOT_FOUND`

---

### 5.3 `catalog_search`

**Purpose**: Queries the ATNF/psrcat catalogue. Supports filtering by name, positional cone, period, DM, orbital period, flux density, galactic latitude, and binarity. At least one filter must be given.

**Backend**: psrcat / psrqpy / local cache  
**Long-running**: no  
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=true`

#### Input Schema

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
      "description": "Extra psrcat columns to return in each record's extra_fields: age bsurf edot dist s400 s1400 w50 w10 pb a1 ecc om gl gb"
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

Semantic validation (beyond JSON Schema):

- `radius_deg` must appear together with `ra_deg` and `dec_deg`
- `p0_min_s <= p0_max_s`, `dm_min <= dm_max`, `pb_min_s <= pb_max_s`, `gb_min <= gb_max`
- `fields` accepts the default columns plus the whitelist above; unknown columns are rejected with `E_INVALID_INPUT`
- At least one of `name`, a position constraint, a period/DM/orbital-period/flux/galactic-latitude constraint, or `binary_only=true` must be provided

Notes:

- flux filtering uses the `s1400` column (flux density at 1400 MHz, mJy); records lacking that column are excluded by flux/`pb` filters
- `type` / binary-model string filters are intentionally not offered: catalogue values carry citation suffixes (e.g. `HE[bt93],HE[aaa+09f]`), so string equality does not match (verified empirically)

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_ENV_MISSING`, `E_NOT_FOUND`

---

### 5.4 `catalog_query`

**Purpose**: Power-user escape hatch: runs a raw psrcat `-l` boolean expression against the local catalogue — numeric conditions on any whitelisted psrcat column, combinable with `&&` / `||`, e.g. `p0 < 0.005 && s1400 > 5`. Use it when the structured filters of `catalog_search` do not cover a parameter (e.g. `edot`, `w50`, `ecc`).

**Backend**: local psrcat only (`E_ENV_MISSING` when psrcat is absent or `catalog.mode = "online"`)  
**Long-running**: no  
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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
      "description": "Raw psrcat -l condition, e.g. 'p0 < 0.005 && s1400 > 5'. Numeric conditions on known psrcat columns only; unknown columns are rejected up front (psrcat exits silently on them)."
    },
    "columns": {
      "type": "array",
      "items": {"type": "string"},
      "maxItems": 10,
      "description": "psrcat columns to return (default: name raj decj p0 f0 p1 dm binary assoc)."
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

Semantic validation (beyond JSON Schema):

- `expression` must contain printable ASCII only (no control characters)
- Every bare identifier in `expression` must be a known psrcat column (`name p0 f0 p1 dm binary assoc age bsurf edot dist s400 s1400 w50 w10 pb a1 ecc om gl gb`); unknown identifiers are rejected with `E_INVALID_INPUT` **before** execution, because psrcat exits 0 with no output for unknown `-l` parameters and a typo would otherwise silently look like an empty result (verified against psrcat 2.6.1)
- String comparisons do not match in `-l`: catalogue values carry citation suffixes (e.g. `type` = `HE[bt93],HE[aaa+09f]`) and `name` equality is unsupported — use `catalog_search` for name/position lookups

#### Output Schema

Identical envelope to `catalog_search` (§5.3): `CatalogSearchResult` with `records` (each a `CatalogRecord`), `count`, `next_cursor`, `catalog`, `warnings`. Columns requested via `columns` beyond the defaults are returned under each record's `extra_fields`, keyed by psrcat column name.

#### Error Codes

`E_INVALID_INPUT`, `E_ENV_MISSING`

---

### 5.5 `catalog_get`

**Purpose**: Fetches a single pulsar record by exact name and determines whether an ephemeris can be produced.

**Backend**: psrcat / psrqpy / local cache  
**Long-running**: no  
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=true`

#### Input Schema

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
      "description": "For example 'J0437-4715' or 'B1937+21'"
    }
  },
  "additionalProperties": false
}
```

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`

---

### 5.6 `ephemeris_export`

**Purpose**: Produces a TEMPO/TEMPO2-format ephemeris from a catalogue record or an existing `.par` artifact. The conversion may lose information and must return warnings.

**Backend**: psrcat / PINT  
**Long-running**: no  
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=true`

#### Input Schema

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
      "description": "Artifact ID of an existing .par"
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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_VERSION_INCOMPATIBLE`

---

### 5.7 `archive_inspect`

**Purpose**: Reads PSRFITS/PSRARCHIVE metadata, dimensions, and basic statistics without modifying the file. Should be called before processing any data. `include_integrations` returns per-sub-integration rows (S/N, nbin, nchan, centre frequency) via psrstat's subint loop; per-sub-int mjd/duration are not exposed by the installed psrstat and stay null, and rows are capped by `max_integrations` (with a truncation warning).

**Backend**: psrchive  
**Long-running**: no  
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_inspect.input.json",
  "type": "object",
  "required": ["archive"],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Artifact ID or relative path under a read root"
    },
    "root": {
      "type": "string",
      "description": "Specifies the data root when archive is a relative path"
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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_PATH_DENIED`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`

---

### 5.8 `archive_convert`

**Purpose**: Converts between archive formats via psrconv: writable targets are `psrfits` (PSRFITS), `psrarchive` (the native Timer format), and `ascii` (single-profile text). EPN files can be read by PSRCHIVE but not written (no EPN unload is implemented); `sigproc` is not a PSRCHIVE format and is rejected up front. The input is left untouched; the output is a new artifact.

**Backend**: psrconv  
**Long-running**: no (very large files may be switched to async)  
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/archive_convert.input.json",
  "type": "object",
  "required": ["archive", "output_format"],
  "properties": {
    "archive": {
      "type": "string",
      "description": "Artifact ID or relative path under a read root"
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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`, `E_QUOTA_EXCEEDED`

---

### 5.9 `archive_merge`

**Purpose**: Merges multiple archives via psradd. Source names must agree by default; on mismatch returns `E_SOURCE_MISMATCH` unless the check is explicitly disabled. `archives` accepts artifact IDs, relative paths, or glob patterns under the read roots (e.g. `"4532/*.ar"`, expanded to sorted files, up to 10000 inputs; one entry may match many files). By default archives are combined in time; `append_frequency=true` emits `psradd -R` and `const_phase=true` adds `-const_phase` for phase-preserving cross-subband merging. Source checks batch `vap` calls instead of one subprocess per archive.

**Backend**: psradd  
**Long-running**: yes  
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_SOURCE_MISMATCH`, `E_PROCESS_FAILED`, `E_TIMEOUT`, `E_CANCELLED`, `E_QUOTA_EXCEEDED`

---

### 5.10 `archive_transform`

**Purpose**: Scrunch or clean a folded archive — reduce frequency channels / sub-integrations / phase bins, sum polarisations, remove the off-pulse baseline, or centre the profile. Targets are given as final counts; an integral scrunch factor is derived from the original dimensions (infeasible targets are skipped with a warning). The input file is never modified; the result is a new artifact.

**Backend**: pam  
**Long-running**: yes  
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`, `E_QUOTA_EXCEEDED`

---

### 5.11 `archive_edit`

**Purpose**: Query and/or set archive metadata through psredit (e.g. `name`, `dm`, `freq`, `bw`, `int:mjd`, `int[0]:wt`). Query values are read from the input archive (pre-edit); `set` assignments are written to a new artifact — the input stays untouched.

**Backend**: psredit  
**Long-running**: no  
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.12 `archive_split`

**Purpose**: Split an archive into multiple archive artifacts with psrsplit: `per_subint` (-n) groups sub-integrations per output file and `per_channel` (-c) groups frequency channels (at least one must be given; both may be combined, and tail remainders land in a smaller final file). `strip_extensions` (-e) drops calibrator extensions from the outputs to save disk space. psrsplit catches per-file errors internally and still exits 0, so success is verified by the produced chunk files; asking for more sub-integrations/channels per file than the archive holds surfaces as `E_INVALID_INPUT`. Output file order follows psrsplit's naming (sub-int block index, then channel index within the block when `per_channel` is used); every chunk is committed with the input archive as its provenance parent.

**Backend**: psrsplit
**Long-running**: yes
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.13 `archive_compare`

**Purpose**: Measure the difference between two archives with psrdiff: the reduced chi^2 of `archive` measured bin-by-bin against `reference` (psrdiff's file A is the fixed reference, file B the data). `weighted` uses psrdiff's variance-weighted chi^2 (`-W`, default), `weighted=false` the unweighted one (`-X`), and `per_polarization` reports one value per polarization (`-w pol`; `weighted` is implied). Optional pre-scrunching reconciles mismatched dimensions before comparing (`pscrunch` -p, `fscrunch` -f, `tscrunch` -t). When the archives are not mixable, psrdiff prints "files differ as follows:" with the reasons and still exits 0; psrmcp surfaces the reasons as `E_INVALID_INPUT` (hint: apply the pre-scrunching flags).

**Backend**: psrdiff
**Long-running**: no
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.14 `dedisperse`

**Purpose**: Applies coherent or incoherent dedispersion and folds the data with dspsr. Coherent dedispersion requires a matching ephemeris. `nchan=N` emits `-F N:D` (coherent dedispersion during the output filterbank; `filterbank_when` selects after/during/before); `cuda` passes `-cuda <devices>` (e.g. `"0"`) for GPU folding — when omitted, a CUDA-capable dspsr build with an NVIDIA driver is used automatically (first device; disable with `backends.dspsr_cuda=false`, force with `true`, reported via `W_CUDA_AUTO`); `threads` maps to `-t`; `nsubint` maps to `-nsub` (integrations per output archive). A plain fold request needs only one call: input, ephemeris (or dm_override), nchan, and cuda when GPU is desired. Beyond the core fields, the full dspsr option set is exposed by group: input handling (verbosity, fits_scale_offset, twobit_code, input_buffering, force_contiguity, repeat, seek_mjd, seek_seconds, total_seconds, set_attributes, disable_weights); memory/processing (minram_mb, ram_limit, cpu_cores, fft_library, report_time, dump_before, mask_before); dispersion removal (filterbank_when, filterbank_freq_res, inverse_filterbank, deripple, temporal_taper, spectral_taper, interchan_dedispersion, fft_length, dynamic_response, zap_rfi, calibrator_database, coherent_derotation, rotation_measure, fft_bench); source/clock overrides (bandwidth_mhz, frequency_mhz, telescope, source_name, clock_offset_s, start_mjd); spectral-kurtosis RFI (sk_zap, sk_omit_outliers, nosk_too, sk_m, sk_noverlap, sk_std_devs, sk_chan_start, sk_chan_end, sk_no_fscr, sk_no_tscr, sk_no_ft, sk_nthreads, sk_fold); cyclic spectroscopy (plfb_nbin, cyclic_nchan, cyclic_oversample); detection (npol, ndim, fourth_moment); folding (folding_period_s, reference_epoch, reference_phase, predictor, predictors_file, additional_pulsars, asynchronous_fold); time division (single_archive, single_pulse, integration_turns, integration_length_s, integration_reference_epoch, minimum_integration_length_s, fractional_pulses); output archive (archive_class, filename_convention, pdmp_output, dynamic_extensions, psrsh_jobs, psrsh_script). Time-division options may produce several archives: `artifacts` lists all of them, `artifact` is the primary one.

**Option surface**: the tool advertises the common options (`input`, `ephemeris`/`dm_override`, `nchan`, `nbin`, `cuda`, `threads`, `output_format`) plus `advanced`, a map of any other dspsr option by its parameter name (e.g. `{"single_pulse": true, "nsubint": 4}`). Options given in `advanced` are validated exactly like top-level ones (types, did-you-mean on a misspelled name). The full option list with types and defaults (the 90 fields of previous versions) is published as `pulsar://docs/dspsr_options`; passing those fields at the top level is still accepted.

**Backend**: dspsr  
**Long-running**: yes  
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_ENV_MISSING`, `E_INVALID_INPUT`, `E_NOT_FOUND`, `E_EPHEMERIS_MISMATCH`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`, `E_TIMEOUT`, `E_CANCELLED`, `E_QUOTA_EXCEEDED`

---

### 5.15 `rfi_scan`

**Purpose**: Analyses per-channel RFI statistics of an archive and produces a suggested bad-channel mask. Read-only; does not modify data. `psrchive_median` (default) runs ONE psrstat chan-loop call (`-Q -l 'chan=0-<n-1>' -c snr,off:rms,off:rsd`; verified on the installed stack: snr, off:rms and off:rsd resolve in the chan context, while `wt` prints '-') and flags: (1) missing/`<=0` S/N channels (dead/unresolvable), and (2) high-side robust MAD outliers of `off:rms`: (off_rms - median) > `threshold_sigma` * 1.4826*MAD. Off-pulse RMS spikes reveal bandpass/RFI channels that S/N alone misses; if off:rms is unavailable (legacy/short output) it falls back to the original two-sided S/N MAD rule. With `scan_subints=true` (default) and nsubint>1, it also runs psrstat's subint loop (`snr,off:rms`) and reports `statistics.subint_scan.bad_subints` (same dead/off_rms-high criteria) for time-domain RFI; zero-weight them with `rfi_zap.subints`. `statistics` returns method, metrics, flagged_criteria, medians/sigmas for snr/off:rms/off:rsd and criterion counts. `spectral_kurtosis` requires clfd (not installed: `E_ENV_MISSING`); `bandpass` has no psrstat expression in this build (`E_PROCESS_FAILED` with a hint).

**Backend**: psrchive / clfd  
**Long-running**: no  
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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
      "description": "Method-dependent: method, metrics, flagged_criteria, medians/sigmas (snr/off:rms/off:rsd), criterion counts; multi-subint archives also include subint_scan with bad_subints"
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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`

---


### 5.16 `rfi_zap`

**Purpose**: Applies RFI cleaning to an archive and produces a new archive (the input is never modified). Manual masks: explicit `channels` (paz -z) or `mask.auto.method=psrchive_median` (robust channel scan from rfi_scan), plus `frequency_ranges_mhz` (`paz -F`, repeated), `subints` (`paz -w`), `edge_percent` (`paz -E`), `variable_baseline` (`paz -b`) and `negative_dropouts` (`paz -o`). Automatic `mask.auto.method` choices: `psrchive_median` (robust snr/off:rms scan), `channel_median` (PSRCHIVE median-smoothed bandpass `paz -r`; optional `window` maps to `-R`), `tfzap` (PSRCHIVE time-frequency outlier zapper via psrsh `zap tfzap`; zeros outlier subint/channel weights), `lawn_mow` (phase-bin spike replacement `paz -L`), `snr_cutoff` (`paz -C`, threshold_sigma is the S/N cutoff), `mean_offset` (`paz -d`). `spectral_kurtosis` requires clfd; `bandpass` is unsupported in this build. The exact paz argv is recorded in provenance; `n_profiles_zapped`/`algorithm` report non-channel-weight algorithms (weight-based channel count comes from psrstat's nzap attribute).

**Backend**: psrchive / clfd  
**Long-running**: no  
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`, `E_QUOTA_EXCEEDED`

---


### 5.17 `profile_standardize`

**Purpose**: Produces a standard profile from an archive for use in TOA extraction.

**Backend**: pas  
**Long-running**: no  
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`, `E_QUOTA_EXCEEDED`

---

### 5.18 `profile_measure`

**Purpose**: Measures profile metrics of an archive. Read-only. S/N, width and the psrplot `profile` plot operate on the TOTAL profile: archives with nchan>1 or nsubint>1 are frequency+time-scrunched first (pam -F -T, `W_PROFILE_SCRUNCHED` info; verified: a 1024-channel fold reports snr=4.8/width=0, the scrunched copy snr=276/width=0.53); `phase_frequency` and `subbands` plots keep the channels. `snr` comes from psrstat `snr`; `width` queries psrstat `width` (pulse width in turns, FWHM at 50% of the peak) and converts to `fwhm_bins`/`fwhm_deg`/`fwhm_ms` using the archive nbin and period (`W_WIDTH_UNAVAILABLE` when psrstat returns no valid width — there is no `w50` attribute in this PSRCHIVE build); `dm` reads the archive header DM; `polarization` needs 4 Stokes parameters (npol=4) and reports the raw on-pulse Stokes sums from psrstat `sumI/sumP/sumL/sumV` plus `degree_of_polarization`/`linear_fraction`/`circular_fraction` (fractions are instrumental unless the archive is polarization-calibrated; npol<4 gives `W_POLARIZATION_UNAVAILABLE`); `flux` returns `flux_mjy=null` with `W_FLUX_UNCALIBRATED` because flux density requires a flux-calibrated archive (system scale/SEFD from pac) — use `polarization_calibrate` with calibrators, or `dynamic_spectra` for relative flux. With `generate_plot=true` the archive is rendered via psrplot's headless PNG device (`profile` -> flux-vs-phase, `phase_frequency` -> frequency-phase map); rendering failures degrade to a `W_PLOT_UNAVAILABLE` warning. With `plot_type="subbands"` the plot is built in matplotlib instead: each subband panel shows the channel-summed profile above an afmhot phase-frequency image (pf3 plotting style). `plot_archives` (artifact IDs, relative paths, glob patterns under the read roots, or a directory under a read root; defaults to `[archive]`), `plot_n_subbands` (split each archive's channels into equal subband panels), `plot_layout` (`combined` = all panels in one figure grid, `separate` = one figure per subband), `plot_format` (`png` or `pdf`) and `plot_norm` (`raw`, `percentile`, `robust-z`, `freq-z`) control the output. `plot_artifacts` lists all generated plot artifacts (`plot_artifact` is the first).

**Backend**: psrstat / vap / psrchive Python bindings  
**Long-running**: no  
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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
      "description": "Optional; artifact ID of a standard profile"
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
      "description": "Archives for multi-subband plots: artifact IDs, relative paths, glob patterns under the read roots, or a directory under a read root; defaults to [archive]"
    },
    "plot_layout": {
      "enum": [
        "combined",
        "separate"
      ],
      "default": "combined",
      "description": "combined = one figure grid; separate = one figure file per subband"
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
      "description": "phase-frequency image scaling"
    },
    "plot_n_subbands": {
      "type": [
        "integer",
        "null"
      ],
      "minimum": 1,
      "maximum": 64,
      "description": "split each archive's channels into this many equal subband panels"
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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`

---

### 5.19 `profile_optimize`

**Purpose**: Search period and DM for the maximum profile S/N (pdmp). Reports the best period (ms) and DM with uncertainties as corrections to apply; the input archive is never modified.

**Backend**: pdmp  
**Long-running**: yes  
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.20 `profile_smooth`

**Purpose**: Denoise a profile archive with psrsmooth's adaptive filters: `sinc` (default; Fourier-domain, keeps the strongest harmonics, the same filter is applied to all polarizations) or `wavelet` (`-W`; `wavelet_type` selects family+order, e.g. UD8/D4/B103, `wavelet_cutoff` keeps components above cutoff*sqrt(2*ln(nbin)) sigma). `normalize` scales pol 0 to unit sum-of-squares (other polarizations get the same factor). The denoised archive is committed as a new artifact with the input as provenance parent — a natural step before `toa_extract`/`timing_fit`. psrsmooth is completely silent on success (no stdout/stderr at all), so success is verified by the `.sm` output file.

**Backend**: psrsmooth
**Long-running**: yes
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.21 `profile_stability`

**Purpose**: Profile stability study with psrstability: `archives` are per-sub-integration chunk archives (chain archive_split with `per_subint=1` first). psrstability aggregates the first `turns` chunks into a running mean; every chunk beyond that emits one averaged-profile artifact, so `n_profiles = n_archives - turns` (chunks are staged and fed as separate files because psrstability counts inputs, not sub-integrations — verified on the installed build, where the default turns of 52106 produces nothing). `form_invariant` (-i) builds the Stokes-invariant profile; `preserve_time_resolution` (-F) skips the final tscrunch. Every output carries all input chunks as provenance parents.

**Backend**: psrstability
**Long-running**: yes
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---


### 5.22 `profile_pca`

**Purpose**: Principal-component analysis of sub-integration profile differences with psrpca: the archive (needs multiple sub-integrations) is fit against `standard_profile`, the difference profiles are decomposed, and every product psrpca writes is committed as an artifact — difference-profile archive, eigenvector archive, rotated/scaled archive, and the eigenvalues / decomposition / covariance / profiles text tables (eigenvalues carry one value per phase bin). `diffs_archive` is null with a `W_PCA_NO_DIFFS` warning when the run produced no difference archive.

**Backend**: psrpca
**Long-running**: yes
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.23 `single_pulse_analyze`

**Purpose**: Single-pulse analysis (psrspa). At least one analysis mode is required, and the modes split into two exclusive groups: (a) phase-resolved histograms (flux / polarisation degree / PA / linear / circular), maximum amplitude inside phase ranges, and linear-vs-PA scatter data; (b) per-pulse detection (`find_pulses`, giant-pulse search with an allowlisted finder algorithm) — psrspa's `-a` returns early and silently skips group (a), so the tool rejects the combination up front. Phase-resolved histograms are written one file per phase bin in the requested range (e.g. 411 files for range 0.3-0.7 on nbin=1024); they are bundled into a single text artifact with `# >>> <filename>` section headers. Max-amplitude entries carry phase bin indices (not turns), verified against the installed build. Histogram modes require a psrspa build with GSL support.

**Backend**: psrspa  
**Long-running**: yes  
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.24 `dynamic_spectra`

**Purpose**: Per-pulse flux dynamic spectrum with psrflux: each sub-integration is matched against `standard_profile` and its per-channel flux density is written as an ASCII table (columns `isub ichan time(min) freq(MHz) flux flux_err` after a #-comment header; the table is committed as a text artifact with the archive and standard as provenance parents). `align=per_profile` aligns the standard to each profile separately (-a); `align=none` disables alignment fitting (-A). The parsed summary (rows, distinct sub-ints/channels, MJD0, flux method) rides along in the result — the base data for modulation-index and pulse-energy studies (pairs with `single_pulse_analyze` and `profile_stability`).

**Backend**: psrflux
**Long-running**: yes
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.25 `rotation_measure_fit`

**Purpose**: Fit the rotation measure (rmfit) of a calibrated, tscrunched, dedispersed archive. Methods (at least one): brute-force search over trial RMs (`brute_force` for auto bounds or `rm_range` for explicit `min,max,steps` bounds — mutually exclusive), iterative two-halves-of-band refinement (`refine`), or the quadratic method by Noutsos et al. 2008 (`quadratic_window` / `quadratic_per_bin`, phase windows in turns). `save_rm_archive=true` additionally writes a new archive artifact with the per-sub-int auxiliary RM applied. rmfit's text output is parsed defensively; RM values that cannot be parsed are reported via `W_RMFIT_UNPARSED`.

**Backend**: rmfit  
**Long-running**: yes  
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.26 `rvm_fit`

**Purpose**: Fit the rotating vector model to the position-angle swing of a polarimetric archive with psrmodel. The archive is tscrunched/fscrunched internally, converted to Stokes, and its PA curve corrected to infinite frequency using the header RM; the fit returns `alpha` (magnetic-axis colatitude), `beta` (`use_beta=true`) or `zeta` (line-of-sight colatitude), `psi0`/`phi0`, and the fit chi^2 (`chisq`, `nfree`, `reduced_chisq`), all in degrees. Phase ranges (`include`/`exclude`/`opm`, each "deg0:deg1" in pulse-longitude degrees) select the constrained bins and mark orthogonal-mode ranges; `ortho` switches to the orthometric parameterization; `mlgain` uses maximum-likelihood gains; `residuals` saves the post-fit PA (`psi`) or Q/U (`stokes`) residual table as a text artifact. Requires recoverable Stokes Q/U: archives without it (npol<4, uncalibrated) make psrmodel exit 0 with only an InvalidState note on stderr, which psrmcp maps to `E_INVALID_INPUT` ("incomplete polarization information"); success is otherwise verified by the `chisq=` line, not the exit code.

**Backend**: psrmodel
**Long-running**: no
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.27 `polarization_calibrate`

**Purpose**: Polarimetrically (and optionally flux) calibrate a pulsar archive with pac. Exactly one calibration source: `calibrators` (PolnCal / FluxCal-On / FluxCal-Off scans; the calibrator database is rebuilt in memory per call, so each call is self-contained) or `model` (a pcm/pacv solution archive applied directly). Models: `singleaxis` (default), `polar` (`-s`), `reception` (`-S`). The `*_match` flags can only RELAX pac's matching criteria (each disables one criterion); `match_sequence` restricts to calibrators observed before/after the pulsar. pac catches per-file errors internally and still exits 0, so success is verified by the presence of the calibrated output; when polarimetric calibration succeeds but flux calibration does not, pac appends `P` to the output name and `W_PAC_POLN_ONLY` / `W_PAC_FLUXCAL_FAILED` is reported (the `P` suffix is expected and silent when `flux_calibration=false`). Model solutions run without a calibrator database, so flux calibration is skipped with `W_PAC_NO_FLUXDB`.

**Backend**: pac  
**Long-running**: yes  
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.28 `calibrator_database`

**Purpose**: Build a pac calibrator database summary (`database.txt` artifact) from calibrator archive scans. Entries are indexed by header metadata (time, position, frequency, receiver) so pac can match them against pulsar observations; all entries are parsed and returned inline (`entries` with `obs_type` from the archive header, e.g. PolnCal / FluxCal-On / FluxCal-Off, plus per-type counts in `entry_types`). pac identifies calibrator files by extension, so every listed file must have one (`E_INVALID_INPUT` otherwise); the supplied extensions are added to pac's default scan set (cf/pcal/fcal/pfit) via `-u`. "No calibrators found" exits non-zero and surfaces as `E_PROCESS_FAILED`.

**Backend**: pac  
**Long-running**: yes  
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`

---

### 5.29 `toa_extract`

**Purpose**: Extracts TOAs from an archive against a standard profile and produces a TEMPO `.tim` file. With `include_snr=true` pat runs with `-C snr`, so every TOA line carries a `-snr <value>` flag; `min_snr` then filters on the measured S/N (without it, min_snr falls back to a heuristic amplitude column and the reported `snr` stats are amplitude-based).

**Backend**: pat  
**Long-running**: yes  
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

Semantic validation:

- `mjd_range[0] <= mjd_range[1]`
- `freq_range_mhz[0] <= freq_range_mhz[1]`

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`, `E_TIMEOUT`, `E_CANCELLED`, `E_QUOTA_EXCEEDED`

---

### 5.30 `timing_fit`

**Purpose**: Runs a timing fit on `.par` + `.tim` with PINT or tempo2, returning the updated `.par`, fit statistics, residuals, and residual plots.

**Backend**: PINT worker / tempo2  
**Long-running**: yes  
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://psrmcp.local/schemas/timing_fit.input.json",
  "type": "object",
  "required": ["par", "tim"],
  "properties": {
    "par": {
      "type": "string",
      "description": "Artifact ID or .par relative path under a read root"
    },
    "tim": {
      "type": "string",
      "description": "Artifact ID or .tim relative path under a read root"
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
      "description": "Defaults to the fit flags in the par file; when given explicitly, every entry must resolve in the par"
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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_VERSION_INCOMPATIBLE`, `E_PROCESS_FAILED`, `E_TIMEOUT`, `E_CANCELLED`

---

### 5.31 `timing_diagnose`

**Purpose**: Runs residual and model diagnostics on existing `.par` + `.tim` without refitting. Can check outliers, DM variations, JUMPs, and the residual distribution.

**Backend**: PINT / tempo2  
**Long-running**: no  
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_VERSION_INCOMPATIBLE`, `E_PROCESS_FAILED`

---

### 5.32 `artifact_delete`

**Purpose**: Delete a workspace artifact: the file moves to the workspace trash area (`trash/` under the workspace root, kept for 7 days and purged afterwards) and the artifact disappears from `artifact_list` and the session index. `confirm=true` is mandatory — this is the only destructive tool in the suite; without it the call is refused with `E_INVALID_INPUT`. Parent protection: an artifact that other artifacts reference as a provenance parent is refused with `E_OUTPUT_CONFLICT` until the descendants are deleted first. Deleting the same id twice returns `E_NOT_FOUND` (`idempotentHint=false`). The manifest records the deletion (append-only log).

**Backend**: psrmcp (workspace store)
**Long-running**: no
**Annotations**: `readOnlyHint=false`, `destructiveHint=true`, `idempotentHint=false`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_OUTPUT_CONFLICT`

---


### 5.33 `pipeline_reduce`

**Purpose**: One-call reduction chain composing existing tools: `inspect` (archive_inspect) -> `fold` (dedisperse/dspsr; DM from `pulsar_name` with catalogue auto-export, `ephemeris` par file/artifact, or explicit `dm`; skipped entirely when `fold=false` for already-folded input) -> RFI stage per `rfi_strategy`: default `scan` measures and reports only, NO cleaning (use when RFI removal was not requested); `clean` runs the quality-first `rfi_scan` -> `rfi_clean` pipeline (zero_channels from scan, time-aware clipping, inverse-variance weights; never tscrunch before cleaning) — pass it only when the user asked for RFI removal; `zap` uses legacy auto `rfi_zap`; `none` skips both -> `standard` (profile_standardize, when `build_standard=true`) -> `measure` (profile_measure, when `measure=true`). Composite-tool rule: every step reports its own `status` (`ok`/`skipped`/`failed`) and artifact in `steps`; a failed step stops the chain, later steps are reported as skipped, `succeeded=false` and a `W_PIPELINE_STEP_FAILED` warning carries the cause — completed artifacts remain usable and the same inputs can simply be retried. `final_archive` is the last archive artifact of the chain (folded -> cleaned/zapped); `standard_profile` and the measurement metrics/plot ride along.

**Backend**: composite (archive_inspect / dspsr / paz / pam / psrstat)
**Long-running**: yes
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`, `E_TIMEOUT`

---

### 5.34 `artifact_list`

**Purpose**: Lists artifacts in the current workspace, with paging by kind, time, and cursor.

**Backend**: ArtifactStore  
**Long-running**: no  
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_INTERNAL`

---

### 5.35 `job_get`

**Purpose**: Queries the status and result of an asynchronous job. Fallback used only when the client does not support the MCP Tasks extension. Set `wait_s` (0-600 s) to block until the job finishes or the timeout expires instead of polling rapidly.

**Backend**: JobManager  
**Long-running**: no  
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_TASK_NOT_FOUND`

---

### 5.36 `job_cancel`

**Purpose**: Requests cancellation of an asynchronous job. Cancellation is cooperative: the server sends `SIGTERM` first, and `SIGKILL`s the process group if it is still running after the grace period.

**Backend**: JobManager  
**Long-running**: no  
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=false`, `openWorldHint=false`

#### Input Schema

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
      "description": "Skip the grace period and kill the process group immediately"
    }
  },
  "additionalProperties": false
}
```

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_TASK_NOT_FOUND`, `E_JOB_NOT_RUNNING`

---

### 5.37 `workflow_run`

**Purpose**: Run an ordered workflow of several tools in one call for complex multi-step tasks. Each step is `{id?, tool, args}`; a whole-string placeholder in any argument keeps its JSON type, and embedded placeholders are interpolated as text. Later steps reference earlier structured results with `${<step-id>.<dotted.path>}` and wildcard lists `${id.path[*].field}` resolve to lists over every element. Step controls: `when` (condition; false skips), `expect` (post-step assertion; failure marks the step failed), `foreach` + `item_var` (run once per list element; `parallel=true` + `max_concurrency` runs elements concurrently preserving order; a foreach step may instead give `steps` as a per-item sub-workflow whose inner steps reference `${<item_var>}` and earlier substep ids and whose outer result is each item's final substep result), `on_error` = `stop` | `skip` | `retry` with `retries`. Long-running step tools run inline (`execution_mode=sync`). State is persisted as a JSON artifact (`run_artifact`, `run_id` `wf_...`) for `workflow_resume`. Instead of `steps`, `plan_id` accepts the handle returned by `plan_processing` and expands the stored plan on the server (mutually exclusive with `steps`). `final_result` is the last completed step's structured result when the workflow succeeds. Parallel/substep runs preserve result and `items` order; with `on_error=stop` unstarted parallel elements are reported as skipped.

**Small-model profile**: with `[server] model_profile = "small"` the tool list additionally contains `run_plan` (arguments `plan_id`, `execution_mode`; output `WorkflowRunResult`), a thin wrapper around `workflow_run(plan_id=...)`. All other tools and arguments are identical to the standard profile.

**Backend**: composite (any registered tool)
**Long-running**: yes
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`, `E_TIMEOUT`, `E_CANCELLED`

---


### 5.38 `plan_processing`

**Purpose**: Expert planner + fuzzy intent matcher for complex workflows. Given a `goal` (`auto`, `fold`, `reduce`, `timing`, `polarization`, `single_pulse`, `stability`, `rfi_scan`, `rfi_clean`), the actual input data (archive, raw data, artifact ID, or a subband directory) and optionally the user's original wording in `request`, it fuzzy-matches vague/colloquial Chinese and English phrasing (`消干扰`, `弄干净点`, `合并子带出成品`, `前后对比`, ...) against synonym keywords and workflow features (multi-subband, time accumulation, per-channel, comparison), returning `intent` (`matched_goal`, `confidence`, `ambiguous`, `matched_keywords`, `features`, `workflow`, `recommended_tools`, `sequence`, `notes`, `alternatives`). With `goal=auto` the matched goal drives the plan; ambiguous wording yields no steps and `W_PLAN_AMBIGUOUS` so the assistant asks a short clarification. It inspects folded archives (format/dimensions/source/frequency/DM), infers the pulsar name, and returns a ready-to-run `workflow_run` step list (`steps`, usable verbatim) with `rationale`, `validation` checkpoints and `suggestions`. Simple steps use `id`/`tool`/`args`; subband-directory inputs produce parallel `foreach` steps with per-item sub-workflows: per-subband `archive_merge` preserving sub-integrations -> parallel `rfi_scan -> rfi_clean` (quality-first RFI; never tscrunch before cleaning) -> cross-subband `archive_merge append_frequency=true + const_phase=true` -> uncleaned time-compressed baseline -> before/after `profile_measure` + RFI mask plot + `quality_check` -> optional `archive_split per_channel=1`. Raw single inputs get a dspsr `fold` step; RFI goals use the quality-first order (`rfi_scan -> rfi_clean`, `zero_channels` from scan, inverse-variance weights, `rfi_zap` only for bad subints/edges); `goal=rfi_scan` is a read-only diagnosis; timing/polarization/single_pulse/stability follow the handbook recipes. Warnings flag missing pulsar names/DM sources, already-folded inputs, missing calibrators, too few sub-integrations and per-channel split volume. With `goal='auto'`, RFI cleaning steps are included only when the request wording indicates RFI removal (消干扰/RFI/clean); plain merge/accumulate wording yields merge/scrunch-only plans. Read-only: it runs no processing and creates no artifacts.

**Plan hand-off**: the result carries `plan_id` (pass it to `workflow_run(plan_id=...)`; in the small-model profile use `run_plan(plan_id=...)`), `plan_text` (ready-to-present plan in the server language: numbered steps, key arguments, inputs, assumptions, checks and a confirmation prompt) and, for single archive-level requests (merge files / convert format / split), `direct_tool` + `direct_args` with the exact tool call instead of a multi-step plan (`steps` is then empty). Explicit `goal` and `features` are the primary input (most reliable); `request` keyword matching is only a fallback for `goal='auto'`, and each `features` flag overrides the wording (unset = infer).

**Backend**: psrmcp (planner; metadata inspection via psrchive/psrcat)
**Long-running**: no
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_FORMAT_UNSUPPORTED`

---

### 5.39 `quality_check`

**Purpose**: Assess the processing quality of an archive (and optionally a standard profile, par and tim) and return actionable next steps. It delegates to `archive_inspect` (dimensions/source/frequency/DM), `profile_measure` (S/N, width), `rfi_scan` (per-channel S/N outlier fraction), `archive_compare` (weighted reduced chi^2 against `standard_profile` when given), reads the `par` DM line and compares it with the archive header DM (>1% difference -> `W_QC_DM_MISMATCH`), and counts parseable TOAs in `tim` (0 -> `E_QC_NO_TOAS`). Rule-based issues with severities: `W_QC_VERY_LOW_SNR` (S/N<4, error) / `W_QC_LOW_SNR` (<8, warning), `W_QC_SINGLE_CHANNEL` (nchan<=1), `W_QC_NO_FULL_STOKES` (npol<4), `W_QC_SINGLE_SUBINT` (nsub<2), `W_QC_MANY_RFI` (>20% channels flagged) / `W_QC_MOSTLY_RFI` (>50%, error), `W_QC_STANDARD_MISMATCH` (chi^2>2). `ok=false` when any error-severity issue exists. Read-only: it dispatches only read-only checks and creates no artifacts. Call it after `workflow_run` / `pipeline_reduce` and act on `recommendations` (e.g. low S/N -> `profile_optimize` pdmp; high RFI -> `rfi_scan` -> `rfi_clean`, plus `rfi_zap` only for bad subints/edges).

**Backend**: composite (archive_inspect / profile_measure / rfi_scan / archive_compare)
**Long-running**: no
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`

---


### 5.40 `workflow_resume`

**Purpose**: Continue a persisted `workflow_run` from where it stopped. Loads the workflow state artifact (`state_artifact`: a `run_artifact` ID such as `art_...` or a path), keeps the stored reports/results of completed steps, and re-runs only the steps that did not finish: the failed step and every step skipped because the chain stopped (condition-skipped steps and tolerated failures are considered done and are not re-run). `${id.path}` placeholders in the resumed steps keep working because the stored structured results are restored. `step_args` maps a step id to arguments merged into that step's args before resuming (e.g. fix a parameter of the failed step or add a missing one). The resumed run keeps the same `run_id`, commits a new state artifact, and reports `resumed=true`; if nothing is pending it returns the stored result with a `W_WORKFLOW_NOTHING_TO_RESUME` info warning. Long task; supports async and cancellation.

**Backend**: psrmcp (workflow engine)
**Long-running**: yes
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_PROCESS_FAILED`, `E_TIMEOUT`, `E_CANCELLED`

---


### 5.41 `toa_merge`

**Purpose**: Merge TEMPO-format `.tim` files (paths under a read root, or TIM artifact IDs) into a single `.tim` artifact. TOA lines are parsed with the same tempo-format heuristic used by `toa_extract` and re-serialized verbatim under one `FORMAT 1` header, sorted by MJD by default (`sort_by_mjd=false` keeps the input order). Files with no parseable TOAs are skipped with a `W_TOA_MERGE_EMPTY` warning; if nothing is parseable the call fails with `E_INVALID_INPUT`. Input artifacts become provenance parents.

**Backend**: psrmcp (tim merge)
**Long-running**: no
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`

---

### 5.42 `pipeline_timing`

**Purpose**: Multi-archive timing pipeline in one call: ephemeris (a `.par` path/artifact is used directly; a pulsar name is exported via `ephemeris_export`) -> standard profile (given `standard_profile`, or built from the first archive with `profile_standardize`) -> `toa_extract` (pat) for every archive -> `toa_merge` -> `timing_fit` (PINT default or tempo2) -> `timing_diagnose`. Per-archive TOA failures (e.g. unreadable archive) are reported in `archives` with their error and tolerated while at least one archive yields TOAs; archives producing 0 TOAs are excluded with `W_TIMING_NO_TOAS`. When no archive yields TOAs or the fit fails, `succeeded=false` and the artifacts produced so far remain in the result. On success the result carries the standard profile, exported par, merged tim, post-fit par, fit statistics (`fit`), parameters, residuals/plots and the diagnosis summary/findings/recommendations. `output_name` prefixes the generated artifact names.

**Backend**: composite (catalog / psrchive pam+pat / psrmcp tim merge / PINT or tempo2)
**Long-running**: yes
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_EPHEMERIS_MISMATCH`, `E_PROCESS_FAILED`, `E_TIMEOUT`

---


### 5.43 `compare_timing_models`

**Purpose**: Fit the same par/tim with PINT and with tempo2 separately and compare the results. Both fits run through `timing_fit` (PINT worker; tempo2 with the verified `-outpar`/`-residuals` contract — stats from stdout and the residuals table, parameters from the stdout parameter table). The result carries per-backend summaries (`pint`, `tempo2`: n_toas, chi2, dof, reduced_chi2, rms_us, wrms_us, post-fit par artifact, residuals artifact, plots, parameters, warnings), `parameter_differences` for the parameters present in both outputs (PINT − tempo2, with relative difference and uncertainties), and the residual-statistics differences (`rms_difference_us`, `wrms_difference_us`, `reduced_chi2_difference`). `succeeded=false` when either backend fails; the other backend's result is still returned and a `W_COMPARE_BACKEND_FAILED` warning is added. Recommendations flag RMS differences above 10% or complete agreement.

**Backend**: PINT + tempo2
**Long-running**: yes
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_PROCESS_FAILED`, `E_TIMEOUT`

---

### 5.44 `session_summary`

**Purpose**: Summarize the current session in one read-only call: total artifact count and `counts_by_kind`; the most recent `limit` artifacts newest-first with filename, kind, format, size, provenance tool and parents; `reusable` — the latest artifact ID per reusable role (`latest_archive`, `latest_standard_profile`, `latest_ephemeris` covering ephemeris/par, `latest_tim`, `latest_mask`, `latest_plot`, `latest_workflow_state` for a workflow-state artifact); the last 10 calls (`recent_calls`: tool, ok, summary, output artifact ids, time) when `include_calls=true`; and rule-based `suggested_next` items (resume a stopped workflow via `workflow_resume` when the latest workflow state has `succeeded=false`; `quality_check`/`plan_processing` on the latest archive; `toa_extract` when a standard profile exists but no tim does; `timing_fit`/`compare_timing_models` when tim and ephemeris are present; or a getting-started hint for an empty session). A `W_SESSION_TRUNCATED` info warning appears when older artifacts are omitted from the listing.

**Backend**: psrmcp (workspace store + call journal)
**Long-running**: no
**Annotations**: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`

---


### 5.45 `rfi_clean`

**Purpose**: Robust RFI cleaning of a folded archive (PSRFITS or PSRARCHIVE, normalized to PSRFITS via psrconv): for every (polarization, channel, phase bin) it computes the median and MAD across sub-integrations, clips samples beyond `threshold_sigma` * 1.4826 * MAD (default 3), forms the TSUBINT-weighted mean of kept samples (existing zero-weight channels/subints are excluded), averages to ONE sub-integration, and writes per-channel weights into a new PSRFITS archive artifact. `weighting=inverse_variance` (default) weights each channel by 1 / off-pulse noise^2 of the cleaned total intensity (normalized so the median good channel weight = 1); `weighting=uniform` uses weight 1 for good channels. `zero_channels` forces channels to weight 0 (pass e.g. `rfi_scan` `suggested_mask.channels`); `off_phase_ranges` are `[start, end]` turns (0-1, e.g. `[[0.0, 0.38], [0.47, 1.0]]`); empty auto-detects the off-pulse region from the template profile. Worker internals: psrconv -> pam -T template -> isolated astropy/numpy worker (rfi_worker); output has one sub-int with per-(pol, chan) DAT_SCL, zero DAT_OFFS and DAT_WTS. The input archive is never modified. With `generate_plot=true` (default) it also renders a before/after pulse-profile comparison PNG artifact (`plot_artifact`): both profiles are channel-summed and peak-normalised, before in dashed blue and after in solid red. Long task; supports async and cancellation.

**Backend**: psrchive + astropy/numpy worker
**Long-running**: yes
**Annotations**: `readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`

#### Input Schema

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

#### Output Schema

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

#### Error Codes

`E_INVALID_INPUT`, `E_NOT_FOUND`, `E_ENV_MISSING`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`, `E_QUOTA_EXCEEDED`

---

### 5.46 `presto_rfifind`

- **Purpose**: build a time/frequency RFI mask for search-mode raw data (`.fil` filterbank or `.fits` PSRFITS) with `rfifind`. Returns the binary `.mask` artifact (pass to `presto_prepdata`/`presto_prepfold` `mask=...`), its parsed zap summary (`mask`), an optional `.inf` artifact and a PostScript mask plot. The companion `.stats` file is kept beside the mask for PRESTO padding values.
- **Input**: `input` (.fil/.fits path or artifact ID), `root`, `time_s`, `blocks`, `clip_sigma`, `zerodm`, `threads`, `execution_mode`
- **Output**: `mask_artifact`, `inf_artifact`, `plot_artifact` (PNG by default, PDF with `plot_format=pdf`), `ps_artifact` (only when `keep_ps=true` or conversion failed), `mask` (`PrestoMaskInfo`), `log_artifact`, `duration_s`, `warnings`

### 5.47 `presto_prepdata`

- **Purpose**: dedisperse search-mode raw data at a DM with `prepdata` into a floating-point time series (`.dat`, or `.sdat` with `shorts=true`) plus metadata (`.inf`), optionally applying an rfifind mask, downsampling, zero-DM removal or classic-tempo barycentering (`barycenter=false` by default -> `-nobary`).
- **Input**: `input`, `root`, `dm` (required), `mask`, `downsamp`, `numout`, `shorts`, `barycenter`, `zerodm`, `threads`, `output_name`, `execution_mode`
- **Output**: `dat_artifact`, `inf_artifact`, `dm`, `n_samples`, `n_padding_samples`, `mean`, `std`, `min_value`, `max_value`, `log_artifact`, `duration_s`, `warnings`

### 5.48 `presto_accelsearch`

- **Purpose**: Fourier-domain periodic/acceleration search with `accelsearch` on a dedispersed time series (`.dat/.sdat` + `.inf`). Returns candidates sorted by sigma, a JSON candidate artifact, the raw ACCEL text tables and the binary `.cand` artifact (`accel_file_artifact`) for folding. `zmax=0` is a fast periodic search; `zmax>0` searches acceleration (binary pulsars). Note: accelsearch derives the output prefix from the input stem (no `-o`).
- **Input**: `dat`, `inf`, `root`, `numharm`, `zmax`, `wmax`, `sigma`, `rlo`, `rhi`, `flo`, `fhi`, `threads`, `noharmpolish`, `noharmremove`, `output_name`, `execution_mode`
- **Output**: `candidate_files` (`text_artifact`, `cand_artifact`, `candidates`), `candidates_artifact`, `accel_file_artifact`, `accel_text_artifact`, `candidates`, `best_candidate`, `n_candidates`, `log_artifact`, `duration_s`, `warnings`

### 5.49 `presto_single_pulse_search`

- **Purpose**: single-pulse search with `single_pulse_search.py -p` on a dedispersed time series (`.dat/.sdat` + `.inf`). Returns events sorted by sigma (top 200 inline), the raw `.singlepulse` table artifact and a JSON events artifact.
- **Input**: `dat`, `inf`, `root`, `threshold`, `maxwidth_s`, `fast`, `nobadblocks`, `output_name`, `execution_mode`
- **Output**: `singlepulse_artifact`, `events_artifact`, `events` (`dm`, `sigma`, `time_s`, `sample`, `downfactor`), `n_events`, `max_sigma`, `log_artifact`, `duration_s`, `warnings`

### 5.50 `presto_prepfold`

- **Purpose**: fold search-mode raw data (`.fil/.fits`) or a time series (`.dat/.sdat`) with `prepfold` at a known period (`period_s`, optional `period_dot`/`period_dotdot`) or an accelsearch candidate (`accel_file` = binary `.cand` artifact + `accel_cand` = 1-based candidate number + `inf` = matching `.inf` metadata). Produces a folded `.pfd` archive artifact, parsed `.bestprof` statistics (`best_profile`), the `.bestprof` text artifact, and the PRESTO candidate diagnostic plot rendered from `.pfd.ps` to PNG (default) or PDF (`plot_format=png|pdf`) with Ghostscript + pdftoppm (`plot_artifact`; falls back to `.ps` if conversion is unavailable); the original PostScript is kept as `ps_artifact` only when `keep_ps=true` or as fallback. Topocentric folding is the default (`-topo`); `topocentric=false` uses classic tempo barycentering. `search=false` adds `-nosearch` for fast fixed-parameter folding.
- **Input**: `input`, `root`, `dm`, `period_s`, `period_dot`, `period_dotdot`, `accel_file`, `accel_cand`, `inf`, `mask`, `nbin`, `nsub`, `npart`, `topocentric`, `zerodm`, `search`, `threads`, `output_name`, `plot_format`, `keep_ps`, `execution_mode`
- **Output**: `folded_artifact`, `bestprof_artifact`, `plot_artifact` (PNG default or PDF via `plot_format`, .ps fallback), `ps_artifact` (only with `keep_ps=true` or fallback), `best_profile`, `log_artifact`, `duration_s`, `warnings`
- **Errors**: `E_INVALID_INPUT` (missing/invalid period vs accel source, missing `.inf` for accel_file, non-`.cand` file), `E_ENV_MISSING`, `E_FORMAT_UNSUPPORTED`, `E_PROCESS_FAILED`, `E_CANCELLED`

### 5.52 `presto_candidate_plot`

- **Purpose**: generate a PRESTO candidate diagnostic image from a folded candidate (`.pfd` and/or `.bestprof` artifact/path). When a PRESTO `.pfd.ps` candidate plot is available (as a child artifact of the `.pfd` or a sibling of an external file), it is converted to an upright PNG/PDF with Ghostscript + pdftoppm; otherwise the tool renders the best profile and statistics with matplotlib. Returns a plot artifact.
- **Input**: `pfd`, `bestprof` (at least one required), `root`, `title`, `plot_format` (png|pdf, default png), `dpi`, `output_name`, `execution_mode`
- **Output**: `plot_artifact`, `plot_format`, `source` (`presto_ps` | `bestprof_matplotlib`), `best_profile`, `ps_artifact`, `pfd_artifact`, `bestprof_artifact`, `warnings`
- **Errors**: `E_INVALID_INPUT`, `E_FORMAT_UNSUPPORTED`, `E_ENV_MISSING`, `E_NOT_FOUND`

### 5.51 `search_mode_process`

- **Purpose**: one-call PRESTO search-mode pipeline. With `dm`: single-DM targeted search (`rfifind` -> `prepdata` -> `accelsearch` -> `single_pulse_search` -> `prepfold`). Without `dm`: blind DM search (`rfifind` -> `prepsubband` over `dm_min`..`dm_max` with `dm_step`, auto DDplan-style from the data header when omitted -> parallel per-DM accelsearch + single_pulse_search (`workers`, default limits.max_threads) -> aggregate/dedupe candidates by sigma -> prepfold the best candidate at its DM + candidate plot). Per-step statuses are reported; completed steps survive a later failure. Input is `.fil/.fits`.
- **Input**: `input`, `root`, `dm` (omit for blind search), `dm_min`, `dm_max`, `dm_step`, `nsub`, `downsamp`, `max_dm_trials`, `workers`, `use_rfifind`, `time_s`, `numharm`, `zmax`, `wmax`, `sigma`, `search_single_pulse`, `singlepulse_threshold`, `fold_best`, `top_candidate`, `nbin`, `nsub`, `npart`, `topocentric`, `fold_search`, `threads`, `output_name`, `execution_mode`
- **Output**: `succeeded`, `input`, `dm` (best candidate DM for blind search), `blind_search`, `dm_min`, `dm_max`, `dm_step`, `n_dm_trials`, `steps` (`PipelineStepReport`), `rfi_mask_artifact`, `mask`, `dat_artifact`, `inf_artifact`, `candidates_artifact`, `accel_file_artifact`, `candidates`, `best_candidate`, `n_candidates`, `singlepulse_artifact`, `singlepulse_events`, `n_single_pulse_events`, `folded_artifact`, `bestprof_artifact`, `plot_artifact`, `ps_artifact`, `best_profile`, `duration_s`, `warnings`

### 5.53 `process_dir_new`

- **Purpose**: start a fresh session sub-layer inside the current dataset's process directory (`processed/<dataset-code>_<dataset>/<session>_<n>`) for subsequent tool calls, leaving the previous one untouched. Dataset switches are automatic (responses flag `W_PROCESS_DATA_CHANGE`); call this only when the user explicitly asks to separate the process records of a rerun.
- **Input**: `reason` (optional, recorded in the journal)
- **Output**: `previous_dir`, `process_dir`, `reason`, `note`, `duration_s`, `warnings`
- **Note**: no-op when the journal is disabled (`process_dir = ""`) or `process_dir_unique=false` keeps one exact directory; the `reason` travels into `previous_dir`'s journal as context.

---

## 6. Future Tools

The following tools are out of MVP scope but reserve the interface direction.

### 6.1 `search_mode_process` (implemented as 5.51)

- **Purpose**: search-mode data processing (PRESTO / SIGPROC / heimdall)
- **Input**: `filterbank`, `dm_range`, `algorithm`
- **Output**: a candidate list and a folded archive
- **Note**: differs substantially from the existing dspsr/psrchive pipeline; recommend a separate module

---

## 7. Versioning and Compatibility

- Server versions follow SemVer
- Renaming tools or parameters is a breaking change and requires a major version
- Adding optional parameters and output fields is a minor version
- Output schemas use `result_type` to distinguish synchronous completion from asynchronous acceptance; a new `result_type` value requires a minor version
- Every artifact's `provenance.tool_version` records the server version at generation time
- Backend version changes do not affect the tool contract, but do affect scientific results; they must be recorded in `provenance.backend_version`
- A tool schema's `$id` can be used by clients for caching and compatibility checks

---

## 8. Implementation Checklist

- [ ] Every input schema sets `additionalProperties: false`
- [ ] Every path parameter passes allowlist and `..` validation
- [ ] Every command uses an argv array, never a shell
- [ ] Every long-running job supports cancellation and progress reporting
- [ ] Every output carries `provenance`
- [ ] Every error uses the unified `ErrorBody`
- [ ] Every tool carries the correct annotations
- [ ] Image results provide both the image content and an artifact ID
- [ ] Large files never go through the MCP resource base64 return path
- [ ] Integration tests cover inspect → dedisperse → RFI → profile → TOA → fit
