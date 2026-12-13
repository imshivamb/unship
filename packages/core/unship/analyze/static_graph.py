"""Static analysis of the app package: what exists and what refers to what.

Rules:
- Only the policy's ``project.source`` packages are analyzed. References from
  ``project.tests`` are collected separately and never count as live usage; tests of
  tooling (``project.tool_tests``) are not app tests.
- Import statements are not references. Decoration is not a reference to the decorated
  function: route registration (``@router.get(...)``) only tells us which function serves
  a route. The decorator expression itself is code that runs where the ``def`` is, so it
  references the decorator (``router``, ``tombstoned``) from that scope.
- Module-level code runs at import, so its references are roots, as are
  ``if __name__ == "__main__":`` blocks, ``[project.scripts]`` entries and
  ``python -m module`` or ``module:function`` mentions in deployment config.
- A reference to a class counts as a reference to all of its methods.
- References inside ``if <flag check>("flag"):`` branches carry the flag and branch value;
  the flag check function is ``project.flags.check``.
"""

import ast
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from unship.policy import Project

HTTP_METHODS = {"get", "post", "put", "patch", "delete"}
KEEP_MARKER = "unship: keep"
DYNAMIC_CALLS = {"getattr", "__import__", "globals", "locals", "import_module"}
CONFIG_GLOBS = (
    "Dockerfile*",
    "Procfile",
    "*.sh",
    "*.yml",
    "*.yaml",
    ".github/workflows/*.yml",
    "deploy/**/*",
)
# Tests of the automation itself mention app symbols and routes as data; they do not test
# the app and are never removed with it.
SQL_TABLE = re.compile(r"\b(?:FROM|JOIN|INTO|UPDATE)\s+([a-z_][a-z0-9_]*)", re.IGNORECASE)


@dataclass
class Function:
    symbol: str
    module: str
    qualname: str
    file: str
    line: int  # the ``def`` line
    first_line: int  # first decorator line, as in ``co_firstlineno``
    class_symbol: str | None
    keep_marker: bool
    tables: frozenset[str]


@dataclass(frozen=True)
class Ref:
    source: str  # function symbol, or "<module>:<module name>" for module-level code
    target: str  # "module:name" (function, class or global) or a module name
    file: str
    line: int
    flag: tuple[str, bool] | None = None  # (flag, branch value) when inside a flag check
    main_block: bool = False


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    handler: str
    file: str
    line: int


@dataclass(frozen=True)
class FlagCheck:
    name: str
    default: bool
    source: str
    file: str
    line: int


@dataclass(frozen=True)
class ExternalUse:
    package: str  # top-level import name
    source: str
    file: str
    line: int


@dataclass
class StaticModel:
    functions: dict[str, Function] = field(default_factory=dict)
    classes: dict[str, list[str]] = field(default_factory=dict)  # class symbol -> methods
    module_globals: dict[str, set[str]] = field(default_factory=dict)
    modules: dict[str, str] = field(default_factory=dict)  # module -> file
    refs: list[Ref] = field(default_factory=list)
    routes: list[Route] = field(default_factory=list)
    flag_checks: list[FlagCheck] = field(default_factory=list)
    external_uses: list[ExternalUse] = field(default_factory=list)
    dynamic_modules: dict[str, list[int]] = field(default_factory=dict)
    entry_modules: dict[str, str] = field(default_factory=dict)  # module -> why
    entry_functions: dict[str, str] = field(default_factory=dict)  # symbol -> why
    config_text: dict[str, str] = field(default_factory=dict)  # file -> text
    packages: set[str] = field(default_factory=set)  # top-level packages analyzed
    flag_check: str | None = None  # ``module:function`` that reads a flag

    def module_source(self, module: str) -> str:
        return f"<module>:{module}"

    def functions_in(self, module: str) -> list[Function]:
        return [f for f in self.functions.values() if f.module == module]


