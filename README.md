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

## One retirement, start to end

1. **Scan.** CI records traffic, builds the reference graph and finds code that nothing uses.
2. **Propose.** A Jira issue shows the evidence and the origin: the commit, the pull request
   and the issue the code was built for.
3. **Approve.** A person decides. Nothing changes before that.
4. **Prove.** CI replaces the code with a tombstone, runs your checks, and replays the
   recorded traffic against the old and the new version. One difference blocks the merge.
5. **Watch.** The tombstone still works and reports every call. One call from the running
   application restores the code at once and marks it keep.
6. **Bury.** After a grace period with no calls, Unship deletes the code and everything only
   it used: helpers, tests, files and dependencies. A Confluence page records what it was, why
   it lived and the proof that nothing broke.

Every code change is deterministic. No language model writes, merges or restores code.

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
| `apps/forge/` | Unship for Jira, Confluence and Rovo: an Atlassian Forge app |
| `examples/shelf/` | Shelf, a demo API with seeded dead code, and its traffic generator |
| `.unship/policy.yml` | Example policy |

## Use it in a repository

Copy `.unship/policy.yml`, then run these in CI:

| Command | What it does |
| --- | --- |
| `unship scan --report terminal` | Find unused code. Add `--report forge` to send it to Jira |
| `unship retire --item "GET /old"` | Change, propose, prove and merge one item |
| `unship merge --item ... --approved ...` | Merge a proven change that a person approved |
| `unship restore --id ts-get-old --hit ...` | Put tombstoned code back after a call |
| `unship audit verify` | Check that the audit trail is intact |

`mode` in the policy sets how far Unship goes alone: `report-only` (the default), `supervised`
(a person approves the merge) or `hands-off` (a proven change merges by itself).

## Ask before you delete: MCP

Coding agents delete code without knowing what production runs. Unship answers them. The same
six tools serve outside agents over MCP and the Unship agent in Rovo chat:

| Tool | Answer |
| --- | --- |
| `is_safe_to_delete` | Dead, alive, protected or unsure for a symbol or a file, and why |
| `get_evidence` | The window, request and call counts, and what goes with the item |
| `get_origin` | Why the code exists: commit, pull request, Jira issues and pages |
| `list_candidates` | Unused code, best candidates first |
| `propose_retirement` | Opens the Jira issue. A person still approves it |
| `get_obituary` | What was retired, the proof and the receipt |

See [`apps/forge/README.md`](apps/forge/README.md) to install the app and connect an agent.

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
