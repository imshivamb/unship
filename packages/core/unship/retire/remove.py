"""Remove retired code for good, with everything that only it used.

``remove_item`` handles what comes after the tombstone, and what never needs one:

- an endpoint or function whose grace period passed with no hits: its code, then every
  helper, class, constant and import that nothing else uses, its tests, and the
  dependencies that nothing imports any more;
- a fully rolled out flag: the check, the branch that never ran and the config entry;
- an unused dependency: its manifest line.

Every step is deterministic. The static model is rebuilt after each cut, so a name goes
only when no live code refers to it. Code with usage, protected code and code marked
``unship: keep`` always stays.
"""

import ast
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from unship.analyze.static_graph import analyze
from unship.evidence import find
from unship.model import StaticModel
from unship.policy import Policy, Project
from unship.retire.tombstone import load_registry, write_registry

Definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


class RemoveError(Exception):
    """The item cannot be removed automatically; a human must decide."""


def remove_item(repo: Path, document: dict[str, Any], item: str, policy: Policy) -> dict[str, Any]:
    """Edit the working tree; return what was removed."""
    entry = find(document, item)
    if entry is None or entry["verdict"] != "candidate" or entry["symbol"] != item:
        raise RemoveError(f"{item!r} is not a current candidate")
    work = _Removal(repo, document, policy)
    if entry["phase"] == "hard-delete":
        work.tombstoned(entry["evidence"]["tombstone"])
    elif entry["kind"] == "flag":
        work.flag(entry)
    elif entry["kind"] == "dependency":
        if users := entry["evidence"].get("used_only_by"):
            raise RemoveError(f"{item} is still imported for {', '.join(users)}; retire that first")
        work.dependency(item)
    else:
        raise RemoveError(f"{item!r} ({entry['kind']}) needs a human to change it")
    return {"item": item, "kind": entry["kind"], **work.summary()}


