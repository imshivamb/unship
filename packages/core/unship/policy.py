"""Loading and validation of ``.unship/policy.yml``."""

import fnmatch
import re
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import yaml

MODES = ("report-only", "supervised", "hands-off")
DEFAULT_MODE = "report-only"  # a policy without ``mode`` only reports; it changes nothing
TOMBSTONE_MODES = ("observe", "block")
_DURATION = re.compile(r"^(\d+)([smhd])$")
CHECKS: dict[str, Any] = {"checks": []}
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}


class PolicyError(ValueError):
    """The policy file is missing, malformed or has an invalid value."""


@dataclass(frozen=True)
class Windows:
    observation: timedelta
    recency: timedelta
    grace: timedelta


@dataclass(frozen=True)
class ProtectedPath:
    glob: str
    reason: str


@dataclass(frozen=True)
class PublicRoute:
    method: str
    path: str
    reason: str


@dataclass(frozen=True)
class MergeCriteria:
    replay_max_diffs: int
    replay_min_live_route_coverage: float
    scans_max_new_high: int
    tests_must_pass: bool


@dataclass(frozen=True)
class Replay:
    """How to run the analyzed app for recording and for the replay proof."""

    app: str  # ASGI factory for replay, "module:function"; it trusts the replay headers
    serve: str  # the production ASGI app, "module:attribute"
    seed: str  # module run as ``python -m <seed> --db <file> --rng-seed <n>``
    database_env: str  # environment variable that holds the SQLite database path
    health: str = "/healthz"
    principals: str | None = None  # SQL: token hashes of the users in a database
    share_tokens: str | None = None  # SQL: raw tokens that appear in recorded paths
    traffic: str | None = None  # module with the load generator's command line


@dataclass(frozen=True)
class Project:
    """What Unship analyzes in the repo, and where its own files live."""

    source: tuple[str, ...]  # package directories, repo-relative; their parent is the import root
    tests: tuple[str, ...] = ("tests",)  # references from here never count as live usage
    tool_tests: tuple[str, ...] = ()  # tests of tooling, not of the app; never removed with it
    flags_file: str | None = None  # JSON object of flag name -> configured value
    flags_check: str | None = None  # ``module:function`` that reads a flag
    tombstone_registry: str = ".unship/tombstones.json"
    tombstone_import: str = "from unship.runtime import tombstoned"
    checks: tuple[str, ...] = ()  # shell commands that must pass on every change
    replay: Replay | None = None


@dataclass(frozen=True)
class Policy:
    project: Project
    mode: str
    windows: Windows
    min_requests: int
    protected_paths: tuple[ProtectedPath, ...]
    public_routes: tuple[PublicRoute, ...]
    max_items_per_retirement: int
    merge_criteria: MergeCriteria
    tombstone_mode: str = "observe"

    def protected_path_reason(self, file: str) -> str | None:
        """The reason a repo-relative file is protected, or ``None``."""
        for entry in self.protected_paths:
            if fnmatch.fnmatchcase(file, entry.glob):
                return f"{entry.glob}: {entry.reason}"
        return None

    def public_route_reason(self, method: str, path: str) -> str | None:
        """The reason a route is tagged public, or ``None``."""
        for entry in self.public_routes:
            if (entry.method, entry.path) == (method, path):
                return entry.reason
        return None

    def with_windows(self, **overrides: timedelta | None) -> "Policy":
        """A copy with some windows replaced (used for compressed demo windows)."""
        current = self.windows
        windows = Windows(
            **{
                name: getattr(current, name) if overrides.get(name) is None else overrides[name]
                for name in ("observation", "recency", "grace")
            }
        )
        return Policy(**{**self.__dict__, "windows": windows})


def parse_duration(text: str) -> timedelta:
    """``30d``, ``2h``, ``15m`` or ``45s`` as a timedelta."""
    match = _DURATION.match(str(text).strip())
    if not match:
        raise PolicyError(f"bad duration {text!r}; use a number and one of s, m, h, d")
    return timedelta(**{_UNITS[match.group(2)]: int(match.group(1))})


