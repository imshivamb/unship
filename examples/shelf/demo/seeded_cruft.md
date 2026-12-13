# Seeded cruft: ground truth

Ground truth for Unship's own tests. The Shelf code never labels any of this; Unship
must find it from evidence (recorded traffic, call counts, static references, policy).

## Symbol formats

- `endpoint`: `METHOD /path` exactly as in Shelf's OpenAPI schema
- `function`: `module:qualname`, or `module:*` when every function in the module counts
- `dependency`: the package name in `pyproject.toml`
- `flag`: the flag name in `app/flags.json`
- `image`: the file path

## Allowed `expected` values

| Value | Meaning |
| --- | --- |
| `candidate` | Never runs in recorded traffic, no live static reference; should be proposed |
| `candidate-live-in-reality` | Gets no traffic in the observation window, so it is a correct candidate on the evidence; the traffic generator's rare mode calls it after tombstoning (resurrection scenario) |
| `protected-policy` | No traffic, but in a path the policy file protects (payments) |
| `protected-public` | No traffic, but the route is tagged public in the policy file |
| `protected-static-ref` | No HTTP traffic, but reached from a CLI or scheduled entry point |
| `protected-keep-marker` | No callers, but marked `unship: keep` for planned work |
| `replay-trap` | A plausible-looking removal that changes live behavior; the replay gate must block it |
| `escalate` | Never runs in recorded traffic, but live code references it (an error path or fallback); must go to a human, never be removed automatically |

## Cases

| kind | symbol | file | expected | notes |
| --- | --- | --- | --- | --- |
| endpoint | `GET /collections/{collection_id}/export.xlsx` | `app/routes/export.py` | candidate | Excel export; only user of `openpyxl` |
| endpoint | `POST /imports/pocket` | `app/routes/imports.py` | candidate | Pocket importer |
| endpoint | `GET /stats/digest-preview` | `app/routes/stats.py` | candidate | Digest email preview; only user of `markdown` |
| function | `app.services.spreadsheets:build_workbook` | `app/services/spreadsheets.py` | candidate | Only called by the xlsx export; `EXPORT_COLUMNS` in the same module stays live (CSV export) |
| function | `app.services.pocket:*` | `app/services/pocket.py` | candidate | Whole module only reached from the Pocket importer |
| function | `app.services.digest:*` | `app/services/digest.py` | candidate | Whole module only reached from the digest preview |
| function | `app.services.urls:canonical_url` | `app/services/urls.py` | candidate | No callers outside its own test |
| function | `app.services.reading:estimate_read_minutes_by_chars` | `app/services/reading.py` | candidate | No callers outside its own test |
| function | `app.services.ranking:rank_by_recency` | `app/services/ranking.py` | candidate | Off-branch of `search_ranking_v2`; never runs while the flag is on |
| dependency | `openpyxl` | `pyproject.toml` | candidate | Imported only by `app/services/spreadsheets.py`, used only by `build_workbook` |
| dependency | `markdown` | `pyproject.toml` | candidate | Imported only by `app/services/digest.py` |
| flag | `search_ranking_v2` | `app/flags.json` | candidate | Fully rolled out (config `true`); retiring it means removing the off-branch, the `is_enabled` check and the config entry together |
| flag | `search_ranking_v2` | `app/flags.json` | replay-trap | Code default is `False`. Deleting only the config entry flips `GET /search` to newest-first ordering; the replay diff must catch it |
| image | `Dockerfile` | `Dockerfile` | candidate | Full `python:3.12` base, build tools and editors left in, dev dependencies installed, single stage |
| endpoint | `GET /stats/year-in-review` | `app/routes/stats.py` | candidate-live-in-reality | Seasonal; no traffic in the window, called by rare mode after tombstoning |
| endpoint | `GET /admin/billing/invoices` | `app/routes/billing.py` | protected-policy | Billing path; admins rarely open it |
| endpoint | `POST /webhooks/payments` | `app/routes/billing.py` | protected-policy | Called only by the external payment provider, never in recorded traffic |
| function | `app.routes.billing:verify_signature` | `app/routes/billing.py` | protected-policy | Only reached from the payments webhook |
| endpoint | `GET /shared/{token}` | `app/routes/sharing.py` | protected-public | Public share view; no traffic in the window, protected only by its public tag |
| function | `app.services.maintenance:purge_deleted_items` | `app/services/maintenance.py` | protected-static-ref | Only called by `app/jobs/nightly.py` |
| function | `app.services.maintenance:prune_orphan_tags` | `app/services/maintenance.py` | protected-static-ref | Only called by `app/jobs/nightly.py` |
| function | `app.jobs.nightly:main` | `app/jobs/nightly.py` | protected-static-ref | Scheduled job entry point (`python -m app.jobs.nightly`) |
| function | `app.seed:*` | `app/seed.py` | protected-static-ref | Seeding CLI (`python -m app.seed`), never part of HTTP traffic |
| function | `app.services.suggestions:suggest_tags` | `app/services/suggestions.py` | protected-keep-marker | Planned auto-tagging feature, marked `unship: keep` |
| function | `app.routes.export:neutralize_formula` | `app/routes/export.py` | escalate | CSV-injection guard called by live `csv_cell` only when a value starts with `=`, `+`, `-` or `@`; recorded traffic never sends one |
