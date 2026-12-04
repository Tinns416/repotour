from __future__ import annotations

from repotour.cli import main
from repotour.scan import MAX_FILE_BYTES, scan


def _sections(out: str) -> dict[str, str]:
    parts = out.split("\n## ")
    return {"## " + p.split("\n", 1)[0]: p for p in parts[1:]}


def _numbered(section: str) -> list[str]:
    return [
        line for line in section.splitlines()
        if line[:1].isdigit() and line[1:3] == ". "
    ]


def test_top_flag_actually_changes_the_output(mini_repo, capsys):
    """`--top` used to be parsed and then ignored: the reading list was hard-wired
    to five. A flag that silently does nothing is worse than no flag."""
    assert main([str(mini_repo), "--top", "2"]) == 0
    out = capsys.readouterr().out
    section = _sections(out)["## Read this first"]
    assert len(_numbered(section)) == 2

    assert main([str(mini_repo), "--top", "4"]) == 0
    out = capsys.readouterr().out
    section = _sections(out)["## Read this first"]
    assert len(_numbered(section)) == 4


def test_top_also_limits_the_answer_per_query(mini_repo, capsys):
    assert main([str(mini_repo), "--top", "1", "--ask", "render html"]) == 0
    out = capsys.readouterr().out
    section = _sections(out)["## Where to change what"]
    assert len(_numbered(section)) == 1


def test_stats_mode_is_the_headline_numbers_only(mini_repo, capsys):
    assert main([str(mini_repo), "--stats"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("files=")
    assert "## " not in out


def test_json_mode_is_parseable(mini_repo, capsys):
    import json

    assert main([str(mini_repo), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["files"] >= 4
    assert payload["files_ranked"]
    assert all("file" in row for row in payload["files_ranked"])


def test_missing_path_exits_nonzero(tmp_path, capsys):
    assert main([str(tmp_path / "nope")]) == 2
    assert "does not exist" in capsys.readouterr().err


def test_oversized_file_is_skipped_not_parsed(tmp_path):
    """A 3 MiB `.py` is a data blob. Parsing it wastes seconds and adds thousands
    of meaningless symbols."""
    small = tmp_path / "small.py"
    small.write_text("x = 1\n", encoding="utf-8")
    big = tmp_path / "generated.py"
    big.write_bytes(b"y = 2\n" * (MAX_FILE_BYTES // 6 + 2000))

    repo = scan(tmp_path)
    names = {f.rel for f in repo.files}
    assert "small.py" in names
    assert "generated.py" not in names
    assert any("generated.py" in s for s in repo.skipped)


def test_file_cap_stops_the_walk(tmp_path):
    for i in range(6):
        (tmp_path / f"m{i}.py").write_text("z = 1\n", encoding="utf-8")
    repo = scan(tmp_path, max_files=3)
    assert len(repo.files) == 3
