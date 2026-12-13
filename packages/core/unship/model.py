"""The language-neutral model every Analyzer returns.

An Analyzer turns one repository into a ``StaticModel``: what code exists, what refers to
what, which routes and flag checks there are, which dependencies are declared and what the
tests reference. The classifier works only on this model, so a new language is a new
Analyzer, not a change to the classifier.

Symbols are ``module:qualname`` strings. Module-level code is the source
``<module>:<module name>``.
"""

import re
from dataclasses import dataclass, field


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
    dependencies: list["Dependency"] = field(default_factory=list)
    test_symbols: dict[str, set[str]] = field(default_factory=dict)  # symbol -> test files
    test_routes: dict[tuple[str, str], set[str]] = field(default_factory=dict)  # route -> files
    packages: set[str] = field(default_factory=set)  # top-level packages analyzed
    flag_check: str | None = None  # ``module:function`` that reads a flag

    def module_source(self, module: str) -> str:
        return f"<module>:{module}"

    def functions_in(self, module: str) -> list[Function]:
        return [f for f in self.functions.values() if f.module == module]


@dataclass(frozen=True)
class Dependency:
    """A declared third-party dependency."""

    name: str  # normalized distribution name
    declared_as: str  # the name as written in the manifest
    imports: tuple[str, ...]  # top-level import names it provides
    file: str  # the manifest that declares it
    line: int
    required_by: tuple[str, ...] = ()  # packages that need it, from the lockfile


def mentioned_in_config(model: StaticModel, word: str) -> list[str]:
    """Config files that mention ``word`` as a whole word."""
    pattern = re.compile(rf"(?<![\w.-]){re.escape(word)}(?![\w-])", re.IGNORECASE)
    return sorted(rel for rel, text in model.config_text.items() if pattern.search(text))