def load_policy(path: Path) -> Policy:
    """Read and validate a policy file."""
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as exc:
        raise PolicyError(f"cannot read {path}: {exc}") from exc
    return parse_policy(data)


def parse_policy(data: Any) -> Policy:
    """Validate an already-decoded policy document."""
    root = _mapping(
        data,
        "policy",
        required={
            "project",
            "tombstones",
            "windows",
            "evidence",
            "protected_paths",
            "public_routes",
            "limits",
            "merge_criteria",
        },
        optional=frozenset({"mode"}),
    )
    mode = root.get("mode", DEFAULT_MODE)
    if mode not in MODES:
        raise PolicyError(f"mode must be one of {', '.join(MODES)}, not {mode!r}")
    windows = _mapping(root["windows"], "windows", required={"observation", "recency", "grace"})
    tombstones = _mapping(root["tombstones"], "tombstones", required={"mode"})
    if tombstones["mode"] not in TOMBSTONE_MODES:
        raise PolicyError(
            f"tombstones.mode must be one of {', '.join(TOMBSTONE_MODES)}, "
            f"not {tombstones['mode']!r}"
        )
    evidence = _mapping(root["evidence"], "evidence", required={"min_requests"})
    limits = _mapping(root["limits"], "limits", required={"max_items_per_retirement"})
    merge = _mapping(
        root["merge_criteria"],
        "merge_criteria",
        required={
            "replay_max_diffs",
            "replay_min_live_route_coverage",
            "scans_max_new_high",
            "tests_must_pass",
        },
    )
    return Policy(
        project=_project(root["project"]),
        mode=mode,
        windows=Windows(**{k: parse_duration(v) for k, v in windows.items()}),
        min_requests=_number(evidence["min_requests"], "evidence.min_requests", int, minimum=0),
        protected_paths=tuple(
            _protected(e, i) for i, e in enumerate(_list(root, "protected_paths"))
        ),
        public_routes=tuple(_public(e, i) for i, e in enumerate(_list(root, "public_routes"))),
        max_items_per_retirement=_number(
            limits["max_items_per_retirement"], "limits.max_items_per_retirement", int, minimum=1
        ),
        tombstone_mode=tombstones["mode"],
        merge_criteria=MergeCriteria(
            replay_max_diffs=_number(
                merge["replay_max_diffs"], "merge_criteria.replay_max_diffs", int, minimum=0
            ),
            replay_min_live_route_coverage=_number(
                merge["replay_min_live_route_coverage"],
                "merge_criteria.replay_min_live_route_coverage",
                float,
                minimum=0,
                maximum=1,
            ),
            scans_max_new_high=_number(
                merge["scans_max_new_high"], "merge_criteria.scans_max_new_high", int, minimum=0
            ),
            tests_must_pass=_bool(merge["tests_must_pass"], "merge_criteria.tests_must_pass"),
        ),
    )


