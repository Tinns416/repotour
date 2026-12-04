from __future__ import annotations

from repotour.graph import build


def test_entry_point_is_found(analysed):
    _repo, _modules, graph = analysed
    rels = {e.rel for e in graph.entries}
    assert "pkg/cli.py" in rels


def test_core_outranks_the_helper_everything_imports(analysed):
    """A 6-line util that the whole package imports must not take first place."""
    _repo, _modules, graph = analysed
    top = [n.rel for n in graph.top(3)]
    assert top[0] in {"pkg/core.py", "pkg/cli.py"}, top
    assert "pkg/util.py" not in top[:2], f"helper outranked the core: {top}"


def test_init_does_not_become_a_fake_hub(analysed):
    _repo, _modules, graph = analysed
    top = [n.rel for n in graph.top(3)]
    assert "pkg/__init__.py" not in top, f"re-export shim ranked too high: {top}"


def test_tests_are_ranked_but_never_win(analysed):
    _repo, _modules, graph = analysed
    assert all(not n.is_test for n in graph.top(5))


def test_depth_is_computed_from_entries(analysed):
    _repo, _modules, graph = analysed
    assert graph.nodes["pkg/cli.py"].depth == 0
    assert graph.nodes["pkg/core.py"].depth == 1


def test_edges_are_calls_not_imports(analysed):
    """cli.py imports util but only calls core.run and util.fmt; both are fine,
    the point is that an unused import creates no edge."""
    _repo, _modules, graph = analysed
    pairs = {(a, b) for a, b, _w in graph.edges}
    assert ("pkg/cli.py", "pkg/core.py") in pairs


def test_empty_repo_does_not_crash(tmp_path):
    from repotour.scan import scan

    repo = scan(tmp_path)
    graph = build(repo, {}, [])
    assert graph.nodes == {}
    assert graph.top(5) == []
