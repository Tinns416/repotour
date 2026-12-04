"""Walk a repository and decide what actually counts as source.

The hard part of reading a strange repo is not parsing; it is deciding what to
ignore. Half of a checkout is vendored code, build output, lock files and
generated stubs. If those leak into the analysis, every ranking becomes a
ranking of noise.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

# Directories that never contain hand-written source.
IGNORE_DIRS = {
    ".git", ".hg", ".svn", ".bzr",
    "__pycache__", ".venv", "venv", "env", ".env",
    "node_modules", "bower_components", "site-packages",
    "dist", "build", "target", "out", ".output",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox",
    ".idea", ".vscode", ".vs",
    ".next", ".nuxt", ".svelte-kit", ".gradle", ".cache",
    "coverage", "htmlcov", ".coverage",
    "vendor", "third_party", "third-party",
}

# Files that are generated or minified; parsing them wastes time and pollutes
# the graph with thousands of one-line symbols.
IGNORE_SUFFIXES = {
    ".min.js", ".min.css", ".map", ".lock", ".pyc", ".pyo", ".so", ".dylib",
    ".dll", ".exe", ".o", ".a", ".jar", ".class", ".wasm",
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp", ".bmp",
    ".pdf", ".zip", ".gz", ".tar", ".whl", ".egg",
    ".mp3", ".mp4", ".mov", ".avi", ".woff", ".woff2", ".ttf", ".eot",
}

LANG_BY_EXT = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".java": "java",
    ".kt": "kotlin",
    ".go": "go",
    ".rs": "rust",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".rb": "ruby",
    ".php": "php",
    ".cs": "csharp",
    ".swift": "swift",
    ".scala": "scala",
    ".sh": "shell",
    ".bash": "shell",
    ".sql": "sql",
    ".vue": "vue",
    ".svelte": "svelte",
}

# Documents that answer "how do I run this?". They are not source, but they are
# the first thing a newcomer needs, so they are tracked separately.
AUX_NAMES = {
    "readme.md", "readme.rst", "readme.txt", "readme",
    "makefile", "dockerfile", "docker-compose.yml", "docker-compose.yaml",
    "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt",
    "package.json", "go.mod", "cargo.toml", "pom.xml", "build.gradle",
    "tox.ini", "noxfile.py", ".editorconfig",
}

TEST_MARKERS = ("test_", "_test.", "/tests/", "/test/", "\\tests\\", "\\test\\",
                "conftest.py", ".test.", ".spec.")

# Built once: `str.endswith` needs a tuple, and rebuilding it per file shows up
# on large trees.
IGNORE_SUFFIX_TUPLE = tuple(IGNORE_SUFFIXES)

# Cap on a single source file. Anything past this is generated, vendored or a
# data blob that happens to end in `.py`; parsing it costs seconds and teaches
# nothing.
MAX_FILE_BYTES = 2 * 1024 * 1024

# Some projects keep hundreds of fake .py files as formatter/parser fixtures.
# They are data, not code, and they drown every ranking.
IGNORE_PATH_PARTS = (
    "/tests/data/", "/test/data/", "/tests/data_",
    "/testdata/", "/test_data/", "/fixtures/", "/__snapshots__/",
    "/snapshots/", "/golden/", "/test_cases/", "/testcases/",
)


@dataclass(frozen=True)
class SourceFile:
    rel: str          # posix-style path relative to the repo root
    abs: Path
    lang: str
    lines: int
    size: int
    is_test: bool
    is_entry_hint: bool = False   # __main__.py, main.py, cli.py, index.js ...


@dataclass
class Repo:
    root: Path
    files: list[SourceFile] = field(default_factory=list)
    aux: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    manifests: dict[str, dict] = field(default_factory=dict)

    @property
    def total_lines(self) -> int:
        return sum(f.lines for f in self.files)

    def by_lang(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for f in self.files:
            out[f.lang] = out.get(f.lang, 0) + 1
        return dict(sorted(out.items(), key=lambda kv: -kv[1]))

    def main_lang(self) -> str | None:
        langs = self.by_lang()
        return next(iter(langs), None)


def _is_test(rel: str) -> bool:
    low = "/" + rel.lower().lstrip("/")
    return any(m in low for m in TEST_MARKERS)


def _entry_hint(rel: str) -> bool:
    name = Path(rel).name.lower()
    return name in {
        "__main__.py", "main.py", "cli.py", "app.py", "server.py",
        "index.js", "index.ts", "main.go", "main.rs", "manage.py",
        "wsgi.py", "asgi.py",
    }


def _count_lines(path: Path) -> int:
    try:
        with path.open("rb") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0


def scan(root: str | Path, *, max_files: int = 20000) -> Repo:
    root = Path(root).resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"{root} is not a directory")

    repo = Repo(root=root)
    truncated = False

    for dirpath, dirnames, filenames in os.walk(root):
        if truncated:
            break
        # Mutating dirnames in place is the only cheap way to prune os.walk.
        keep = []
        for d in dirnames:
            if d.lower() in IGNORE_DIRS or d.startswith(".venv"):
                repo.skipped.append(os.path.relpath(os.path.join(dirpath, d), root))
            else:
                keep.append(d)
        dirnames[:] = sorted(keep)

        for name in sorted(filenames):
            abs_path = Path(dirpath) / name
            rel = abs_path.relative_to(root).as_posix()
            low = name.lower()

            if low in AUX_NAMES or rel.startswith(".github/workflows/"):
                repo.aux.append(rel)
                continue

            ext = abs_path.suffix.lower()
            if ext in IGNORE_SUFFIXES or low.endswith(IGNORE_SUFFIX_TUPLE):
                continue
            lang = LANG_BY_EXT.get(ext)
            if lang is None:
                continue
            if any(part in "/" + rel for part in IGNORE_PATH_PARTS):
                continue

            if len(repo.files) >= max_files:
                truncated = True
                break

            try:
                size = abs_path.stat().st_size
            except OSError:
                continue
            if size > MAX_FILE_BYTES:
                repo.skipped.append(f"{rel} ({size // 1024} KiB, over the size cap)")
                continue

            repo.files.append(
                SourceFile(
                    rel=rel,
                    abs=abs_path,
                    lang=lang,
                    lines=_count_lines(abs_path),
                    size=size,
                    is_test=_is_test(rel),
                    is_entry_hint=_entry_hint(rel),
                )
            )

    for rel in repo.aux:
        if rel.endswith("package.json"):
            try:
                repo.manifests["npm"] = json.loads((root / rel).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        elif rel.endswith("pyproject.toml"):
            try:
                repo.manifests["pyproject"] = {"raw": (root / rel).read_text(encoding="utf-8")}
            except OSError:
                pass

    repo.files.sort(key=lambda f: f.rel)
    return repo