def module_name(path: Path, root: Path) -> str:
    parts = path.relative_to(root).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def analyze(root: Path, project: Project) -> StaticModel:
    """Build the static model of the project's source packages under ``root``."""
    model = StaticModel(flag_check=project.flags_check)
    files: list[tuple[Path, Path]] = []  # (file, import root)
    for source in project.source:
        package = root / source
        model.packages.add(package.name)
        files += [(path, package.parent) for path in sorted(package.rglob("*.py"))]
    trees: dict[str, tuple[ast.Module, str, list[str]]] = {}
    for path, import_root in files:
        module = module_name(path, import_root)
        source = path.read_text()
        rel = path.relative_to(root).as_posix()
        model.modules[module] = rel
        trees[module] = (ast.parse(source, rel), rel, source.splitlines())
    for module, (tree, rel, lines) in trees.items():
        _inventory(model, module, tree, rel, lines)
    for module, (tree, rel, _) in trees.items():
        imports = _imports(tree, module, model)
        _Visitor(model, module, rel, imports).visit_module(tree)
        _routes(model, module, tree, rel)
    _config_entries(model, root)
    return model


# -- inventory -----------------------------------------------------------------------------


def _inventory(model: StaticModel, module: str, tree: ast.Module, rel: str, lines: list[str]):
    globals_: set[str] = set()
    model.module_globals[module] = globals_

    def add_function(node: ast.FunctionDef | ast.AsyncFunctionDef, qualname: str, cls: str | None):
        first = min([d.lineno for d in node.decorator_list] + [node.lineno])
        symbol = f"{module}:{qualname}"
        model.functions[symbol] = Function(
            symbol=symbol,
            module=module,
            qualname=qualname,
            file=rel,
            line=node.lineno,
            first_line=first,
            class_symbol=cls,
            keep_marker=_has_keep_marker(lines, first, node.lineno),
            tables=frozenset(_tables(node)),
        )
        if cls:
            model.classes[cls].append(symbol)
        for child in _direct_defs(node.body):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                add_function(child, f"{qualname}.<locals>.{child.name}", None)

    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            add_function(node, node.name, None)
        elif isinstance(node, ast.ClassDef):
            cls = f"{module}:{node.name}"
            model.classes[cls] = []
            for child in node.body:
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                    add_function(child, f"{node.name}.{child.name}", cls)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            globals_ |= {t.id for t in targets if isinstance(t, ast.Name)}


def _direct_defs(body: list[ast.stmt]):
    """Function definitions nested directly or inside control flow, not inside other defs."""
    for node in body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            yield node
        elif not isinstance(node, ast.ClassDef):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.stmt):
                    yield from _direct_defs([child])


def _has_keep_marker(lines: list[str], first_line: int, def_line: int) -> bool:
    if KEEP_MARKER in lines[def_line - 1]:
        return True
    index = first_line - 2
    while index >= 0 and lines[index].strip().startswith("#"):
        if KEEP_MARKER in lines[index]:
            return True
        index -= 1
    return False


def _tables(node: ast.AST) -> set[str]:
    tables = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            tables |= {t.lower() for t in SQL_TABLE.findall(child.value)}
    return tables


# -- imports and name resolution -----------------------------------------------------------


@dataclass(frozen=True)
class Binding:
    kind: str  # "module", "symbol" or "external"
    target: str  # module name, "module:name", or the external top-level package


