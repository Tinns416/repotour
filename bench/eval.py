"""Reproduce the numbers in the README.

    python bench/eval.py bench/cases_black.json /path/to/black
    python bench/eval.py bench/cases_manual.json --root ~/code

Ground truth is not something we invented: each case is a real bug-fix commit,
and the "correct" answer is the set of source files that commit actually touched.
The query is the commit subject, which is exactly how a person would describe
the change they want to make.

The feature-level set spans three repositories. `--root` is the directory that
contains them, so the case file stays portable instead of naming someone's
`D:/` drive.

Baselines exist so the result means something:
  lines      rank by file size        (the "biggest file must be it" guess)
  name_only  match the query against file names only, no symbols, no graph
  ours       symbol resolution + one-hop call-graph spread
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from repotour.cli import analyze
from repotour.locate import locate, tokens
from repotour.scan import IGNORE_PATH_PARTS

# set by --root; empty means "only absolute paths in the case file will work"
ROOTS: list[Path] = []


def _norm(files: list[str]) -> list[str]:
    """Keep real source files, drop formatter fixtures and non-Python churn."""
    out = []
    for f in files:
        if not f.endswith(".py"):
            continue
        if any(part in "/" + f for part in IGNORE_PATH_PARTS):
            continue
        out.append(f)
    return out


def _score(ranked: list[str], truth: set[str], k: int) -> float:
    return 1.0 if any(r in truth for r in ranked[:k]) else 0.0


def _mrr(ranked: list[str], truth: set[str]) -> float:
    for i, r in enumerate(ranked, 1):
        if r in truth:
            return 1.0 / i
    return 0.0


def evaluate(repo_root: str, cases: list[dict]) -> dict:
    repo, modules, graph = analyze(repo_root)
    n = len(modules)

    rows = []
    for case in cases:
        truth = set(_norm(case["files"]))
        if not truth:
            continue
        query = case["message"]

        ours = [h.rel for h in locate(query, modules, graph, top=10)]

        size_rank = [f.rel for f in sorted(repo.files, key=lambda f: -f.lines)
                     if f.lang == "python"]
        name_rank = sorted(
            [r for r in modules if tokens(query) & tokens(r)],
            key=lambda r: -len(tokens(query) & tokens(r)),
        )
        name_rank += [r for r in modules if r not in name_rank]

        rows.append({
            "query": query,
            "truth": sorted(truth),
            "ours": ours[:5],
            "ours@1": _score(ours, truth, 1),
            "ours@3": _score(ours, truth, 3),
            "ours@5": _score(ours, truth, 5),
            "ours_mrr": _mrr(ours, truth),
            "size@5": _score(size_rank, truth, 5),
            "name@5": _score(name_rank, truth, 5),
            "name_mrr": _mrr(name_rank, truth),
        })

    def avg(key: str) -> float:
        return sum(r[key] for r in rows) / len(rows) if rows else 0.0

    return {
        "repo": Path(repo_root).name,
        "files": n,
        "cases": len(rows),
        "ours@1": avg("ours@1"),
        "ours@3": avg("ours@3"),
        "ours@5": avg("ours@5"),
        "ours_mrr": avg("ours_mrr"),
        "name@5": avg("name@5"),
        "name_mrr": avg("name_mrr"),
        "size@5": avg("size@5"),
        "chance@5": min(5, n) / n if n else 0.0,
        "rows": rows,
    }


def _print_table(result: dict) -> None:
    print(f"\n{result['repo']}: {result['files']} python files, {result['cases']} cases\n")
    print(f"  {'method':<12} {'top-1':>7} {'top-3':>7} {'top-5':>7} {'MRR':>7}")
    print(f"  {'-'*12} {'-'*7} {'-'*7} {'-'*7} {'-'*7}")
    print(f"  {'chance':<12} {'-':>7} {'-':>7} {result['chance@5']:>7.2f} {'-':>7}")
    print(f"  {'lines':<12} {'-':>7} {'-':>7} {result['size@5']:>7.2f} {'-':>7}")
    print(f"  {'name only':<12} {'-':>7} {'-':>7} {result['name@5']:>7.2f} {result['name_mrr']:>7.2f}")
    print(f"  {'repotour':<12} {result['ours@1']:>7.2f} {result['ours@3']:>7.2f} "
          f"{result['ours@5']:>7.2f} {result['ours_mrr']:>7.2f}")

    misses = [r for r in result["rows"] if not r["ours@5"]]
    if misses:
        print("\n  misses:")
        for row in misses:
            print(f"    x {row['query'][:60]}")
            print(f"      wanted {row['truth']}")
            print(f"      got    {row['ours'][:3]}")


def resolve_repo(name: str) -> Path | None:
    """Turn a case's `repo` field into a directory that exists.

    Order: `self` (this checkout), the literal path, then each `--root`.
    `self` exists because a clone is rarely named after the repository —
    GitHub's tarball unpacks to `repotour-main`, so matching on the directory
    name silently skipped the one repository that is always present.
    """
    here = Path(__file__).resolve().parents[1]
    if name in (".", "self", here.name):
        return here
    p = Path(name)
    if p.is_dir():
        return p
    for root in ROOTS:
        cand = root / name
        if cand.is_dir():
            return cand
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="Reproduce the README numbers.")
    ap.add_argument("cases", help="path to a cases JSON file")
    ap.add_argument("repo", nargs="?", help="default repository for cases without one")
    ap.add_argument(
        "--root", action="append", default=[], metavar="DIR",
        help="directory containing the case repositories; repeatable",
    )
    args = ap.parse_args()

    for r in args.root:
        ROOTS.append(Path(r).expanduser())

    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    default_repo = args.repo

    groups: dict[str, list[dict]] = {}
    for case in cases:
        repo = case.get("repo") or default_repo
        if not repo:
            print("error: case has no 'repo' and no repo argument was given", file=sys.stderr)
            return 2
        groups.setdefault(repo, []).append(case)

    results = []
    missing: list[str] = []
    for repo, group in groups.items():
        resolved = resolve_repo(repo)
        if resolved is None:
            missing.append(repo)
            continue
        result = evaluate(str(resolved), group)
        results.append(result)
        _print_table(result)

    if missing:
        print(
            f"\nskipped {len(missing)} repository(ies) that are not on this machine: "
            f"{', '.join(missing)}\n"
            "pass --root DIR to point at the directory that contains them.",
            file=sys.stderr,
        )
    if not results:
        print("error: nothing was evaluated", file=sys.stderr)
        return 1

    if len(results) > 1:
        total = sum(r["cases"] for r in results)
        print(f"\n{'='*52}\n  ALL: {total} cases over {len(results)} repositories\n")
        print(f"  {'method':<12} {'top-1':>7} {'top-3':>7} {'top-5':>7} {'MRR':>7}")
        print(f"  {'-'*12} {'-'*7} {'-'*7} {'-'*7} {'-'*7}")
        for key in ("chance@5", "size@5"):
            val = sum(r[key] * r["cases"] for r in results) / total
            label = "chance" if key == "chance@5" else "lines"
            print(f"  {label:<12} {'-':>7} {'-':>7} {val:>7.2f} {'-':>7}")
        name5 = sum(r["name@5"] * r["cases"] for r in results) / total
        name_mrr = sum(r["name_mrr"] * r["cases"] for r in results) / total
        print(f"  {'name only':<12} {'-':>7} {'-':>7} {name5:>7.2f} {name_mrr:>7.2f}")
        for key, label in (("ours@1", "top-1"), ("ours@3", "top-3"),
                           ("ours@5", "top-5"), ("ours_mrr", "MRR")):
            val = sum(r[key] * r["cases"] for r in results) / total
            print(f"  {'repotour':<12} {val:>7.2f}  ({label})" if key == "ours@1"
                  else f"  {'':<12} {val:>7.2f}  ({label})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
