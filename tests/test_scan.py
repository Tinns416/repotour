from __future__ import annotations

from repotour.scan import scan


def test_ignores_vendored_and_generated_dirs(tmp_path):
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "index.js").write_text("x", encoding="utf-8")
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "x.py").write_text("x", encoding="utf-8")
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")

    repo = scan(tmp_path)
    assert [f.rel for f in repo.files] == ["app.py"]
    assert any("node_modules" in s for s in repo.skipped)


def test_language_and_test_detection(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("x=1\n", encoding="utf-8")
    (tmp_path / "src" / "view.ts").write_text("let x=1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_main.py").write_text("x=1\n", encoding="utf-8")

    repo = scan(tmp_path)
    by_rel = {f.rel: f for f in repo.files}
    assert by_rel["src/main.py"].lang == "python"
    assert by_rel["src/view.ts"].lang == "typescript"
    assert by_rel["tests/test_main.py"].is_test is True
    assert by_rel["src/main.py"].is_test is False


def test_manifests_and_aux_are_collected(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\n\n[project.scripts]\nx = "pkg.cli:main"\n',
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text("# hi\n", encoding="utf-8")
    repo = scan(tmp_path)
    assert "pyproject.toml" in repo.aux
    assert "raw" in repo.manifests["pyproject"]


def test_line_counting(tmp_path):
    p = tmp_path / "a.py"
    p.write_text("a\nb\nc\n", encoding="utf-8")
    repo = scan(tmp_path)
    assert repo.files[0].lines == 3