class _Removal:
    def __init__(self, repo: Path, document: dict[str, Any], policy: Policy) -> None:
        self.repo, self.document, self.policy = repo, document, policy
        self.project: Project = policy.project
        self.before: StaticModel = analyze(repo, self.project)
        self.symbols: list[str] = []
        self.routes: list[tuple[str, str]] = []
        self.tests: list[str] = []
        self.dependencies: list[str] = []
        self.files: list[str] = []  # deleted whole

    def summary(self) -> dict[str, Any]:
        return {
            "symbols": sorted(self.symbols),
            "routes": [f"{m} {p}" for m, p in sorted(self.routes)],
            "tests": sorted(self.tests),
            "dependencies": sorted(self.dependencies),
            "files": sorted(self.files),
        }

    # -- what to remove ----------------------------------------------------------------------

    def tombstoned(self, ident: str) -> None:
        registry = load_registry(self.repo, self.project)
        entry = registry.pop(ident, None)
        if entry is None:
            raise RemoveError(f"no tombstone with id {ident!r}")
        write_registry(self.repo, self.project, registry)
        self._cut(set(entry["symbols"]))
        self._finish()

    def flag(self, entry: dict[str, Any]) -> None:
        name, value = entry["symbol"], entry["evidence"]["config"]
        lost: set[str] = set()
        for check in [c for c in self.before.flag_checks if c.name == name]:
            lost |= {
                r.target
                for r in self.before.refs
                if r.source == check.source and r.flag == (name, not value)
            }
            self._unwrap(self.repo / check.file, name, value)
        path = self.repo / self.project.flags_file
        flags = json.loads(path.read_text())
        del flags[name]
        path.write_text(json.dumps(flags, indent=2) + "\n")
        for file in {c.file for c in self.before.flag_checks if c.name == name}:
            _drop_unused_imports(self.repo / file)
        self._cascade(lost)
        self._finish()

    def dependency(self, name: str) -> None:
        declared = next((d for d in self.before.dependencies if d.name == name), None)
        if declared is None:
            raise RemoveError(f"{name} is not declared")
        path = self.repo / declared.file
        lines = path.read_text().splitlines(keepends=True)
        if not re.match(r"\s*[\"']" + re.escape(declared.declared_as), lines[declared.line - 1]):
            raise RemoveError(f"cannot remove {name} from {declared.file} automatically")
        del lines[declared.line - 1]
        path.write_text("".join(lines))
        self.dependencies.append(name)
        if (self.repo / "uv.lock").exists() and shutil.which("uv"):
            lock = subprocess.run(
                ["uv", "lock", "-q"], cwd=self.repo, capture_output=True, text=True
            )
            if lock.returncode != 0:
                raise RemoveError(f"uv lock failed without {name}:\n{lock.stderr[-1000:]}")

    # -- how ---------------------------------------------------------------------------------

    def _cut(self, symbols: set[str]) -> None:
        """Delete the definitions of ``symbols``, then whatever only they used."""
        model = analyze(self.repo, self.project)
        lost: set[str] = set()
        by_file: dict[str, set[str]] = {}
        for symbol in symbols:
            module, name = symbol.split(":")
            by_file.setdefault(model.modules[module], set()).add(name)
            lost |= {r.target for r in model.refs if _inside(r.source, symbol)}
            self.symbols.append(symbol)
            self.routes += [(r.method, r.path) for r in model.routes if r.handler == symbol]
        for file, names in by_file.items():
            path = self.repo / file
            _delete_definitions(path, names)
            _drop_unused_imports(path)
        self._cascade(lost - symbols)

    def _cascade(self, lost: set[str]) -> None:
        """Delete each symbol that lost a user and now has none."""
        model = analyze(self.repo, self.project)
        dead = {t for t in lost if ":" in t and self._is_orphan(model, t)}
        if dead:
            self._cut(dead)

    def _is_orphan(self, model: StaticModel, symbol: str) -> bool:
        module, name = symbol.split(":")
        function = model.functions.get(symbol)
        known = (
            function is not None
            or symbol in model.classes
            or name in model.module_globals.get(module, ())
        )
        if not known or any(
            r.target == symbol and not _inside(r.source, symbol) for r in model.refs
        ):
            return False
        if function and (function.keep_marker or symbol in model.entry_functions):
            return False
        if any(r.handler == symbol for r in model.routes):
            return False
        if self.policy.protected_path_reason(model.modules[module]):
            return False
        entry = find(self.document, symbol)
        return entry is None or entry["verdict"] not in ("alive", "protected")

    def _unwrap(self, path: Path, name: str, value: bool) -> None:
        """Replace ``if <flag check>: A else: B`` by the branch that runs."""
        function = self.project.flags_check.split(":")[1]
        lines = path.read_text().splitlines(keepends=True)
        for node in ast.walk(ast.parse("".join(lines))):
            if not isinstance(node, ast.If):
                continue
            test, wanted = node.test, value
            if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
                test, wanted = test.operand, not value
            if not (
                isinstance(test, ast.Call)
                and getattr(test.func, "id", getattr(test.func, "attr", None)) == function
                and test.args
                and getattr(test.args[0], "value", None) == name
            ):
                continue
            if lines[node.lineno - 1].lstrip().startswith("elif"):
                break
            keep = node.body if wanted else node.orelse
            kept: list[str] = []
            if keep:
                shift = keep[0].col_offset - node.col_offset
                block = lines[keep[0].lineno - 1 : keep[-1].end_lineno]
                kept = [line[shift:] if line.strip() else line for line in block]
            lines[node.lineno - 1 : node.end_lineno] = kept
            path.write_text("".join(lines))
            return
        raise RemoveError(f"the check of {name} in {path.name} is not a plain if statement")

    def _finish(self) -> None:
        """Remove empty modules, the tests of removed code and unused dependencies."""
        model = analyze(self.repo, self.project)
        for module in {s.split(":")[0] for s in self.symbols}:
            path = self.repo / self.before.modules[module]
            if path.name != "__init__.py" and _is_empty(path) and not _imported(model, module):
                path.unlink()
                self.files.append(self.before.modules[module])
        self._remove_tests(analyze(self.repo, self.project))
        used = {u.package for u in analyze(self.repo, self.project).external_uses}
        used_before = {u.package for u in self.before.external_uses}
        for dependency in self.before.dependencies:
            imports = set(dependency.imports)
            if imports & used_before and not imports & used:
                self.before = analyze(self.repo, self.project)  # fresh manifest line numbers
                self.dependency(dependency.name)

    def _remove_tests(self, model: StaticModel) -> None:
        gone = [_route_pattern(path) for _, path in self.routes]
        alive = [_route_pattern(route.path) for route in model.routes]
        names = {s.split(":")[1] for s in self.symbols}
        modules = {s.split(":")[0] for s in self.symbols}
        tool_tests = tuple(f"{t}/" for t in self.project.tool_tests)
        for directory in self.project.tests:
            for path in sorted((self.repo / directory).rglob("*.py")):
                rel = path.relative_to(self.repo).as_posix()
                if rel.startswith(tool_tests):
                    continue
                tree = ast.parse(path.read_text())
                imported = {
                    a.asname or a.name
                    for node in tree.body
                    if isinstance(node, ast.ImportFrom) and node.module in modules
                    for a in node.names
                    if a.name in names
                }
                dead = {
                    node.name
                    for node in tree.body
                    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
                    and node.name.startswith("test")
                    and _exercises(node, gone, alive, imported)
                }
                dead -= _trim_tests(path, tree, dead, imported)
                if not dead:
                    continue
                tree = ast.parse(path.read_text())
                self.tests += [f"{rel}::{name}" for name in dead]
                helpers = _names_in([n for n in tree.body if getattr(n, "name", None) in dead])
                _delete_definitions(path, dead)
                _drop_unused_imports(path)
                _delete_unused_globals(path, helpers)
                if not re.search(r"^\s*(async )?def test", path.read_text(), re.MULTILINE):
                    path.unlink()
                    self.files.append(rel)


