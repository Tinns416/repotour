from __future__ import annotations

from repotour.locate import expand_query, locate, tokens
from repotour.render import render


def test_tokens_split_camel_and_snake():
    assert tokens("parseConfigFile") == {"parse", "config", "file"}
    assert tokens("parse_config_file") == {"parse", "config", "file"}
    assert tokens("HTTPServer") >= {"http", "server"}


def test_chinese_terms_expand():
    got = expand_query("导出报告")
    assert "export" in got
    assert "report" in got


def test_chinese_query_finds_the_renderer(analysed):
    _repo, modules, graph = analysed
    hits = locate("导出报告", modules, graph)
    assert hits, "no hit for a query that clearly names an existing function"
    assert hits[0].rel == "pkg/core.py"
    assert any(qual == "render_html" for qual, _ln, _why, _s in hits[0].symbols)


def test_one_strong_match_beats_several_weak_ones(analysed):
    """`Report` (a data class) must not outrank `render_html` in the same file
    just because the file contains more matching words."""
    _repo, modules, graph = analysed
    hits = locate("render html", modules, graph)
    assert hits[0].rel == "pkg/core.py"
    quals = [q for q, _l, _w, _s in hits[0].symbols]
    assert quals[0] == "render_html", quals


def test_direct_hits_rank_above_neighbours(analysed):
    _repo, modules, graph = analysed
    hits = locate("render", modules, graph)
    assert hits[0].direct is True


def test_unknown_query_returns_empty(analysed):
    _repo, modules, graph = analysed
    assert locate("zzz_no_such_thing_zzz", modules, graph) == []


def test_render_contains_the_sections_a_newcomer_needs(analysed):
    repo, modules, graph = analysed
    text = render(repo, graph, modules, queries=["导出报告"])
    assert "# Tour:" in text
    assert "## Read this first" in text
    assert "## How to run it" in text
    assert "## The spine" in text
    assert "where to change what".lower() in text.lower()
    assert "render_html" in text


def test_render_keeps_tests_out_of_the_way(analysed):
    repo, modules, graph = analysed
    text = render(repo, graph, modules, queries=["render"])
    body = text.split("### render")[1]
    head = body.split("_Tests that cover")[0]
    assert "tests/test_core.py" not in head
