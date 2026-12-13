"""Declared Python dependencies: ``pyproject.toml``, ``uv.lock`` and installed metadata."""

import re
import tomllib
from importlib.metadata import packages_distributions
from pathlib import Path

from unship.model import Dependency


def declared_dependencies(root: Path) -> list[Dependency]:
    """The runtime dependencies in ``root/pyproject.toml``, with the import names they
    provide and the packages that need them in ``uv.lock``."""
    path = root / "pyproject.toml"
    if not path.exists():
        return []
    requirements = tomllib.loads(path.read_text()).get("project", {}).get("dependencies", [])
    import_names = _import_names()
    dependents = _lock_dependents(root / "uv.lock")
    out = []
    for requirement in sorted(requirements):
        name = re.split(r"[\s<>=!~;\[]", requirement, maxsplit=1)[0]
        key = _norm(name)
        out.append(
            Dependency(
                name=key,
                declared_as=name,
                imports=tuple(sorted(import_names.get(key, {key.replace("-", "_")}))),
                file="pyproject.toml",
                line=_pyproject_line(path, name),
                required_by=tuple(dependents.get(key, [])),
            )
        )
    return out


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _import_names() -> dict[str, set[str]]:
    names: dict[str, set[str]] = {}
    for module, dists in packages_distributions().items():
        for dist in dists:
            names.setdefault(_norm(dist), set()).add(module)
    return names


def _lock_dependents(lock: Path) -> dict[str, list[str]]:
    if not lock.exists():
        return {}
    data = tomllib.loads(lock.read_text())
    dependents: dict[str, set[str]] = {}
    for package in data.get("package", []):
        for dep in package.get("dependencies", []):
            dependents.setdefault(_norm(dep["name"]), set()).add(_norm(package["name"]))
    return {k: sorted(v) for k, v in dependents.items()}


def _pyproject_line(path: Path, name: str) -> int:
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if re.match(rf'\s*"{re.escape(name)}[\s<>=!~;\["]', line, re.IGNORECASE):
            return number
    return 1
