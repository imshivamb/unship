# Unship

Unship proves which code is dead, retires it safely, and shows that nothing broke.

Codebases now grow faster than anyone can review them. They collect endpoints, helpers,
flags and dependencies that nobody dares to delete, because proving that a deletion is
safe is manual work. Unship turns that proof into evidence:

- **Usage:** zero requests and zero runtime calls over the whole observation window.
- **Static references:** no callers in code, config, CLI commands or scheduled jobs.
- **Policy:** protected paths and public routes are never proposed.
- **Tombstones:** code is first disabled and every hit is logged, not deleted.
- **Replay proof:** recorded traffic is replayed against the old and new commit, and any
  behaviour difference blocks the change.
- **Resurrection:** a tombstone hit restores the code and marks it keep.

> Status: early development.

## How it fits together

- **Evidence document** (`evidence.v1`): one versioned JSON format for everything Unship
  knows about a repository: every candidate, escalation, protected item and live item,
  with the evidence and the reason. The CLI, the MCP tools and every reporter read it.
  Schemas: `packages/core/unship/schema/`.
- **Plugins**: usage sources (`Collector`), languages (`Analyzer`), code hosts
  (`CodeHost`), destinations (`Reporter`) and optional language models (`Model`) are
  Python entry points, so a new language or platform is a new package, not a fork.
- **Policy** (`.unship/policy.yml`): what is analyzed, what is protected, the windows and
  the autonomy mode. Without a `mode`, Unship only reports.
- **Audit trail** (`.unship/audit.jsonl`): every change Unship makes, hash-chained and
  committed with the change. `unship audit verify` checks it.
- **Recorder and runtime**: `unship.collect.recorder` records requests and function calls
  from any ASGI app, with secrets removed; `unship.runtime.tombstoned` disables code and
  reports every call.

## Repository layout

| Path | What it is |
| --- | --- |
| `packages/core/` | The `unship` Python package and CLI |
| `examples/shelf/` | Shelf, a demo API with seeded dead code, and its traffic generator |
| `.unship/policy.yml` | Example policy |

## Run locally

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12+.

```sh
uv sync
uv run unship --help
uv run ruff check
uv run ruff format --check
uv run pytest
```

## License

MIT, see `LICENSE`.
