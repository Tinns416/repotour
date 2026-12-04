# repotour

**Read a strange repository the way a senior engineer does.**

You cloned something with fifty thousand lines. You need to change one feature.
`repotour` answers four questions, and refuses to answer anything else:

1. Which five files should I read first?
2. How do I run this thing?
3. I want to change X — which files do I touch?
4. Which large files are actually dead weight?

Zero dependencies, one command, no API key, no indexing step. It runs on a fresh
clone where installing anything is already part of the problem.

```bash
pip install git+https://github.com/<you>/repotour
repotour /path/to/that/repo --ask 登录
```

---

## Numbers

Two sets, because they measure different things.

**Feature-level queries** — 24 questions over 3 repositories, phrased the way a
person would actually ask ("改中文词表", "改报告结论的判定标准", "change the retry
backoff"). Ground truth annotated by hand.

| | top-1 | top-3 | top-5 |
|---|---|---|---|
| repotour | **58%** | **88%** | **96%** |

**Real commits** — 9 bug-fix commits on [`psf/black`](https://github.com/psf/black)
(78 Python files). The query is the commit subject; the answer is the set of
source files that commit actually touched. Nobody annotated this.

| method | top-1 | top-3 | top-5 |
|---|---|---|---|
| random | — | — | 6% |
| rank by file size | — | — | 11% |
| match file names only | — | — | 0% |
| **repotour** | **11%** | **33%** | **78%** |

The second set is deliberately hard: a commit message describes the *bug*
("Fix crash on a doubly parenthesized walrus"), while the file is named
`linegen.py`. A word-matching tool cannot bridge that gap, and three of the nine
cases are beyond this version — they are listed in `bench/` output, not hidden.

Reproduce:

```bash
python bench/eval.py bench/cases_black.json /path/to/black     # real commits
python bench/eval.py bench/cases_manual.json --root ~/code     # feature-level
```

`--root` points at the directory holding `dataclinic` and `taskloom`. The eight
cases marked `self` always run against this checkout, whatever the directory is
called. Without `--root` the other two are reported as skipped — the numbers are
never silently computed over a smaller set than the table claims.

One caveat worth stating plainly: the feature-level set is annotated against a
snapshot of each repository. Editing those repositories moves the numbers.
Adding three test functions to `tests/` here once cost 4 points of top-3,
because a test file that grows starts outranking `conftest.py` on the query
"改测试用的迷你仓库". The tool did not regress; the corpus drifted.

---

## Why not just ask an LLM to summarise the repo?

Because the answer you get is "this project uses a layered architecture with a
service layer and a repository layer" — true, useless, and unverifiable.

`repotour` never guesses. It parses. Every statement it prints carries a file, a
line number, or a call count, so a wrong answer is debuggable instead of
mysterious.

The difference in practice:

```
LLM summary:     "The core logic lives in the service layer."
repotour:        `src/dataclinic/funnel.py` — 52 call sites, imported by 3 files,
                 1 hop from entry, 475 lines
```

The hard part is not walking the AST. It is **resolving** it: knowing that the
call at `cli.py:88` lands on `dataclinic.funnel.run_funnel`, and not on the
`run_funnel` that `__init__.py` merely re-exports. That single detail is why a
naive import graph makes every package `__init__` the most important file in the
repo.

---

## What the output looks like

```
$ repotour . --ask 改中文词表

# Tour: `repotour`

> 14 source files · 2,212 lines · python (14) · 91% of resolvable calls resolved (21% of all call sites)

## Read this first

1. `src/repotour/locate.py` — 22 call sites; imported by 3 file(s); 1 hop(s) from entry; 301 lines
2. `src/repotour/cli.py` — runs under `if __name__ == '__main__'`; 11 call sites; 0 hop(s) from entry; 95 lines
3. `src/repotour/render.py` — 17 call sites; imported by 2 file(s); 272 lines

## How to run it

- `pip install -e .`
- `repotour`  (entry: `repotour.cli:main`)

## The spine

    graph LR
        n0["repotour/locate.py"]
        n1["★ repotour/cli.py"]
        n2["repotour/render.py"]
        ...
        n6 --> n1
        n1 --> n5
        n1 --> n3

## Where to change what

### 改中文词表

1. `src/repotour/locate.py` — 301 lines
   - `ZH_EN` (line 25) — name matches zh
2. `src/repotour/render.py` — 272 lines, inferred
   - called from `src/repotour/locate.py`
```

Three things worth noticing there:

- **Arrows are calls, not imports.** A file with no incoming arrow is either an
  entry point or dead code.
- **`ZH_EN` is a module-level dict, and it is a symbol.** "Change the word list"
  is a real request, and the answer is a constant, not a function. Most code
  analysers only index functions and classes.
- **Every hit says why it is there**, and the ones that are guesses say
  `inferred`. `name matches zh` is evidence; `called from locate.py` is a lead.
  Inference never fills the list — if there is real evidence, that is all you
  see.

---

## How it works

Four passes, 1,570 lines, standard library only.

1. **Scan** — walk the tree, drop vendored code, build output, lock files, and
   the fake `.py` fixtures that formatter projects keep by the hundred.
2. **Parse** — `ast` for every module: classes, functions, methods, imports,
   call sites, module-level constants and their literal contents.
3. **Resolve** — turn each call site into a real target, following import
   bindings, `self.` dispatch, and re-export chains back to the defining module.
   Calls it cannot prove stay unresolved: `builtin`, `external`, `dyn` (method on
   a local variable) and `unknown` are separate buckets, so the reported coverage
   is not flattered by counting `len()` and `dict.get()` as successes.
4. **Rank and locate** — PageRank over the call graph, corrected for the two lies
   it tells: helper modules that everything imports, and tiny re-export shims.
   Then score symbols against the query, expand one hop downstream, and put
   direct evidence above inference.

Chinese queries work through an explicit, auditable dictionary (`登录 → login
signin auth`) rather than an embedding model. It is deterministic, it costs
nothing, and when it fails you can see exactly which word was missing.

---

## Known limits

- **Python only.** JavaScript, TypeScript, Go and Java are counted, sized and
  listed by name, but not parsed — the resolvers are not written. They are also
  excluded from "big but not load-bearing": a file we never parsed has no
  callers, and that is not the same as dead.
- **Dynamic dispatch is out of reach.** `obj.save()` where `obj` came from a
  database query has no static type. This is a limit of Python, not a bug to be
  fixed by trying harder.
- **Framework magic is invisible.** Django models, SQLAlchemy relationships and
  decorator-registered handlers create calls that never appear in the source.
- **The Chinese dictionary is hand-maintained.** A term outside it returns
  nothing rather than guessing. That is the intended trade.
- **n = 9 on the real-commit set.** Small. The per-case results are printed, so
  you can see which three fail and why.
- **The feature-level corpus drifts.** Its ground truth is tied to a snapshot of
  three repositories; editing them changes the score. Re-run `bench/eval.py` to
  get today's number rather than trusting the table above forever.

---

## Development

```bash
git clone ... && cd repotour
pip install -e ".[dev]"
pytest
```

MIT.