def _mapping(
    value: Any, where: str, required: set[str], optional: frozenset[str] = frozenset()
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PolicyError(f"{where} must be a mapping")
    missing, unknown = required - value.keys(), value.keys() - required - optional
    if missing:
        raise PolicyError(f"{where} is missing {', '.join(sorted(missing))}")
    if unknown:
        raise PolicyError(f"{where} has unknown key(s) {', '.join(sorted(unknown))}")
    return value


def _project(value: Any) -> Project:
    item = _mapping(
        value,
        "project",
        required={"source"},
        optional=frozenset({"tests", "tool_tests", "flags", "tombstones", "checks", "replay"}),
    )
    flags = _mapping(item.get("flags", {}), "project.flags", set(), frozenset({"file", "check"}))
    if bool(flags.get("file")) != bool(flags.get("check")):
        raise PolicyError("project.flags needs both file and check, or neither")
    check = flags.get("check")
    if check is not None and not re.fullmatch(r"[\w.]+:\w+", _text(check, "project.flags.check")):
        raise PolicyError(f"project.flags.check must look like 'module:function', not {check!r}")
    tombstones = _mapping(
        item.get("tombstones", {}), "project.tombstones", set(), frozenset({"registry", "import"})
    )
    defaults = Project(source=())
    return Project(
        source=_paths(item["source"], "project.source", allow_empty=False),
        tests=_paths(item.get("tests", list(defaults.tests)), "project.tests"),
        tool_tests=_paths(item.get("tool_tests", []), "project.tool_tests"),
        flags_file=_text(flags["file"], "project.flags.file") if flags.get("file") else None,
        flags_check=check,
        tombstone_registry=_text(
            tombstones.get("registry", defaults.tombstone_registry), "project.tombstones.registry"
        ),
        tombstone_import=_text(
            tombstones.get("import", defaults.tombstone_import), "project.tombstones.import"
        ),
        checks=tuple(
            _text(c, f"project.checks[{i}]")
            for i, c in enumerate(_list({**CHECKS, **item}, "checks"))
        ),
        replay=_replay(item["replay"]) if "replay" in item else None,
    )


def _replay(value: Any) -> Replay:
    item = _mapping(
        value,
        "project.replay",
        required={"app", "serve", "seed", "database_env"},
        optional=frozenset({"health", "principals", "share_tokens", "traffic"}),
    )
    texts = {key: _text(text, f"project.replay.{key}") for key, text in item.items()}
    for key in ("app", "serve"):
        if not re.fullmatch(r"[\w.]+:\w+", texts[key]):
            raise PolicyError(f"project.replay.{key} must look like 'module:name'")
    return Replay(**texts)


def _paths(value: Any, where: str, allow_empty: bool = True) -> tuple[str, ...]:
    if not isinstance(value, list) or not (value or allow_empty):
        raise PolicyError(f"{where} must be a {'' if allow_empty else 'non-empty '}list of paths")
    paths = tuple(_text(v, f"{where}[{i}]").strip("/") for i, v in enumerate(value))
    if any(p.startswith("..") or p.startswith("/") for p in paths):
        raise PolicyError(f"{where} must hold repo-relative paths")
    return paths


def _list(root: dict[str, Any], key: str) -> list[Any]:
    value = root[key]
    if not isinstance(value, list):
        raise PolicyError(f"{key} must be a list")
    return value


def _protected(entry: Any, index: int) -> ProtectedPath:
    item = _mapping(entry, f"protected_paths[{index}]", required={"glob", "reason"})
    return ProtectedPath(
        glob=_text(item["glob"], f"protected_paths[{index}].glob"),
        reason=_text(item["reason"], f"protected_paths[{index}].reason"),
    )


def _public(entry: Any, index: int) -> PublicRoute:
    where = f"public_routes[{index}]"
    item = _mapping(entry, where, required={"route", "reason"})
    method, _, path = _text(item["route"], f"{where}.route").partition(" ")
    if method.upper() != method or not path.startswith("/"):
        raise PolicyError(f"{where}.route must look like 'GET /path', not {item['route']!r}")
    return PublicRoute(method=method, path=path, reason=_text(item["reason"], f"{where}.reason"))


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PolicyError(f"{where} must be a non-empty string")
    return value.strip()


def _bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise PolicyError(f"{where} must be true or false")
    return value


def _number(value: Any, where: str, kind: type, minimum: float, maximum: float | None = None):
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise PolicyError(f"{where} must be a number")
    if kind is int and not isinstance(value, int):
        raise PolicyError(f"{where} must be a whole number")
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f">= {minimum}" + (f" and <= {maximum}" if maximum is not None else "")
        raise PolicyError(f"{where} must be {bounds}")
    return kind(value)
