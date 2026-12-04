"""Turn Python source into a symbol table plus a resolved call graph.

The whole point of this module is the word *resolved*. Counting how often the
identifier `run_funnel` appears is trivial and useless. Knowing that the call at
`cli.py:88` lands on `dataclinic.funnel.run_funnel`, and that nothing else in the
repo calls it, is what lets a stranger navigate.

Resolution rules, in order:
  1. `name(...)` where `name` is imported   -> follow the import binding
  2. `name(...)` where `name` is defined here -> this module's symbol
  3. `self.x(...)` / `cls.x(...)`            -> a method of the enclosing class
  4. `pkg.thing(...)` where `pkg` is imported -> module attribute
  5. otherwise                                -> builtin or unresolved

Anything we cannot prove stays unresolved. Guessing here would poison every
downstream ranking, which is exactly the failure mode of "ask the LLM to
summarise the repo".
"""

from __future__ import annotations

import ast
import builtins
import warnings
from dataclasses import dataclass, field
from pathlib import Path

BUILTIN_NAMES = set(dir(builtins)) | {
    "self", "cls", "super", "True", "False", "None",
}

# Decorators that mean "this function is reachable from outside the process".
ENTRY_DECORATORS = {
    "app.get", "app.post", "app.put", "app.delete", "app.patch", "app.route",
    "router.get", "router.post", "router.put", "router.delete", "router.patch",
    "bp.route", "click.command", "click.group", "command", "group",
    "task", "shared_task", "celery.task", "fixture", "pytest.fixture",
    "on_event", "middleware",
}


@dataclass
class Symbol:
    qualname: str
    kind: str                 # "class" | "function" | "method"
    lineno: int
    end_lineno: int
    decorators: list[str] = field(default_factory=list)
    is_async: bool = False
    is_private: bool = False
    is_entry: bool = False
    doc: str = ""


@dataclass
class ImportBinding:
    local: str
    target: str               # dotted target, may be a module or a symbol
    lineno: int


@dataclass
class CallSite:
    caller: str               # qualname of the enclosing function, or "<module>"
    text: str                 # exactly what is written in the source
    lineno: int
    enclosing_class: str | None = None


@dataclass
class ParsedModule:
    rel: str
    module: str
    is_package: bool = False
    symbols: dict[str, Symbol] = field(default_factory=dict)
    imports: dict[str, ImportBinding] = field(default_factory=dict)
    # Names this module re-exports (`from .core import run` in __init__.py).
    # Without chasing these, every package `__init__` becomes a fake hub that
    # absorbs all the call edges and outranks the real implementation.
    reexports: dict[str, str] = field(default_factory=dict)
    calls: list[CallSite] = field(default_factory=list)
    has_main_guard: bool = False
    parse_error: str | None = None

    def class_methods(self, cls: str) -> dict[str, Symbol]:
        prefix = cls + "."
        return {
            k: v for k, v in self.symbols.items()
            if k.startswith(prefix) and v.kind == "method"
        }


def module_name(rel: str, *, src_layout: bool = True) -> str:
    """`src/pkg/mod.py` -> `pkg.mod`; `pkg/__init__.py` -> `pkg`."""
    parts = rel.replace("\\", "/")[: -len(".py")].split("/")
    if src_layout and len(parts) > 1 and parts[0] in {"src", "lib"}:
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(p for p in parts if p)


