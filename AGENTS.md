# AGENTS.md

Guidance for AI coding agents working in this repo. Humans: read README.md and CHANGELOG.md.

## Overview

musil is a dependency-free, explicit-state model checker for Python 3.12+. You describe a system
as frozen-dataclass states, `Action`s (guarded transitions), and invariants; `check()` exhausts
every reachable state in every concurrent interleaving and returns the shortest counterexample, or
confirms none exists. Beyond safety, it covers deadlock, liveness (weak/strong fairness, response
properties), composition of components, channel modelling, symmetry reduction, deterministic
simulation testing, and open-system checking against adversarial environments. Zero runtime
dependencies; the whole library lives under `src/musil/`.

Key modules: `core.py` (Model, Action, check, Result), `graph.py` (BFS explorer), `liveness.py`
(check_liveness, LivenessResult), `sim.py` (simulate, deterministic simulation testing),
`compose.py`, `channels.py`, `symmetry.py`, `conformance.py`, `environments/`, `faults.py`.

## Build

- Toolchain (moon, uv) is pinned in `.prototools`; `proto install` brings it up.
- `uv sync` installs dev dependencies (ruff, pyright, pytest — no runtime deps exist).
- `make build` builds the sdist and wheel into `dist/` via `uv build`.
- Docs extra: `uv run --extra docs mkdocs build --strict` (or `make docs`).

## Test

- `make test` runs the suite (`uv run pytest -q`).
- `make check` runs `lint + typecheck + test`. Everything in it must pass before you commit.
- CI runs the full graph with `moon run :ci` (lint + typecheck + test + build + docs +
  version-guard). On `main`, `moon run :release` also runs; it publishes to PyPI via OIDC if
  the version in `pyproject.toml` is not yet on PyPI.
- `moon run :format-check` is intentionally excluded from `:ci` while the format migration is in
  progress (see the comment in `moon.yml`). Run `make format` to autofix before adding files.

## Style

- Format and autofix: `make format` (runs `ruff format` then `ruff check --fix` on src, tests,
  examples). Line length: 100.
- Lint: `make lint` (`ruff check`). Types: `make typecheck` (`uv run pyright`, strict mode).
- pyright covers `src/`, `tests/`, and `examples/` (see `pyproject.toml [tool.pyright]`).
- Prefer explicit types and small, well-typed functions. Keep the public API fully typed.
- All public symbols are re-exported from `src/musil/__init__.py`; add new public API there.

## Gotchas

- **Version lives only in `pyproject.toml`.** The pre-commit hook (installed via
  `make install-hooks`) auto-bumps the patch version whenever a commit touches `src/`. The
  `moon run :version-guard` task (part of `:ci`) enforces the same rule non-bypassably in CI —
  a push that changes `src/` without a bump fails the pipeline. For an intentional minor or major
  release run `make bump TYPE=minor` (or `major`) before committing. Never edit the version by hand
  without understanding which bump the hook would have chosen.
- **`make check` does not include docs** (`make docs` is separate and slow — it's part of
  `moon run :ci` but not the local gate). Build docs only when you touch `docs/` or `mkdocs.yml`.
- **`make format` is not `make format-check`**: `format` autofixes in place; `format-check` is
  the read-only CI variant. The repo is mid-migration to ruff-format, so `format-check` fails on
  files that haven't been touched yet — that's expected and tracked.
- **States must be hashable and frozen.** The BFS explorer stores every visited state in a set.
  Use `@dataclass(frozen=True)` (or named tuples). A mutable state silently breaks the checker.
- **Zero runtime dependencies is a hard invariant.** `[project] dependencies = []` in
  `pyproject.toml`. Do not add runtime deps. Dev/test deps go in `[dependency-groups] dev`.
  Docs deps go in `[project.optional-dependencies] docs` (extra, not a group) so Read the Docs
  can install them via plain `pip install musil[docs]`.
- **Python 3.12+ only.** Don't use compatibility shims for earlier versions.
