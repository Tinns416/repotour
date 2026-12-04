from __future__ import annotations

import pytest

from repotour.cli import analyze


@pytest.fixture()
def mini_repo(tmp_path):
    """A tiny package with every shape the analyser must tell apart:

    - a package `__init__` that re-exports (must not become a fake hub)
    - a core module that is called from two places
    - a cli module that is the entry point
    - a helper module everything imports (must not outrank the core)
    - a test that imports the package
    """
    pkg = tmp_path / "pkg"
    pkg.mkdir()

    (pkg / "__init__.py").write_text(
        "from .core import run\n\n__all__ = ['run']\n", encoding="utf-8"
    )
    (pkg / "util.py").write_text(
        "def now():\n    return 1\n\n\ndef fmt(x):\n    return str(x)\n", encoding="utf-8"
    )
    (pkg / "core.py").write_text(
        "from .util import now\n\n\n"
        "class Report:\n"
        "    def __init__(self, n):\n        self.n = n\n\n"
        "    def kept(self):\n        return self.n\n\n"
        "    def twice(self):\n        return self.kept() + self.kept()\n\n\n"
        "def render_html(r):\n    return '<b>%s</b>' % r.n\n\n\n"
        "def run(rows):\n    t = now()\n    out = []\n    for r in rows:\n        out.append(render_html(r))\n    return out\n",
        encoding="utf-8",
    )
    (pkg / "cli.py").write_text(
        "from .core import run\nfrom .util import fmt\n\n\n"
        "def main():\n    return fmt(run([]))\n\n\n"
        "if __name__ == '__main__':\n    main()\n",
        encoding="utf-8",
    )
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_core.py").write_text(
        "from pkg.core import run\n\n\ndef test_run():\n    assert run([]) == []\n",
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture()
def analysed(mini_repo):
    return analyze(mini_repo)