def _inside(source: str, symbol: str) -> bool:
    return source == symbol or source.startswith(symbol + ".")


def _imported(model: StaticModel, module: str) -> bool:
    return any(r.target == module or r.target.startswith(f"{module}:") for r in model.refs)


def _route_pattern(path: str) -> re.Pattern[str]:
    return re.compile("^" + re.sub(r"\\\{\w+\\\}", r"[^/]+", re.escape(path)) + r"(\?.*)?$")


def _exercises(node: ast.AST, gone: list, alive: list, imported: set[str]) -> bool:
    """The test uses a removed route that no live route also matches, or a removed name."""
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and child.id in imported:
            return True
        if isinstance(child, ast.JoinedStr):
            text = "".join(v.value if isinstance(v, ast.Constant) else "x" for v in child.values)
        elif isinstance(child, ast.Constant) and isinstance(child.value, str):
            text = child.value
        else:
            continue
        if any(p.match(text) for p in gone) and not any(p.match(text) for p in alive):
            return True
    return False


# -- text edits --------------------------------------------------------------------------------


def _defined_names(node: ast.stmt) -> set[str]:
    if isinstance(node, Definition):
        return {node.name}
    targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
    return {t.id for t in targets if isinstance(t, ast.Name)}


def _delete_definitions(path: Path, names: set[str]) -> None:
    """Delete top-level definitions (or methods, as ``Class.method``) by name."""
    lines = path.read_text().splitlines(keepends=True)
    tree = ast.parse("".join(lines))
    nodes = [n for n in tree.body if _defined_names(n) & names]
    for owner in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        nodes += [n for n in owner.body if {f"{owner.name}.{d}" for d in _defined_names(n)} & names]
    _delete_nodes(path, lines, nodes)


def _delete_nodes(path: Path, lines: list[str], nodes: list[ast.stmt]) -> None:
    for node in sorted(nodes, key=lambda n: -n.lineno):
        decorators = [d.lineno for d in getattr(node, "decorator_list", [])]
        start = min([*decorators, node.lineno]) - 1
        while start > 0 and lines[start - 1].lstrip().startswith("#"):
            start -= 1  # the comment that belongs to the definition
        above, end = start, node.end_lineno
        while above > 0 and not lines[above - 1].strip():
            above -= 1
        while end < len(lines) and not lines[end].strip():
            end += 1
        blank = max(start - above, end - node.end_lineno)  # keep the larger gap
        lines[above:end] = ["\n"] * blank if above > 0 else []
    path.write_text("".join(lines).rstrip() + "\n")


