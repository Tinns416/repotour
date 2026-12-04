"""Render a tour as one self-contained Markdown document.

Facts first, prose last. Every claim in the output is traceable to a symbol, a
line number or a call count, because the whole value of this tool is that you
can check it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .graph import RepoGraph
from .locate import Hit, locate
from .pyast import ParsedModule
from .scan import Repo


def _short(rel: str, keep: int = 2) -> str:
    parts = rel.split("/")
    return rel if len(parts) <= keep else "/".join(parts[-keep:])


def _fmt_int(n: int) -> str:
    return f"{n:,}"


def _lines(n: int) -> str:
    return f"{_fmt_int(n)} line" if n == 1 else f"{_fmt_int(n)} lines"


def _how_to_run(repo: Repo) -> list[str]:
    steps: list[str] = []
    aux = set(repo.aux)

    pyproject = repo.manifests.get("pyproject", {}).get("raw", "")
    scripts = re.findall(
        r'^\s*["\']?([\w.-]+)["\']?\s*=\s*["\']([\w.]+):([\w.]+)["\']',
        pyproject, re.M,
    )
    scripts = [s for s in scripts if not s[0].startswith("_")]

    # `aux` holds relative paths, so a monorepo's `backend/pyproject.toml` would
    # miss a bare string test. The manifest is the reliable signal.
    if "pyproject.toml" in aux or "pyproject" in repo.manifests:
        steps.append("`pip install -e .`")
        for name, mod, fn in scripts[:3]:
            steps.append(f"`{name}`  (entry: `{mod}:{fn}`)")
    elif "setup.py" in aux or "requirements.txt" in aux:
        steps.append("`pip install -r requirements.txt`" if "requirements.txt" in aux else "`pip install -e .`")

    npm = repo.manifests.get("npm")
    if isinstance(npm, dict):
        steps.append("`npm install`")
        for name in ("dev", "start", "build", "test"):
            if name in (npm.get("scripts") or {}):
                steps.append(f"`npm run {name}`  → `{npm['scripts'][name]}`")
        bins = (npm.get("bin") or {})
        for name in list(bins)[:2]:
            steps.append(f"`npx {name}`")

    for rel in repo.aux:
        if rel.lower().endswith("makefile"):
            steps.append("`make`  (Makefile present)")
            break
        if "docker-compose" in rel.lower():
            steps.append("`docker compose up`  (compose file present)")
            break

    if not steps:
        for f in repo.files:
            if f.is_entry_hint:
                steps.append(f"`python {f.rel}`  (looks like an entry file)")
                break

    return steps or ["No install or run instructions were found in the usual places."]


def _spine_mermaid(graph: RepoGraph, limit: int = 14) -> str:
    top = graph.top(limit)
    if not top:
        return ""
    ids = {n.rel: f"n{i}" for i, n in enumerate(top)}
    out = ["```mermaid", "graph LR"]
    for rel, nid in ids.items():
        node = graph.nodes[rel]
        label = _short(rel)
        if node.is_entry:
            label = "★ " + label
        # Mermaid treats these as syntax, not text. A path like `[id].py` would
        # otherwise break the whole block.
        label = label.replace('"', "'").replace("[", "(").replace("]", ")")
        out.append(f'    {nid}["{label}"]')
    for a, b, _w in sorted(graph.edges):
        if a in ids and b in ids and a != b:
            out.append(f"    {ids[a]} --> {ids[b]}")
    out.append("```")
    return "\n".join(out)


def _read_first(graph: RepoGraph, n: int = 5) -> list[str]:
    lines: list[str] = []
    for i, node in enumerate(graph.top(n), 1):
        bits: list[str] = []
        if node.is_entry:
            reasons = [e.reason for e in graph.entries if e.rel == node.rel]
            bits.append(reasons[0] if reasons else "entry point")
        if node.calls_in:
            bits.append(f"{node.calls_in} call sites")
        if node.in_deg:
            bits.append(f"imported by {node.in_deg} file(s)")
        if node.depth is not None:
            bits.append(f"{node.depth} hop(s) from entry")
        if node.lines:
            bits.append(_lines(node.lines))
        # Real numbers, not `1.` repeated: this output is read in a terminal and
        # pasted into issues far more often than it is rendered.
        lines.append(f"{i}. `{node.rel}` — {'; '.join(bits) or 'high centrality'}")
    return lines


def _dead_weight(graph: RepoGraph, parsed: set[str], n: int = 4) -> list[str]:
    # Only files we actually parsed. A JavaScript file has no call information,
    # so its `calls_in` is always zero — calling that "dead" would be a lie the
    # reader has no way to check.
    pool = [
        node for node in graph.nodes.values()
        if node.rel in parsed
        and node.lines >= 150 and node.calls_in == 0 and not node.is_entry
    ]
    pool.sort(key=lambda x: -x.lines)
    out: list[str] = []
    for node in pool[:n]:
        tag = "test file" if node.is_test else "nothing in the repo calls into it"
        out.append(f"`{node.rel}` — {_lines(node.lines)}, {tag}")
    return out


def _render_hits(query: str, hits: list[Hit], graph: RepoGraph, limit: int = 5) -> str:
    if not hits:
        return f"### {query}\n\nNo symbol, file name or docstring matched. Try the English identifier.\n"

    def is_test(hit: Hit) -> bool:
        node = graph.nodes.get(hit.rel)
        return bool(node and node.is_test)

    main = [h for h in hits if not is_test(h)]
    tests = [h for h in hits if is_test(h)]

    # Evidence first, inference second, and inference never fills the list.
    # A neighbour file is worth mentioning when there is little else, but four
    # "calls into a file that matched" entries under a one-line answer read as
    # padding and dilute the one hit that was real.
    evidence = [h for h in main if h.direct]
    inferred = [h for h in main if not h.direct]
    shown = evidence[:limit]
    if len(shown) < limit:
        shown += inferred[: min(2, limit - len(shown))]

    out = [f"### {query}", ""]
    if not main:
        out.append("Only test files matched; the implementation may be named differently.")
        out.append("")
    for i, hit in enumerate(shown, 1):
        node = graph.nodes.get(hit.rel)
        meta = _lines(node.lines) if node else ""
        if node and node.is_entry:
            meta += ", entry point"
        if not hit.direct:
            meta = f"{meta}, inferred" if meta else "inferred"
        out.append(f"{i}. `{hit.rel}` — {meta}")
        for qual, lineno, why, _score in hit.symbols[:3]:
            out.append(f"   - `{qual}` (line {lineno}) — {why}")
        if not hit.symbols and hit.reasons:
            out.append(f"   - {hit.reasons[0]}")
    if tests:
        names = ", ".join(f"`{h.rel}`" for h in tests[:3])
        out.append("")
        out.append(f"_Tests that cover this area: {names}_")
    out.append("")
    return "\n".join(out)


def render(
    repo: Repo,
    graph: RepoGraph,
    modules: dict[str, ParsedModule],
    *,
    queries: list[str] | None = None,
    title: str | None = None,
    top: int = 5,
) -> str:
    name = title or repo.root.name
    langs = repo.by_lang()
    lang_line = ", ".join(f"{k} ({v})" for k, v in list(langs.items())[:3]) or "unknown"

    parts: list[str] = []
    parts.append(f"# Tour: `{name}`\n")
    parts.append(
        f"> {_fmt_int(len(repo.files))} source files · {_fmt_int(repo.total_lines)} lines · "
        f"{lang_line} · {graph.static_rate * 100:.0f}% of resolvable calls resolved "
        f"({graph.resolved_ratio * 100:.0f}% of all call sites)\n"
    )

    if not modules:
        parts.append(
            "No Python source was found, so the structural analysis is limited to "
            "file names and repository conventions.\n"
        )

    parts.append("## Read this first\n")
    first = _read_first(graph, top)
    parts.append("\n".join(first) if first else "_No ranked files._")
    parts.append("")

    parts.append("## How to run it\n")
    parts.append("\n".join(f"- {s}" for s in _how_to_run(repo)))
    parts.append("")

    spine = _spine_mermaid(graph)
    if spine:
        parts.append("## The spine\n")
        parts.append("Arrows are resolved calls, not imports. A file with no incoming arrow is either an entry point or dead.\n")
        parts.append(spine)
        parts.append("")

    if queries:
        parts.append("## Where to change what\n")
        for q in queries:
            parts.append(_render_hits(q, locate(q, modules, graph, top=top), graph, top))

    dead = _dead_weight(graph, set(modules))
    if dead:
        parts.append("## Big but not load-bearing\n")
        parts.append("Large files that nothing calls into. Usually scripts, constants or leftovers.\n")
        parts.append("\n".join(f"- {d}" for d in dead))
        parts.append("")

    broken = [(rel, m.parse_error) for rel, m in modules.items() if m.parse_error]
    if broken:
        parts.append("## Could not parse\n")
        for rel, err in broken[:8]:
            parts.append(f"- `{rel}` — {err}")
        parts.append("")

    return "\n".join(parts).rstrip() + "\n"


def render_json(repo: Repo, graph: RepoGraph, modules: dict[str, ParsedModule]) -> str:
    payload = {
        "root": str(repo.root),
        "files": len(repo.files),
        "lines": repo.total_lines,
        "languages": repo.by_lang(),
        "resolved_ratio": round(graph.resolved_ratio, 4),
        "entries": [
            {"file": e.rel, "symbol": e.qualname, "reason": e.reason, "line": e.lineno}
            for e in graph.entries
        ],
        "files_ranked": [
            {
                "file": n.rel, "score": round(n.score, 6), "lines": n.lines,
                "in_deg": n.in_deg, "out_deg": n.out_deg,
                "calls_in": n.calls_in, "is_test": n.is_test,
                "is_entry": n.is_entry, "depth": n.depth,
            }
            for n in graph.top(len(graph.nodes), include_tests=True)
        ],
        "edges": [{"from": a, "to": b, "weight": w} for a, b, w in graph.edges],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)