def _imports(tree: ast.Module, module: str, model: StaticModel) -> dict[str, Binding]:
    bindings: dict[str, Binding] = {}
    package = (
        module
        if model.modules.get(module, "").endswith("__init__.py")
        else (module.rpartition(".")[0])
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.asname or alias.name.split(".")[0]
                target = alias.name if alias.asname else alias.name.split(".")[0]
                bindings[name] = _module_binding(target, model)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = package.split(".")
                anchor = anchor[: len(anchor) - (node.level - 1)]
                base = ".".join(anchor + ([base] if base else []))
            for alias in node.names:
                name = alias.asname or alias.name
                full = f"{base}.{alias.name}"
                if full in model.modules:
                    bindings[name] = Binding("module", full)
                elif base in model.modules or base.split(".")[0] in model.packages:
                    bindings[name] = Binding("symbol", f"{base}:{alias.name}")
                else:
                    bindings[name] = Binding("external", base.split(".")[0])
    return bindings


def _module_binding(target: str, model: StaticModel) -> Binding:
    if target in model.modules or target in model.packages:
        return Binding("module", target)
    return Binding("external", target.split(".")[0])


class _Visitor:
    """Walks one module and records references, flag checks and external uses."""

    def __init__(self, model: StaticModel, module: str, rel: str, imports: dict[str, Binding]):
        self.model = model
        self.module = module
        self.rel = rel
        self.imports = imports
        self.module_level = (
            model.module_globals[module]
            | {
                f.qualname
                for f in model.functions.values()
                if f.module == module and "." not in f.qualname
            }
            | {c.split(":")[1] for c in model.classes if c.startswith(f"{module}:")}
        )

    def visit_module(self, tree: ast.Module) -> None:
        source = self.model.module_source(self.module)
        for node in tree.body:
            if isinstance(node, ast.Import | ast.ImportFrom):
                continue
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                self._walk(node.decorator_list, source, None, None, False)
                self._function(node, node.name, None)
            elif isinstance(node, ast.ClassDef):
                self._walk(node.decorator_list, source, None, None, False)
                self._class(node)
            elif _is_main_block(node):
                self._walk(node.body, source, None, flag=None, main_block=True)
            else:
                self._walk([node], source, None, flag=None, main_block=False)

    def _class(self, node: ast.ClassDef) -> None:
        source = self.model.module_source(self.module)
        self._walk(node.bases + node.keywords, source, None, None, False)
        for child in node.body:
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                self._walk(child.decorator_list, source, None, None, False)
                self._function(child, f"{node.name}.{child.name}", node.name)
            else:
                self._walk([child], source, None, None, False)

    def _function(self, node, qualname: str, class_name: str | None) -> None:
        source = f"{self.module}:{qualname}"
        scope = _Scope(qualname, class_name, {child.name for child in _direct_defs(node.body)})
        args = node.args
        signature = [
            *args.defaults,
            *args.kw_defaults,
            node.returns,
            *[a.annotation for a in args.args + args.kwonlyargs + args.posonlyargs],
        ]
        self._walk([n for n in signature if n is not None], source, scope, None, False)
        for child in node.body:
            self._walk([child], source, scope, None, False)

    def _walk(self, nodes, source: str, scope, flag, main_block: bool) -> None:
        for node in nodes:
            self._node(node, source, scope, flag, main_block)

    def _node(self, node: ast.AST, source: str, scope, flag, main_block: bool) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            # A nested def: its decorators run here; its body is its own source.
            self._walk(node.decorator_list, source, scope, flag, main_block)
            qualname = f"{scope.qualname}.<locals>.{node.name}" if scope else node.name
            self._function(node, qualname, None)
            return
        if isinstance(node, ast.ClassDef):
            return  # classes nested in functions are not inventoried
        if isinstance(node, ast.If | ast.IfExp) and (check := self._flag_check(node.test)):
            name, default, positive = check
            self.model.flag_checks.append(FlagCheck(name, default, source, self.rel, node.lineno))
            self._node(node.test, source, scope, flag, main_block)
            body = node.body if isinstance(node.body, list) else [node.body]
            orelse = node.orelse if isinstance(node.orelse, list) else [node.orelse]
            self._walk(body, source, scope, (name, positive), main_block)
            self._walk(orelse, source, scope, (name, not positive), main_block)
            return
        if isinstance(node, ast.Call):
            self._dynamic(node)
        if isinstance(node, ast.Name | ast.Attribute) and isinstance(node.ctx, ast.Load):
            resolved = self._resolve(node, scope)
            if resolved is not None:
                self._record(resolved, source, node.lineno, flag, main_block)
                if isinstance(node, ast.Attribute):
                    return  # the chain was resolved as a whole
        for child in ast.iter_child_nodes(node):
            self._node(child, source, scope, flag, main_block)

    def _record(self, binding: Binding, source: str, line: int, flag, main_block: bool) -> None:
        if binding.kind == "external":
            self.model.external_uses.append(ExternalUse(binding.target, source, self.rel, line))
        else:
            self.model.refs.append(Ref(source, binding.target, self.rel, line, flag, main_block))

    def _resolve(self, node: ast.expr, scope) -> Binding | None:
        chain: list[str] = []
        while isinstance(node, ast.Attribute):
            chain.insert(0, node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return None
        name = node.id
        if scope is not None:
            if name in scope.nested:
                return Binding("symbol", f"{self.module}:{scope.qualname}.<locals>.{name}")
            if name in ("self", "cls") and scope.class_name and chain:
                return Binding("symbol", f"{self.module}:{scope.class_name}.{chain[0]}")
        if name in self.module_level:
            binding = Binding("symbol", f"{self.module}:{name}")
        elif name in self.imports:
            binding = self.imports[name]
        else:
            return None
        for attr in chain:
            if binding.kind == "module":
                nested = f"{binding.target}.{attr}"
                if nested in self.model.modules:
                    binding = Binding("module", nested)
                else:
                    binding = Binding("symbol", f"{binding.target}:{attr}")
            elif binding.kind == "symbol" and binding.target in self.model.classes:
                binding = Binding("symbol", f"{binding.target}.{attr}")
                break
            else:
                break
        return binding

    def _flag_check(self, test: ast.expr) -> tuple[str, bool, bool] | None:
        positive = True
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            test, positive = test.operand, False
        if not isinstance(test, ast.Call) or not test.args:
            return None
        binding = self._resolve(test.func, None)
        if binding is None or binding.target != self.model.flag_check:
            return None
        first = test.args[0]
        if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
            return None
        default = False
        candidates = test.args[1:2] + [k.value for k in test.keywords if k.arg == "default"]
        if candidates and isinstance(candidates[0], ast.Constant):
            default = bool(candidates[0].value)
        return first.value, default, positive

    def _dynamic(self, node: ast.Call) -> None:
        func = node.func
        name = (
            func.id
            if isinstance(func, ast.Name)
            else (func.attr if isinstance(func, ast.Attribute) else None)
        )
        if name in DYNAMIC_CALLS:
            self.model.dynamic_modules.setdefault(self.module, []).append(node.lineno)


@dataclass(frozen=True)
class _Scope:
    qualname: str
    class_name: str | None
    nested: set[str]


def _is_main_block(node: ast.stmt) -> bool:
    if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
        return False
    test = node.test
    names = [test.left, *test.comparators]
    return any(isinstance(n, ast.Name) and n.id == "__name__" for n in names) and any(
        isinstance(n, ast.Constant) and n.value == "__main__" for n in names
    )


# -- routes ----------------------------------------------------------------------------------


def _routes(model: StaticModel, module: str, tree: ast.Module, rel: str) -> None:
    prefixes: dict[str, str] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and isinstance(node.targets[0], ast.Name)
        ):
            func = node.value.func
            ctor = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if ctor in ("APIRouter", "FastAPI"):
                prefix = next(
                    (
                        k.value.value
                        for k in node.value.keywords
                        if k.arg == "prefix" and isinstance(k.value, ast.Constant)
                    ),
                    "",
                )
                prefixes[node.targets[0].id] = prefix

    def visit(body: list[ast.stmt], qual_prefix: str) -> None:
        for node in body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                qualname = f"{qual_prefix}{node.name}"
                for decorator in node.decorator_list:
                    route = _route_decorator(decorator, prefixes)
                    if route:
                        method, path = route
                        model.routes.append(
                            Route(method, path, f"{module}:{qualname}", rel, node.lineno)
                        )
                visit(list(_direct_defs(node.body)), f"{qualname}.<locals>.")

    visit(tree.body, "")


def _route_decorator(node: ast.expr, prefixes: dict[str, str]) -> tuple[str, str] | None:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return None
    owner = node.func.value
    if node.func.attr not in HTTP_METHODS or not isinstance(owner, ast.Name):
        return None
    if owner.id not in prefixes or not node.args:
        return None
    path = node.args[0]
    if not (isinstance(path, ast.Constant) and isinstance(path.value, str)):
        return None
    return node.func.attr.upper(), prefixes[owner.id] + path.value


# -- entry points in config -----------------------------------------------------------------


def _config_entries(model: StaticModel, root: Path) -> None:
    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        scripts = tomllib.loads(pyproject.read_text()).get("project", {}).get("scripts", {})
        for name, target in scripts.items():
            model.entry_functions[target.strip()] = f"[project.scripts] {name}"
    seen: set[Path] = set()
    for pattern in CONFIG_GLOBS:
        for path in sorted(root.glob(pattern)):
            if path in seen or not path.is_file():
                continue
            seen.add(path)
            rel = path.relative_to(root).as_posix()
            text = path.read_text(errors="replace")
            model.config_text[rel] = text
            for match in re.finditer(r"python3?\s+-m\s+([\w.]+)", text):
                if match.group(1) in model.modules:
                    model.entry_modules.setdefault(match.group(1), f"`python -m` in {rel}")
            for match in re.finditer(r"\b([\w.]+):(\w+)\b", text):
                module, name = match.groups()
                if module in model.modules:
                    symbol = f"{module}:{name}"
                    if symbol in model.functions:
                        model.entry_functions.setdefault(symbol, f"named in {rel}")


def mentioned_in_config(model: StaticModel, word: str) -> list[str]:
    """Config files that mention ``word`` as a whole word."""
    pattern = re.compile(rf"(?<![\w.-]){re.escape(word)}(?![\w-])", re.IGNORECASE)
    return sorted(rel for rel, text in model.config_text.items() if pattern.search(text))


# -- references from tests --------------------------------------------------------------------


def collect_test_references(
    root: Path, model: StaticModel, project: Project
) -> tuple[dict[str, set[str]], dict]:
    """App symbols and routes referenced from the app's tests: never live usage, and
    removed together with the code. Tests of tooling are not app tests."""
    symbols: dict[str, set[str]] = {}
    routes: dict[tuple[str, str], set[str]] = {}
    route_patterns = [
        (r, re.compile("^" + re.sub(r"\\\{\w+\\\}", r"[^/]+", re.escape(r.path)) + r"(\?.*)?$"))
        for r in model.routes
    ]
    tool_tests = tuple(f"{t}/" for t in project.tool_tests)
    paths = sorted(
        {p for t in project.tests if (root / t).exists() for p in (root / t).rglob("*.py")}
    )
    for path in paths:
        rel = path.relative_to(root).as_posix()
        if rel.startswith(tool_tests):
            continue
        tree = ast.parse(path.read_text(), rel)
        imports = _imports(tree, module_name(path, root), model)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for binding in (imports.get(a.asname or a.name) for a in node.names):
                    if binding and binding.kind == "symbol":
                        symbols.setdefault(binding.target, set()).add(rel)
            elif isinstance(node, ast.Attribute):
                chain, base = [], node
                while isinstance(base, ast.Attribute):
                    chain.insert(0, base.attr)
                    base = base.value
                if isinstance(base, ast.Name) and base.id in imports:
                    binding = imports[base.id]
                    if binding.kind == "module" and chain:
                        symbols.setdefault(f"{binding.target}:{chain[0]}", set()).add(rel)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                for route, pattern in route_patterns:
                    if pattern.match(node.value):
                        routes.setdefault((route.method, route.path), set()).add(rel)
            elif isinstance(node, ast.JoinedStr):
                text = "".join(v.value if isinstance(v, ast.Constant) else "x" for v in node.values)
                for route, pattern in route_patterns:
                    if pattern.match(text):
                        routes.setdefault((route.method, route.path), set()).add(rel)
    return symbols, routes