def _trim_tests(path: Path, tree: ast.Module, dead: set[str], imported: set[str]) -> set[str]:
    """In tests that also check live code, delete only the statements that use removed
    names. Returns the tests that still assert something, which stay."""
    kept, cuts = set(), []
    for test in (n for n in tree.body if getattr(n, "name", None) in dead):
        using = [n for n in test.body if _names_in([n]) & imported]
        rest = [n for n in test.body if n not in using]
        if using and any(isinstance(n, ast.Assert) for n in rest):
            kept.add(test.name)
            cuts += using
    if cuts:
        lines = path.read_text().splitlines(keepends=True)
        for node in sorted(cuts, key=lambda n: -n.lineno):
            del lines[node.lineno - 1 : node.end_lineno]
        path.write_text("".join(lines))
        _drop_unused_imports(path)
    return kept


def _names_in(nodes: list[ast.AST]) -> set[str]:
    return {c.id for n in nodes for c in ast.walk(n) if isinstance(c, ast.Name)}


def _delete_unused_globals(path: Path, names: set[str]) -> None:
    lines = path.read_text().splitlines(keepends=True)
    tree = ast.parse("".join(lines))
    dead = [
        n
        for n in tree.body
        if (defined := _defined_names(n) & names)
        and not defined & _names_in([other for other in tree.body if other is not n])
    ]
    if dead:
        _delete_nodes(path, lines, dead)
        _drop_unused_imports(path)


def _drop_unused_imports(path: Path) -> None:
    """Remove imported names that the module no longer uses; ``# noqa`` imports stay."""
    lines = path.read_text().splitlines(keepends=True)
    tree = ast.parse("".join(lines))
    used = _names_in([tree])
    for node in ast.walk(tree):  # names in string annotations and __all__
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            used |= set(re.findall(r"\w+", node.value)) if len(node.value) < 200 else set()
    for node in reversed(tree.body):
        if not isinstance(node, ast.Import | ast.ImportFrom):
            continue
        if path.name == "__init__.py" or "noqa" in lines[node.lineno - 1]:
            continue
        if getattr(node, "module", None) == "__future__":
            continue
        keep = [a for a in node.names if (a.asname or a.name.split(".")[0]) in used]
        if len(keep) == len(node.names):
            continue
        text = []
        if keep:
            node.names = keep
            text = [ast.unparse(node) + "\n"]
            if len(text[0]) > 100:
                head, _, _ = text[0].partition(" import ")
                parts = [f"    {a.name}{f' as {a.asname}' if a.asname else ''},\n" for a in keep]
                text = [f"{head} import (\n", *parts, ")\n"]
        lines[node.lineno - 1 : node.end_lineno] = text
    path.write_text(re.sub(r"\n{4,}", "\n\n\n", "".join(lines)).lstrip("\n"))
    tidy_header(path)


def tidy_header(path: Path) -> None:
    """Blank lines after the docstring and the imports, as formatters want them: one, or two
    before a definition. Needed where an import or a definition went away."""
    lines = path.read_text().splitlines(keepends=True)
    body = ast.parse("".join(lines)).body
    for before, after in reversed(list(zip(body, body[1:], strict=False))):
        decorators = [d.lineno for d in getattr(after, "decorator_list", [])]
        gap = lines[before.end_lineno : min([*decorators, after.lineno]) - 1]
        is_header = isinstance(before, ast.Import | ast.ImportFrom | ast.Expr)
        if not is_header or any(line.strip() for line in gap):
            continue
        wanted = 2 if isinstance(after, Definition) else 1
        if len(gap) > wanted or (gap and len(gap) < wanted):
            lines[before.end_lineno : before.end_lineno + len(gap)] = ["\n"] * wanted
    path.write_text("".join(lines))


def _is_empty(path: Path) -> bool:
    """Only a docstring and imports are left."""
    return all(
        isinstance(n, ast.Import | ast.ImportFrom)
        or (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))
        for n in ast.parse(path.read_text()).body
    )
