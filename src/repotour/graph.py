"""Rank files and find where execution actually starts.

Ranking by line count tells you which file is biggest. Ranking by PageRank over
the resolved call graph tells you which file is load-bearing. On a real repo
those two answers are usually different, and the second one is the one a
newcomer needs.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field

from .pyast import ParsedModule, ResolvedCall
from .scan import Repo

DAMPING = 0.85
ITERATIONS = 40
# Tests import everything, so they dominate any naive graph. They are worth
# reading, but they are not the spine of the program.
TEST_WEIGHT = 0.30


@dataclass
class FileNode:
    rel: str
    lines: int
    rank: float = 0.0
    score: float = 0.0
    in_deg: int = 0
    out_deg: int = 0
    symbols: int = 0
    calls_in: int = 0
    calls_out: int = 0
    is_test: bool = False
    is_entry: bool = False
    depth: int | None = None     # hops from the nearest entry point

    @property
    def fan_in(self) -> int:
        return self.in_deg


@dataclass(frozen=True)
class EntryPoint:
    rel: str
    qualname: str | None
    reason: str
    lineno: int = 0


@dataclass
class RepoGraph:
    nodes: dict[str, FileNode] = field(default_factory=dict)
    edges: list[tuple[str, str, int]] = field(default_factory=list)
    entries: list[EntryPoint] = field(default_factory=list)
    resolved_ratio: float = 0.0     # resolved / every call site
    static_rate: float = 0.0        # resolved / call sites that are statically resolvable

    def top(self, n: int = 10, *, include_tests: bool = False) -> list[FileNode]:
        pool = [
            node for node in self.nodes.values()
            if include_tests or not node.is_test
        ]
        return sorted(pool, key=lambda x: -x.score)[:n]

    def callers_of(self, rel: str) -> list[tuple[str, int]]:
        return sorted(
            ((a, w) for (a, b, w) in self.edges if b == rel),
            key=lambda kv: -kv[1],
        )

    def callees_of(self, rel: str) -> list[tuple[str, int]]:
        return sorted(
            ((b, w) for (a, b, w) in self.edges if a == rel),
            key=lambda kv: -kv[1],
        )


def _pagerank(edges: Counter, nodes: dict[str, FileNode]) -> dict[str, float]:
    if not nodes:
        return {}
    rank = {rel: 1.0 / len(nodes) for rel in nodes}
    out_weight: dict[str, float] = defaultdict(float)
    for (a, _b), w in edges.items():
        out_weight[a] += w

    for _ in range(ITERATIONS):
        dangling = sum(rank[r] for r in nodes if out_weight[r] == 0)
        nxt = {rel: (1.0 - DAMPING) / len(nodes) for rel in nodes}
        for (a, b), w in edges.items():
            if out_weight[a]:
                nxt[b] += DAMPING * rank[a] * (w / out_weight[a])
        spread = DAMPING * dangling / len(nodes)
        for rel in nxt:
            nxt[rel] += spread
        total = sum(nxt.values()) or 1.0
        rank = {k: v / total for k, v in nxt.items()}
    return rank


def _pyproject_scripts(raw: str) -> list[str]:
    """Pull `[project.scripts]` targets without requiring tomllib (py3.10)."""
    out: list[str] = []
    section = re.search(r"\[project\.scripts\](.*?)(?:\n\[|\Z)", raw, re.S)
    if not section:
        return out
    for line in section.group(1).splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r'["\']?[\w.-]+["\']?\s*=\s*["\']([\w.]+):([\w.]+)["\']', line)
        if m:
            out.append(f"{m.group(1)}:{m.group(2)}")
    return out


def build(repo: Repo, modules: dict[str, ParsedModule], calls: list[ResolvedCall]) -> RepoGraph:
    graph = RepoGraph()

    for f in repo.files:
        graph.nodes[f.rel] = FileNode(
            rel=f.rel, lines=f.lines, is_test=f.is_test,
        )

    edges: Counter = Counter()
    for c in calls:
        src = graph.nodes.get(c.caller_rel)
        if src is not None:
            src.calls_out += 1
        if c.callee_rel is None:
            continue
        dst = graph.nodes.get(c.callee_rel)
        if dst is not None:
            dst.calls_in += 1
        if c.callee_rel and c.callee_rel != c.caller_rel:
            edges[(c.caller_rel, c.callee_rel)] += 1

    graph.edges = [(a, b, w) for (a, b), w in edges.items()]
    # Degree tables first: recomputing them per node would be O(files x edges),
    # which is fine on a toy repo and painful on a real one.
    in_tab: Counter = Counter()
    out_tab: Counter = Counter()
    for a, b, _w in graph.edges:
        out_tab[a] += 1
        in_tab[b] += 1
    for rel, node in graph.nodes.items():
        node.in_deg = in_tab[rel]
        node.out_deg = out_tab[rel]
        mod = modules.get(rel)
        node.symbols = len(mod.symbols) if mod else 0

    rank = _pagerank(edges, graph.nodes)
    for rel, node in graph.nodes.items():
        node.rank = rank.get(rel, 0.0)
        node.score = node.rank * (TEST_WEIGHT if node.is_test else 1.0)

        # Centrality alone rewards helper modules: a 50-line `util.py` that the
        # whole repo imports beats the 300-line worker that actually drives the
        # program. Two corrections, both cheap and both testable.
        node.score *= 1.0 + min(node.lines, 2000) / 400.0
        # Pure sinks (calls nothing local, imported by several) are leaf
        # utilities: you need them, but they are not what you came to read.
        if node.out_deg == 0 and (node.in_deg >= 2 or node.lines < 60):
            node.score *= 0.50
        # A package __init__ is a doorway, not a room.
        if rel.rsplit("/", 1)[-1] == "__init__.py":
            node.score *= 0.40
        # One-line re-export shims (`__main__.py` and friends).
        if node.lines < 15 and node.out_deg <= 1:
            node.score *= 0.45

    # ---- entry points -------------------------------------------------
    seen: set[tuple[str, str | None]] = set()

    def add_entry(rel: str, qual: str | None, reason: str, lineno: int = 0) -> None:
        key = (rel, qual)
        if key in seen:
            return
        seen.add(key)
        graph.entries.append(EntryPoint(rel=rel, qualname=qual, reason=reason, lineno=lineno))

    for rel, mod in modules.items():
        if mod.has_main_guard:
            main_sym = mod.symbols.get("main")
            add_entry(rel, "main" if main_sym else None,
                      "runs under `if __name__ == '__main__'`",
                      main_sym.lineno if main_sym else 0)
        for qual, sym in mod.symbols.items():
            if sym.is_entry and sym.kind == "function":
                add_entry(rel, qual, f"decorated as an entry point ({', '.join(sym.decorators) or 'main'})",
                          sym.lineno)

    pyproject = repo.manifests.get("pyproject", {}).get("raw", "")
    for target in _pyproject_scripts(pyproject):
        mod_path, _, func = target.partition(":")
        for rel, mod in modules.items():
            full = f"{mod.module}.{func}"
            if mod.module == mod_path or full == target.replace(":", "."):
                add_entry(rel, func, f"console script `{target}`")
                break

    for f in repo.files:
        if f.is_entry_hint and f.rel in graph.nodes:
            graph.nodes[f.rel].is_entry = True
            if not any(e.rel == f.rel for e in graph.entries):
                add_entry(f.rel, None, "conventional entry filename")

    for e in graph.entries:
        if e.rel in graph.nodes:
            graph.nodes[e.rel].is_entry = True

    # ---- distance from the nearest entry ------------------------------
    adj: dict[str, list[str]] = defaultdict(list)
    for (a, b, _w) in graph.edges:
        adj[a].append(b)

    queue: deque[tuple[str, int]] = deque()
    for e in graph.entries:
        if e.rel in graph.nodes and graph.nodes[e.rel].depth is None:
            graph.nodes[e.rel].depth = 0
            queue.append((e.rel, 0))
    while queue:
        rel, d = queue.popleft()
        for nxt in adj.get(rel, ()):
            node = graph.nodes.get(nxt)
            if node is not None and node.depth is None:
                node.depth = d + 1
                queue.append((nxt, d + 1))

    resolved = sum(1 for c in calls if c.kind in {"local", "cross_module", "self_method"})
    attemptable = sum(1 for c in calls if c.kind in {"local", "cross_module", "self_method", "unknown"})
    graph.resolved_ratio = (resolved / len(calls)) if calls else 0.0
    graph.static_rate = (resolved / attemptable) if attemptable else 0.0
    return graph