def _dotted(node: ast.AST) -> str | None:
    """Flatten `a.b.c` into "a.b.c"; give up on anything computed."""
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def _decorator_name(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    return _dotted(node) or ""


def _relative_base(module: str, is_package: bool, level: int) -> list[str]:
    base = module.split(".") if module else []
    if not is_package:
        base = base[:-1]
    # level=1 means "the package this module lives in"
    for _ in range(max(0, level - 1)):
        if base:
            base.pop()
    return base


class _Collector(ast.NodeVisitor):
    def __init__(self, parsed: ParsedModule) -> None:
        self.p = parsed
        self.scope: list[str] = []
        self.class_stack: list[str] = []

    # -- declarations ---------------------------------------------------
    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        q = ".".join(self.scope + [node.name])
        self.p.symbols[q] = Symbol(
            qualname=q, kind="class", lineno=node.lineno,
            end_lineno=getattr(node, "end_lineno", node.lineno) or node.lineno,
            decorators=[_decorator_name(d) for d in node.decorator_list],
            doc=(ast.get_docstring(node) or "").strip().split("\n")[0][:120],
        )
        self.scope.append(node.name)
        self.class_stack.append(node.name)
        self.generic_visit(node)
        self.class_stack.pop()
        self.scope.pop()

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        q = ".".join(self.scope + [node.name])
        decos = [_decorator_name(d) for d in node.decorator_list]
        kind = "method" if self.class_stack else "function"
        is_entry = (
            node.name == "main"
            or any(d in ENTRY_DECORATORS for d in decos)
        )
        self.p.symbols[q] = Symbol(
            qualname=q, kind=kind, lineno=node.lineno,
            end_lineno=getattr(node, "end_lineno", node.lineno) or node.lineno,
            decorators=decos,
            is_async=isinstance(node, ast.AsyncFunctionDef),
            is_private=node.name.startswith("_") and not node.name.startswith("__"),
            is_entry=is_entry,
            doc=(ast.get_docstring(node) or "").strip().split("\n")[0][:120],
        )
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._function(node)

    # -- imports --------------------------------------------------------
    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            # `import a.b.c` (no `as`) binds only the name `a`. Storing the full
            # dotted path as the target and then appending the remaining
            # attribute chain doubles the middle: `a.b.c.f()` would become
            # `a.b.c.b.c.f`. With `as`, the alias really does mean the full path.
            local = alias.asname or alias.name.split(".")[0]
            target = alias.name if alias.asname else local
            self.p.imports[local] = ImportBinding(local, target, node.lineno)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level:
            base_parts = _relative_base(self.p.module, self.p.is_package, node.level)
            if node.module:
                base_parts += node.module.split(".")
            base = ".".join(base_parts)
        else:
            base = node.module or ""
        for alias in node.names:
            if alias.name == "*":
                continue
            local = alias.asname or alias.name
            target = f"{base}.{alias.name}" if base else alias.name
            self.p.imports[local] = ImportBinding(local, target, node.lineno)
            # Remember it as a candidate re-export. Whether it really is one is
            # decided later, once every module's symbol table is known.
            self.p.reexports[local] = target

    # -- module-level constants ------------------------------------------
    # People do not only edit functions. "Change the word list", "change the
    # ignored directories" are edits to module-level tables, and a symbol table
    # that skips them will answer "nothing matched" to a question that has an
    # exact answer sitting in the file.
    def _record_assignment(self, targets: list[ast.expr], value: ast.expr | None,
                           lineno: int, end_lineno: int) -> None:
        if self.scope:
            return
        doc = ""
        if isinstance(value, ast.Dict):
            bits = []
            for k, v in zip(value.keys, value.values):
                if isinstance(k, ast.Constant) and isinstance(v, ast.Constant):
                    bits.append(f"{k.value} {v.value}")
                if len(" ".join(bits)) > 1500:
                    break
            doc = " ".join(bits)[:1500]
        elif isinstance(value, (ast.Set, ast.List, ast.Tuple)):
            items = [
                str(e.value) for e in value.elts
                if isinstance(e, ast.Constant)
            ]
            doc = " ".join(items)[:800]
        for t in targets:
            if not isinstance(t, ast.Name):
                continue
            self.p.symbols[t.id] = Symbol(
                qualname=t.id, kind="variable", lineno=lineno,
                end_lineno=end_lineno, doc=doc,
            )

    def visit_Assign(self, node: ast.Assign) -> None:
        self._record_assignment(
            list(node.targets), node.value, node.lineno,
            getattr(node, "end_lineno", node.lineno) or node.lineno,
        )
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._record_assignment(
            [node.target], node.value, node.lineno,
            getattr(node, "end_lineno", node.lineno) or node.lineno,
        )
        self.generic_visit(node)

    # -- calls ----------------------------------------------------------
    def visit_If(self, node: ast.If) -> None:
        test = node.test
        if (
            isinstance(test, ast.Compare)
            and isinstance(test.left, ast.Name)
            and test.left.id == "__name__"
        ):
            self.p.has_main_guard = True
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        text = _dotted(node.func)
        if text:
            caller = ".".join(self.scope) or "<module>"
            self.p.calls.append(
                CallSite(
                    caller=caller,
                    text=text,
                    lineno=node.lineno,
                    enclosing_class=self.class_stack[-1] if self.class_stack else None,
                )
            )
        self.generic_visit(node)


def parse_module(path: Path, rel: str, *, is_package: bool = False) -> ParsedModule:
    parsed = ParsedModule(rel=rel, module=module_name(rel), is_package=is_package)
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        parsed.parse_error = str(exc)
        return parsed
    try:
        with warnings.catch_warnings():
            # Parsing other people's source is exactly the situation where a
            # SyntaxWarning is noise, not news.
            warnings.simplefilter("ignore")
            tree = ast.parse(source, filename=rel)
    except SyntaxError as exc:
        parsed.parse_error = f"line {exc.lineno}: {exc.msg}"
        return parsed
    _Collector(parsed).visit(tree)
    return parsed


@dataclass(frozen=True)
class ResolvedCall:
    caller_rel: str
    caller: str
    callee_rel: str | None
    callee: str | None
    text: str
    lineno: int
    kind: str        # local | cross_module | self_method | builtin | unknown


def _lookup_module(dotted: str, by_module: dict[str, ParsedModule]) -> str | None:
    """Find the longest module prefix of `dotted` that exists in the repo."""
    parts = dotted.split(".")
    for i in range(len(parts), 0, -1):
        m = by_module.get(".".join(parts[:i]))
        if m is not None:
            return m.rel
    return None


def _resolve_one(
    site: CallSite,
    mod: ParsedModule,
    modules: dict[str, ParsedModule],
    by_module: dict[str, ParsedModule],
) -> tuple[str | None, str | None, str]:
    """Return (callee_rel, callee_qualname, kind)."""
    parts = site.text.split(".")
    head, rest = parts[0], parts[1:]

    # 1. imported name, possibly followed by attribute access
    if head in mod.imports:
        target = mod.imports[head].target
        dotted = ".".join([target] + rest)
        rel = _lookup_module(dotted, by_module)
        if rel is not None:
            m = modules[rel]
            # strip the module prefix if the target is a symbol in that module
            sym = dotted[len(m.module) + 1:] if dotted.startswith(m.module + ".") else ""
            return rel, (sym or "<module>"), "cross_module"
        # Imported from somewhere outside the repo (stdlib or a dependency).
        return None, None, "external"

    # 2. same-file symbol
    if site.text in mod.symbols:
        return mod.rel, site.text, "local"

    # 3. self.x / cls.x
    if head in {"self", "cls"} and rest and site.enclosing_class:
        candidate = f"{site.enclosing_class}.{rest[0]}"
        if candidate in mod.symbols:
            return mod.rel, candidate, "self_method"

    # 4. ClassName.method
    if head in mod.symbols and mod.symbols[head].kind == "class" and rest:
        candidate = f"{head}.{rest[0]}"
        if candidate in mod.symbols:
            return mod.rel, candidate, "local"

    if site.text in BUILTIN_NAMES:
        return None, None, "builtin"

    # `obj.method()` where `obj` is a local variable. Python offers no static
    # type here, so this is a limit of the language rather than a failure of
    # the tool and it gets its own bucket.
    if len(parts) > 1:
        return None, None, "dyn"

    return None, None, "unknown"


def _chase_reexport(
    rel: str,
    qual: str | None,
    modules: dict[str, ParsedModule],
    by_module: dict[str, ParsedModule],
    seen: set[tuple[str, str]] | None = None,
) -> tuple[str, str | None]:
    """Follow `__init__.py` re-exports to the module that really defines it."""
    if qual is None or qual == "<module>":
        return rel, qual
    seen = seen if seen is not None else set()
    if (rel, qual) in seen:
        return rel, qual
    seen.add((rel, qual))

    mod = modules.get(rel)
    if mod is None:
        return rel, qual
    if qual in mod.symbols:
        return rel, qual
    head, _, tail = qual.partition(".")
    target = mod.reexports.get(head)
    if target is None:
        return rel, qual

    t_rel = _lookup_module(target, by_module)
    if t_rel is None:
        return rel, qual
    t_mod = modules[t_rel]
    if target == t_mod.module:
        return t_rel, tail or None
    sym = target[len(t_mod.module) + 1:] if target.startswith(t_mod.module + ".") else ""
    if sym and sym in t_mod.symbols:
        return t_rel, sym
    return _chase_reexport(t_rel, sym or None, modules, by_module, seen) if sym else (t_rel, None)


def resolve_calls(modules: dict[str, ParsedModule]) -> list[ResolvedCall]:
    by_module = {m.module: m for m in modules.values()}
    out: list[ResolvedCall] = []
    for rel, mod in modules.items():
        for site in mod.calls:
            callee_rel, callee, kind = _resolve_one(site, mod, modules, by_module)
            if callee_rel and kind in {"cross_module", "local"}:
                new_rel, new_callee = _chase_reexport(
                    callee_rel, callee, modules, by_module
                )
                if (new_rel, new_callee) != (callee_rel, callee):
                    callee_rel, callee = new_rel, new_callee
            out.append(
                ResolvedCall(
                    caller_rel=rel, caller=site.caller,
                    callee_rel=callee_rel, callee=callee,
                    text=site.text, lineno=site.lineno, kind=kind,
                )
            )
    return out
