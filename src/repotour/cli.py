"""Command line entry point.

    repotour .                      # full tour, Markdown to stdout
    repotour . --ask 登录 --ask 缓存  # add "where do I change this" sections
    repotour . --json -o graph.json  # machine-readable
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .graph import RepoGraph, build
from .pyast import ParsedModule, parse_module, resolve_calls
from .render import render, render_json
from .scan import Repo, scan


def analyze(root: str | Path) -> tuple[Repo, dict[str, ParsedModule], RepoGraph]:
    repo = scan(root)
    modules: dict[str, ParsedModule] = {}
    for f in repo.files:
        if f.lang == "python":
            modules[f.rel] = parse_module(
                f.abs, f.rel, is_package=f.rel.endswith("__init__.py")
            )
    calls = resolve_calls(modules)
    return repo, modules, build(repo, modules, calls)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="repotour",
        description="Read an unfamiliar repository the way a senior engineer does.",
    )
    p.add_argument("path", nargs="?", default=".", help="repository root (default: .)")
    p.add_argument(
        "-a", "--ask", action="append", default=[], metavar="FEATURE",
        help="add a 'where do I change this' section; repeatable; Chinese is accepted",
    )
    p.add_argument("--json", action="store_true", help="emit JSON instead of Markdown")
    p.add_argument("-o", "--output", metavar="FILE", help="write to FILE instead of stdout")
    p.add_argument("--top", type=int, default=5, help="how many files to rank (default: 5)")
    p.add_argument("--stats", action="store_true", help="print only the headline numbers")
    p.add_argument("--version", action="version", version=f"repotour {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (ValueError, OSError):
            pass

    root = Path(args.path)
    if not root.exists():
        print(f"repotour: {root} does not exist", file=sys.stderr)
        return 2
    if not root.is_dir():
        print(f"repotour: {root} is not a directory", file=sys.stderr)
        return 2

    repo, modules, graph = analyze(root)

    if not repo.files:
        print(f"repotour: no source files found under {root}", file=sys.stderr)
        return 1

    if args.stats:
        langs = ", ".join(f"{k}={v}" for k, v in repo.by_lang().items())
        text = (
            f"files={len(repo.files)} lines={repo.total_lines} langs=[{langs}]\n"
            f"edges={len(graph.edges)} entries={len(graph.entries)} "
            f"resolved={graph.resolved_ratio * 100:.1f}%\n"
        )
    elif args.json:
        text = render_json(repo, graph, modules)
    else:
        text = render(repo, graph, modules, queries=args.ask, top=max(1, args.top))

    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"repotour: wrote {args.output}", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
