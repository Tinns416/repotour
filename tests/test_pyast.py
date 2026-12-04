from __future__ import annotations

from repotour.pyast import module_name, parse_module, resolve_calls


def _pkg(root, files: dict[str, str]) -> dict:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return {
        rel: parse_module(root / rel, rel, is_package=rel.endswith("__init__.py"))
        for rel in files
    }


def test_module_name_strips_src_layout_and_init():
    assert module_name("src/pkg/mod.py") == "pkg.mod"
    assert module_name("src/pkg/__init__.py") == "pkg"
    assert module_name("pkg/sub/mod.py") == "pkg.sub.mod"


def test_symbols_and_kinds(mini_repo):
    mod = parse_module(mini_repo / "pkg" / "core.py", "pkg/core.py")
    assert mod.symbols["Report"].kind == "class"
    assert mod.symbols["Report.kept"].kind == "method"
    assert mod.symbols["run"].kind == "function"
    assert mod.symbols["run"].lineno > 0
    assert mod.symbols["run"].end_lineno >= mod.symbols["run"].lineno


def test_cross_module_call_is_resolved(analysed):
    _repo, modules, _graph = analysed
    calls = resolve_calls(modules)
    hits = [c for c in calls if c.text == "run" and c.caller_rel == "pkg/cli.py"]
    assert hits, "cli.py calls run() but no call site was recorded"
    assert hits[0].callee_rel == "pkg/core.py"
    assert hits[0].callee == "run"
    assert hits[0].kind == "cross_module"


def test_reexport_is_chased_to_the_real_definition(analysed):
    """`from .core import run` in __init__ must not make __init__ the target."""
    _repo, modules, _graph = analysed
    run_calls = [c for c in resolve_calls(modules) if c.text == "run"]
    assert run_calls
    for c in run_calls:
        assert c.callee_rel != "pkg/__init__.py", (
            "re-export was not chased; __init__ would become a fake hub"
        )


def test_self_method_call_is_resolved(analysed):
    _repo, modules, _graph = analysed
    self_calls = [c for c in resolve_calls(modules) if c.kind == "self_method"]
    assert self_calls, "self.kept() inside core.py should resolve"
    assert all(c.callee == "Report.kept" for c in self_calls)


def test_external_and_dyn_get_their_own_buckets(analysed):
    _repo, modules, _graph = analysed
    calls = resolve_calls(modules)
    kinds = {c.kind for c in calls}
    # `out.append(...)` is dynamic dispatch on a local, not a parse failure
    assert "dyn" in kinds
    # builtins and stdlib imports must not be counted as "we could not work it out"
    assert "builtin" in kinds or "external" in kinds


def test_parse_error_is_recorded_not_raised(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("def broken(:\n", encoding="utf-8")
    mod = parse_module(bad, "bad.py")
    assert mod.parse_error
    assert mod.symbols == {}


def test_main_guard_is_detected(mini_repo):
    mod = parse_module(mini_repo / "pkg" / "cli.py", "pkg/cli.py", is_package=False)
    assert mod.has_main_guard is True


def test_plain_import_binds_the_root_name_only(tmp_path):
    """`import pkg.b` binds `pkg`, not `pkg.b`.

    Storing the dotted path as the target and then appending the attribute chain
    doubles the middle: `pkg.b.helper()` resolves to `b.helper` instead of
    `helper`. The file edge stays right, so only symbol-level answers break —
    which is exactly the kind of bug that survives a smoke test.
    """
    mods = _pkg(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/b.py": "def helper():\n    return 1\n",
        "pkg/a.py": "import pkg.b\n\n\ndef use():\n    return pkg.b.helper()\n",
    })
    calls = [c for c in resolve_calls(mods) if c.text == "pkg.b.helper"]
    assert len(calls) == 1
    assert calls[0].callee_rel == "pkg/b.py"
    assert calls[0].callee == "helper", f"module path was doubled: {calls[0].callee}"
    assert calls[0].kind == "cross_module"


def test_aliased_import_keeps_the_full_target(tmp_path):
    """`import pkg.b as pb` → `pb.helper()` is `pkg.b.helper`, so the alias does
    mean the whole dotted path."""
    mods = _pkg(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/b.py": "def helper():\n    return 1\n",
        "pkg/a.py": "import pkg.b as pb\n\n\ndef use():\n    return pb.helper()\n",
    })
    calls = [c for c in resolve_calls(mods) if c.text == "pb.helper"]
    assert calls[0].callee_rel == "pkg/b.py"
    assert calls[0].callee == "helper"


def test_from_import_of_a_module_then_attribute(tmp_path):
    """`from pkg import b` → `b.helper()` must also land on the symbol."""
    mods = _pkg(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/b.py": "def helper():\n    return 1\n",
        "pkg/a.py": "from pkg import b\n\n\ndef use():\n    return b.helper()\n",
    })
    calls = [c for c in resolve_calls(mods) if c.text == "b.helper"]
    assert calls[0].callee_rel == "pkg/b.py"
    assert calls[0].callee == "helper"
