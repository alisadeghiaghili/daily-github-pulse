# Changelog

All notable changes to **daily-github-pulse** are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
Versioning follows [Semantic Versioning](https://semver.org/).

---

## [Unreleased]

---

## [3.2.4] — 2026-12-12

Round-7 critical review remediation — a deep-dive pass over the
round-6-remediated tree (mocked probes, no network). Every finding below
is fixed with regression tests: **434 tests pass** (was 381), coverage
**85 %** (gate raised 68 % → 80 %).

### Fixed

- **Rich header polluted stdout**: with rich installed, `-o json | jq`
  received the panel border instead of JSON. The header is decoration —
  it now renders on stderr through a dedicated console (rich panel and
  plain fallback alike); tables stay on stdout.
- **Rich tables collapsed at 80 columns**: fixed-width columns summed
  past 112 characters, so Rich squeezed Repository/Developer to zero
  width in classic terminals and piped output — the primary content
  vanished. Below 110 columns the tables now drop secondary columns
  (Forks/Lang/Description for repos, Company/Location/Bio for
  developers); `#` and `Δ Stars` size to content (rank 1000 no longer
  truncates).
- **`--keyword-not` alone was silently dropped on GitHub** — exclusion-only
  searches have no qualifier form, and the other three forges honoured
  them client-side. GitHub now applies exclusion-only queries
  client-side too (same flag, same results, every forge).
- **OR keyword semantics destroyed on GitLab/Gitea/Bitbucket**: the
  plain-text `q`/`search` parameter matches ALL words, so space-joined
  OR terms silently narrowed to AND and single-term matches became
  unreachable. The three clients now fetch one page per OR term and
  merge (deduplicated, re-ranked by stars). Candidate page limits rise
  to the API cap (50/100/50) whenever a client-side filter is active —
  the small default pool made language filtering return empty although
  matches existed further down. Pagination is still not followed
  (documented residual limitation).
- **Explicit JSON `null` timestamps crashed all three non-GitHub
  clients**: `r.get(key, "")` yields `None` for a present-but-null key,
  and the window comparison raised `TypeError` — unhandled after R6-2.
  All four clients now coerce nulls to `""` and compare the normalised
  `ForgeRepo` fields; Bitbucket also survives a null `links` object.
- **GitHub `per_page` was unclamped** (`--top 150` → HTTP 422); it is
  clamped to 100 like the other clients. `search_developers` skips
  payloads without a `login` instead of `KeyError`-ing, and its window
  now uses the UTC inclusive date (was machine-local `date.today()`,
  disagreeing with the repos path near UTC midnight).
- **Snapshot history could leak across forges**: the R6-6 bare-key
  migration fallback stripped *any* forge prefix, so a Codeberg repo
  could inherit a GitHub repo's star count. The fallback is scoped to
  `github:` (the bare-key era was GitHub-only) and `daily_velocity`
  applies it to the elapsed-days lookup too (pre-migration snapshots
  showed a delta with a blank velocity).
- **Future-dated snapshots blew up velocity**: a clock-skewed write
  produced e.g. 432,000 stars/day; `elapsed_days` now returns `None`
  for future timestamps.
- **A valid-JSON-but-wrong-shaped snapshot file crashed the run** (a
  list payload reached `save`/`prune`/`star_delta`, which raised
  `TypeError`/`AttributeError` — the CLI only caught `OSError`).
  `load_snapshots` validates the payload shape; the CLI save guard
  widened to `(OSError, KeyError, TypeError)`.
- **Unbalanced quotes in `--bool-query` were silently normalised** (the
  tokenizer skipped lone quotes, `strip('"')` ate duplicates); a lone
  quote is now a parse error, and stripping removes exactly one pair.
- **`evaluate_bool_node` fell through to OR semantics for unknown
  operators**; it raises `ValueError` now (mirroring
  `matches_query_list`). Empty child lists evaluate to the identity
  elements (AND→True, OR→False). `BoolNode` children coerce to a
  tuple, making the frozen nodes hashable as documented.
- **Keyword terms could smuggle qualifiers into the GitHub `q` string**
  (a raw `"` closes the phrase early). `SearchQuery.validate` and
  `build_keyword_qualifier` reject terms — and `language` — containing
  double quotes or control characters.
- **`--wildcard` still crashed when the NLTK corpus *download* failed**
  (R6-7 covered the missing-nltk case only): `_load_wordlist` degrades
  to `None` on any corpus failure, so the CLI warns and searches
  literal terms instead of tracebacking with `LookupError`.
- **`--developers` silently ignored repository-only flags**
  (`--ai-filter`, `--bool-query`, `--keyword(s)`, `--keyword-not`,
  `--wildcard`): the branch returned before the filter block ran, so
  users believed results were filtered when they were not — and
  `--ai-filter` without `--ai-filter-query` exited 0. These are now
  rejected with a usage error (exit 2); `--ai-filter-query` without
  `--ai-filter` is a usage error in both modes.
- **`--developers` skipped `SearchQuery` validation**: `-n 0 -d -5`
  searched with `per_page=0` and a future `created:` date, exiting 0.
  The developers path validates through the same rules (exit 2).
- **Total multi-forge developer failure exited 0** — the R6-2 bug class
  resurfaced in the developers path. It now exits 1; an internal
  detailed helper distinguishes "all forges failed" from "a forge
  legitimately returned no users" (Bitbucket has no user search).
- **An unknown `--forge` name tracebacked** (uncaught `ValueError`,
  exit 1) in single-forge mode; it is now a `parser.error` (exit 2)
  listing the available forges.
- **`--token` was silently dropped** when github was not among the
  selected forges; it now warns that it is being ignored.
- **`--wildcard` was a silent no-op without `--keywords` terms** (e.g.
  with `--keyword` or `--bool-query`); it now says there is nothing to
  expand.
- **`--clear-snapshots` tracebacked on a locked/unwritable snapshot
  file**; it exits 1 with a clean message.
- **Export row builders disagreed**: legacy dict rows kept full
  descriptions while forge rows truncated to 200 chars (now both 200);
  `ForgeUser.company` is whitespace-stripped before the leading `@` is
  removed (matches the dict builder); null timestamps coerce to `""`.

### Changed

- **`SearchQuery.since_date` is an inclusive window**: `--days 1` means
  *today* (was: yesterday — spanning two calendar days and contradicting
  the field's own contract); `--days 7` spans today−6 … today. Applies
  to the GitHub qualifiers, the GitLab `last_activity_after` window, and
  every client-side bucket comparison.
- **Python 3.9 support dropped** (end-of-life October 2025):
  `requires-python >=3.10`, the 3.9 CI job removed, ruff target py310,
  README badges updated. No source changes were needed — the codebase
  already avoided 3.10+ syntax.
- `--search-in` help no longer claims non-GitHub forges "match name and
  description only": a readme-only scope cannot be honoured
  client-side and matches everything.
- The four hand-repeated `f"{gitea_url}/api/v1"` client constructions
  are deduplicated into one helper (`_gitea_client_kwargs`).

### CI / tests

- Telegram notification payload is URL-encoded (`--data-urlencode` —
  raw `-d` corrupted multi-line messages and branch names with spaces
  or `&`).
- Coverage gate raised 68 % → 80 % (the tree measures 85 %).
- 53 new regression tests across display, boolean/query, the four forge
  suites, export, velocity, and CLI wiring; total 434 (was 381);
  ruff + mypy clean.

### Architecture (Archify Code Analysis, 2026-12-12)

- Broke the two `core ↔ forges` import cycles the Code Analysis found.
  `core/velocity.py` now duck-types the `ForgeRepo` payload instead of
  lazily importing it, and the forge registry (`FORGE_REGISTRY`,
  `DEFAULT_FORGE`, `register_forge`) moved to a new leaf module
  `forges/registry.py` that the four clients import directly; the package
  `__init__` re-exports it, so the public surface, shim identity, and
  behaviour are unchanged (434 tests, ruff, and mypy stay green).

Round-6 review remediation ([REVIEW-2026-12-08.md](REVIEW-2026-12-08.md));
findings R6-1 … R6-11 all addressed.

### Fixed

- **`--gitea-url` was ignored in single-forge mode** (R6-1): the README's own
  `--forge gitea --gitea-url https://codeberg.org` example queried gitea.com
  instead of the supplied instance. The single-forge path (repos *and*
  developers) now builds the client with the same `base_url` wiring as the
  multi-forge path. Present since v3.1.0 — the v3.2.3 fix only covered the
  AI-filter README path.
- **Total single-forge failures exited 0 on GitLab/Gitea/Bitbucket** (R6-2):
  the three clients swallowed every exception into `{}`, so cron jobs and
  scripts saw success. They now propagate `RateLimitError` / `HttpError` /
  transport errors — the CLI renders those as a clean one-line failure +
  exit 1 (multi-forge keeps warn-and-continue). The `--developers`
  single-forge path gained the same clean-failure handling (previously a raw
  traceback path).
- **`NOT (group)` silently dropped the negation** (R6-3):
  `--bool-query 'NOT (LLM OR GPT)'` searched *for* LLM-or-GPT repos. The
  parser now applies De Morgan negation to parenthesised groups
  (`NOT (a OR b)` → `(NOT a) AND (NOT b)`) across the client-side evaluator
  and the GitHub qualifier surfaces.
- **Gitea "Active & Relevant" included dormant repos** (R6-4): Gitea's
  search API has no activity filter, so the active bucket now requires
  `updated_at` inside the window (client-side); dormant repos are dropped.
  `language:` is no longer appended literally to Gitea's `q` — language is
  filtered client-side on the payload. Gitea developer search is documented
  as most-followed-users (its API has no language/days dimension).
- **Bitbucket parity fixes** (R6-4/R6-5): same client-side activity +
  language filtering; `fetch_readme` probes `main` *and* `master` (was
  `master` only, so every `main`-default repo returned an empty README);
  `get_token_env_var` names both required env vars; the undocumented
  `sort`/`q` params are flagged in code and READMEs as best effort pending
  live-API verification.
- **Snapshot key collision + non-atomic writes** (R6-6): legacy dict payloads
  keyed bare `owner/repo` while `ForgeRepo` keyed `github:owner/repo` — the
  same repo could be tracked twice with diverging deltas, and an interrupted
  write corrupted the whole history (loads silently reset to empty). All
  payloads now key as `forge:full_name`; pre-prefix snapshots stay readable
  via a migration fallback; writes go through a temp file + `os.replace`.
- **`--wildcard` failed silently without NLTK** (R6-7): the CLI now warns on
  stderr when expansion cannot happen (missing nltk/corpus, or no match) and
  searches the literal term; all three READMEs document the one-time ~10 MB
  corpus download.
- **Rich developer table unreachable from the CLI** (R6-8): `--developers`
  rendered plain blocks even with rich installed; it now uses
  `print_developer_table` when available (plain fallback unchanged).

### Changed

- `SearchQuery.from_kwargs` rejects unknown field names — a typo like `tp_n`
  fails fast instead of silently becoming a default (R6-11).
- `matches_query_list` raises on invalid `keyword_op` instead of coercing to
  AND — client-side matching now agrees with the GitHub qualifier path
  (R6-11).
- Removed unreachable "Trending Repositories" fallbacks (Gitea/Bitbucket),
  library-module shebangs, and a dead `import argparse` in the façade
  (R6-9/R6-11).
- Session header shows the accurate unauthenticated limit (GitHub search:
  10 req/min) instead of the core-API figure (R6-11).
- Docs (all three READMEs): rate-limit tables separate Search API (10 → 30
  req/min) from Core API (60 → 5,000 req/hr) and note the `--developers`
  per-profile requests; the sample rich table includes the Forge/Forks
  columns actually rendered; wildcard no-op note replaced with the new
  warning behaviour; new forge-caveats note (no trending endpoints,
  Bitbucket best effort, developer-search limitations). `.env.example` no
  longer claims a `public_repo` scope is required; `requirements.txt`
  points at pyproject.toml as the source of truth.

### CI / tests

- Telegram notification job passes workflow context through `env:` instead
  of interpolating it into the shell script (R6-10).
- `ruff` now also covers the root compat shims, with per-file ignores for
  the `sys.path` shim design (R6-10).
- New `tests/test_compat_shims.py` pins every shim re-export to the package
  surface; `test_github.py`, `test_gitlab.py`, `test_gitea.py`,
  `test_bitbucket.py`, `test_rich_display.py`, and `test_stage0_stability.py`
  now import the canonical package instead of the deprecated root shims
  (R6-10 / original D7). Shim retirement remains planned for v4.0.0.
- New regression tests for every fix above; new `tests/test_export.py` and
  `tests/test_ai_filter.py` close the round-6 coverage gaps
  (`core/export.py` 46% → 100%, `ai/filter.py` 48% → 91%, `__main__.py`
  0% → 100%, total 75% → 83% vs the 68% gate).
- 381 tests pass (was 306); ruff + mypy clean.

---

## [3.2.3] — 2026-12-08

Round-5 review remediation — found by a **live smoke test** (the crash
and traceback bugs were invisible to the mocked test suite).

### Fixed
- **Crash on piped/redirected output (Windows)**: non-interactive stdout
  falls back to the locale code page (cp1252/cp1256), which cannot encode
  the emoji/box-drawing characters this tool prints — `daily-github-pulse
  -o json | jq …` and `> results.txt` died with `UnicodeEncodeError`.
  stdout/stderr are now reconfigured to UTF-8 at startup; interactive
  consoles are unaffected.
- **Raw tracebacks on API failures**: the single-forge path let
  `RateLimitError` / `HttpError` / transport errors escape as tracebacks
  (a v2.x regression — the old monolith caught them and exited 1). Search
  failures now print one clean `✗ <forge> search failed: …` line and exit
  1; a total multi-forge failure also exits 1 instead of rendering an
  empty table with status 0.
- **`--search-in ','`** (or empty) passed validation and emitted a field-less
  `in:` — GitHub answers HTTP 400. Field-less scopes are now rejected by
  `_validate_search_in` and by `SearchQuery.validate()` (clean exit 2).
- **Code-like keywords with parentheses** (`--keywords "c(++)"`) were emitted
  unquoted as invalid GitHub syntax; only terms that both look like groups
  *and* parse as boolean expressions skip the phrase quotes now.
- **Gitea README fetch was nondeterministic** when several variants exist
  (`as_completed` picked whichever request finished first); it now resolves
  in candidate priority order while staying parallel.
- **AI filter ignored `--gitea-url`**: README snippets for custom Gitea
  instances were fetched from gitea.com (always empty). `gitea_url` is now
  threaded through `apply_ai_filter` → `is_repo_relevant` →
  `fetch_readme_snippet`.
- **Legacy façade double-parsed argv** (original review B8, never fixed or
  documented): `cli.main()` is split into `main()` + `_run(args, parser)`;
  the façade pre-parses once for its `GITHUB_TOKEN` global and forwards the
  namespace. Stream hardening lives in `_run`, so both entry points stay
  UTF-8 safe.
- **Rate-limit `Retry-After`** is surfaced as a hint when the API sends it.

### Changed
- **Packaging**: `license = "MIT"` (PEP 639 SPDX expression) replaces the
  deprecated table form; `setuptools>=77`; the superseded `License ::`
  classifier removed. Wheel metadata now carries `License-Expression` /
  `License-File` with no deprecation warnings.
- **CI actions**: `actions/checkout` v4 → v7, `actions/setup-python`
  v5 → v7 (node24 — clears the Node.js 20 deprecation annotations).

### Tests
- 12 new (306 total): clean-exit paths for rate-limit/HTTP/transport
  errors, all-forges-failed exit 1, stream-hardening unit + end-to-end
  pipe subprocess test (skipped on UTF-8 locales), degenerate
  `search_in`, paren-keyword quoting, deterministic Gitea README priority,
  Gitea-URL passthrough.

---

## [3.2.2] — 2026-12-06

### Added
- **Client-side boolean filtering for GitLab, Gitea and Bitbucket** — these forges' APIs have no qualifier support, so `--keywords` / `--keyword-op` / `--keyword-not` / `--bool-query` were previously *silently ignored* there (results were presented as if filtered). New `core/boolean.py` matchers (`evaluate_bool_node`, `matches_query_list`, `repo_matches_query`) enforce the same semantics locally against name+description. Wildcard-expanded groups are parsed as sub-expressions; a `readme` scope cannot be honoured client-side and is documented as name+description.
- **`mypy` type-check step in CI** (`mypy src/ --ignore-missing-imports`) — all 49 pre-existing type errors fixed (console-None guards, `SearchQuery | None` Liskov-compatible override, Anthropic content-block union, `dict[str, Any]` params, `list[Any]` row cells). `mypy>=1.10` added to the `dev` extra.
- **Coverage gate**: CI fails under 68% coverage (`--cov-fail-under=68`; current level ≈73%).
- 33 new tests (292 total): matcher units, per-forge filtering integration, CLI `SearchQuery` wiring, `-n 0` / `-d 0` validation.

### Changed
- **CLI now builds one validated `SearchQuery` per run** and passes `query=` to forge clients (the preferred path since v3.2.0 was previously unused by the CLI). Invalid `--top` / `--days` now fail with a clean CLI error (exit 2) instead of producing a silently wrong query. `search_multi_forge()` gained an optional `query=` parameter; legacy kwargs still work for external callers.
- Wildcard-expanded groups (containing parentheses) are stripped from the server-side `search`/`q` param on GitLab/Gitea/Bitbucket — sending them literally would match nothing; the client-side filter enforces semantics instead.
- GitLab iterates the full fetched candidate pool (2×top_n) instead of the first top_n, so client-side filtering can still fill categories.
- `--search-in` help restores the "readme is significantly slower" note and documents that GitLab/Gitea/Bitbucket match name+description only.
- `print_developer_table()` no-Rich fallback uses `format_forge_user()` for `ForgeUser` objects (was a one-liner that mypy could not type-narrow); signature widened to `list[Any]`.
- `ForgeClient` base gained an `__init__(token=None, **kwargs)` contract so the `get_forge()` factory is type-safe.

### Documentation
- READMEs (fa/en/de): CSV formula-injection note — cells starting with `= + - @` are prefixed with `'`; strip it when consuming programmatically.

---

## [3.2.1] — 2026-12-06

Code-review remediation round (see `REVIEW-2026-11-29.md`). All fixes
landed **after** the v3.2.0 tag; v3.2.0 itself shipped without them.

### Fixed
- **B1**: `--wildcard` expansion no longer double-quoted into a literal-phrase search — terms containing parentheses (NLTK expansions) are emitted as boolean sub-expressions
- **B2**: multi-keyword `--keywords` / `--bool-query` now scope **every** term with `in:` (GitHub binds `in:` to the immediately-preceding term; previously only the last term was scoped)
- **B3**: removed dead `Term = None` / `BoolNode = None` placeholders in `forges/base.py`
- **B4**: narrowed over-broad `except (RequestException, Exception)` in GitHub developer enrichment
- **B5**: `BitbucketClient(token=…)` now honours the token as an app-password override (was silently discarded)
- **B6**: GitLab date filter uses `last_activity_after` (was `updated_after`, a parameter GitLab ignores)
- **B7**: GitLab / Gitea / Bitbucket search failures log a stderr warning before returning `{}` (were silent)
- **B9**: `SearchQuery.since_date` uses UTC (was local `date.today()`)
- **B11**: no-Rich plain-text fallback handles `ForgeRepo` objects (was dict-only → `TypeError`)
- **B12**: AI-filter README snippets dispatch to the correct forge client (was GitHub-only — GitLab/Gitea/Bitbucket repos were judged on description alone)
- **B13**: `star_delta()` tolerates snapshot entries missing the `"stars"` key
- **B14**: `PERIOD_DAYS` frozen via `MappingProxyType`
- CLI: mutually-exclusive `--keyword` / `--keywords` / `--bool-query` now fail fast with a clean argparse error (was an uncaught `ValueError` traceback, or a per-forge "search failed" warning in multi-forge mode)

### Changed
- Deprecated token flags (`--token`, `--gitlab-token`, `--gitea-token`) are **hidden from `--help`** (`argparse.SUPPRESS`) and print a stderr `WARNING:` in addition to `DeprecationWarning`
- `print_header()` restores the v2.x session info: version, auth status (Authenticated / Unauthenticated 60 req/hr), and `Wildcard enabled`
- Gitea `fetch_readme()` tries README filename variants in parallel (`ThreadPoolExecutor`)
- `cli.py` formatter duplication removed — `format_velocity` / `format_repo` / `format_forge_repo` / `format_forge_user` now live in `display/plain.py` and are re-exported by `cli.py`; `cli.py` gained an `__all__`
- Root `forges/` and `rich_display.py` shims emit `DeprecationWarning` on import
- CI: `ruff check` lint step added; `nltk` installed in CI (wildcard path now exercised); coverage restored for the root shims
- `pyproject.toml`: new `wildcard` extra (`nltk`); `ruff` added to `dev` extra
- `requirements.txt` reconciled with `pyproject.toml` extras
- Tests: token-deprecation test now invokes the real `cli.main()` (was a tautology); `SearchQuery` tests assert params reached `get_json`; new regression tests for B1/B5/B11/mutual-exclusion (259 total)

### Repository hygiene
- `v3.2.0` tag re-pointed at the mainline commit (was on an unreachable PR-branch tip)
- `v3.0.1` and `v3.1.0` tags re-pointed at the mainline squash commits `57e881d` / `09aa293` (were on unreachable PR-branch tips with identical trees; round-3 finding)
- `v1.9.0` tag re-pointed at `cd01c4c` (the `--bool-query` wiring commit; was mistakenly on the v1.8.0 test commit)
- Tags added for v1.0.0–v3.0.0 (previously only v3.0.1+ existed)
- All 15 tags verified reachable from `main`
- 45 redundant `sentinel/*` / `security/*` / `jules/*` remote branches deleted (all four fix themes already merged into main)

### Documentation
- `CHANGELOG.md` rewritten: corrected the v1.0.0 section (it had folded v1.1–v1.6 features into v1.0.0 and omitted the v1.3/v1.4/v1.6/v2.2 headings); documented the v3.0.0 breaking changes (dropped `-t`/`-k`/`-s` aliases, `--devs`, session header, `--ai-filter` shape change)
- `README.en.md` / `README.de.md`: `--token` deprecation propagated; dead `python daily_github_pulse.py` reference in the German README replaced with the console script
- `README.md`: test table updated (250+, `test_stage2_api.py` row added)

---

## [3.2.0] — 2026-09-11

### Added
- **`SearchQuery`** frozen model shared by forge clients and the CLI (`core/query.py`)
- **HTTP helpers** (`core/http.py`): session factory, JSON access, `RateLimitError` / `HttpError`
- **Snapshot pruning**: `prune_snapshots()` with age and entry-count caps; `save_snapshots(..., prune=True)`
- Forge clients accept optional `query=` (preferred) while legacy kwargs still work

### Changed
- CLI token flags (`--token`, `--gitlab-token`, `--gitea-token`) emit `DeprecationWarning` and prefer env vars (process-listing leak risk)
- CLI persists snapshots with prune enabled after successful runs
- Forge clients use a shared session + timeout via `get_json()`

### Security
- Tokens should live in `.env` / environment, not argv

---

## [3.1.0] — 2026-09-10

### Added
- **Package layout** under `src/daily_github_pulse/` with `core/`, `forges/`, `ai/`, and `display/`
- **`pyproject.toml`** — installable package, console script `daily-github-pulse`, optional extras (`rich`, `ai`, `wildcard`, `dev`)
- **`python -m daily_github_pulse`** as the supported module entry point
- Core modules: `boolean`, `velocity`, `export`, `periods`

### Changed
- Forge clients import boolean-query helpers from `core` instead of the legacy monolith
- `github_repo_of_the_day.py` is a compatibility façade re-exporting package APIs
- Root `forges/` and `rich_display.py` are thin re-export shims for existing imports
- GitLab language filter folds the language into `search` instead of misusing `topic`
- CI installs the package via `pip install -e ".[rich,dev]"`

### Removed
- Root `daily_github_pulse.py` script (shadowed the package); use `python -m daily_github_pulse` or the console script
- CI coverage of root shims (`github_repo_of_the_day`, `rich_display`, `forges`) reduced to `daily_github_pulse` only

---

## [3.0.1] — 2026-07-26

### Fixed
- `daily_github_pulse.py` now binds `VERSION` after importing the legacy module (`--version` and argparse construction no longer raise `NameError`)
- Multi-forge plain-text display and JSON/CSV export compute Δ stars and daily velocity using `forge:full_name` snapshot keys (was silently always empty)
- AI relevance filter accepts both GitHub dict payloads and `ForgeRepo` objects via `repo_identity()`
- CI coverage now includes `daily_github_pulse`, `rich_display`, and `forges`

### Added
- `tests/test_stage0_stability.py` — regression tests for version binding, forge velocity keys, and AI filter adapters
- `repo_identity()` helper for dual-shape repo payloads

---

## [3.0.0] — 2026-07-24

### Added
- **Multi-forge support** — browse trending repos and developers across GitHub, GitLab, Gitea/Codeberg, and Bitbucket
- **`forges/` package** — forge abstraction layer with `ForgeClient` ABC and per-forge implementations
- **`--forge` CLI flag** — specify forge(s) to search, comma-separated for multi-forge
- **`--gitea-url` CLI flag** — custom Gitea instance URL (e.g. Codeberg)
- **`--gitlab-token` / `--gitea-token` CLI flags** — per-forge auth tokens
- **Multi-forge parallel search** — searches multiple forges concurrently via `ThreadPoolExecutor`
- **Merged & ranked output** — multi-forge results sorted by stars with visible forge labels
- **Forge column in exports** — JSON/CSV exports now include a `forge` field
- **Forge labels in Rich tables** — color-coded forge badges
- **`daily_github_pulse.py`** — new main entry point for multi-forge support
- **Forge-specific tests** — 37 new tests

### Changed
- `github_repo_of_the_day.py` — now serves as backward-compat alias
- `--ai-filter` shape changed from `--ai-filter QUERY` to `--ai-filter` + `--ai-filter-query` (breaking for inline-query scripts)
- `--keyword` help text reclassified as "legacy"

### Removed (breaking)
- Short CLI aliases `-t` (token), `-k` (keyword), `-s` (search-in) — long forms only
- `--devs` alternative name for `--developers`
- Session header block (version, auth status, velocity status, wildcard status) from `find_repo_of_the_day()`

### Fixed
- Added `UnicodeDecodeError` handling in `fetch_readme_snippet()` for non-text READMEs
- Wired up `make_ai_filter_progress()` in AI filter path

---

## [2.3.0] — 2026-06-13

### Added
- **`rich_display.py`** — full Rich-powered terminal renderer as an optional drop-in:
  - `print_header(since_days, mode)` — styled Panel header with cyan border
  - `print_repo_table(repos_by_category, snapshots)` — rounded table with columns
  - `print_developer_table(developers)` — rounded table with followers, repos, company, location, bio
  - `make_ai_filter_progress()` — Rich Progress bar for AI filtering stage
  - `format_velocity_markup(delta, velocity)` — Rich markup helper
  - Language → colour mapping for 20+ languages
  - Graceful no-op fallback when `rich` is not installed
- **`tests/test_rich_display.py`** — 40 new tests

### Changed
- `requirements.txt` — `rich>=13.7.0` promoted to a **recommended** (soft) dependency
- READMEs updated with Quick Start, features table, and test count

---

## [2.2.0] — 2026-06-08

### Added
- **AI relevance filter** (`--ai-filter`) — LLM-based filtering of search results:
  - OpenAI-compatible backend (default) or Anthropic/Claude
  - `--ai-filter-query` natural-language intent
  - `--ai-filter-fallback` `fail` / `passthrough`
  - README snippet fetched per repo for LLM context
  - `AIFilterConfig`, `is_repo_relevant()`, `apply_ai_filter()`, `fetch_readme_snippet()`
  - Anthropic client timeout configured (security)

---

## [2.0.0] — 2026-06-02

### Added
- **Wildcard expansion** (`--wildcard` flag) for `--keywords`:
  - `?` matches exactly one character — `analy?e` → `analyse OR analyze`
  - `*` matches zero or more characters — `optimiz*` → `optimize OR optimized OR optimizing …`
  - Expansion is done client-side against the NLTK English words corpus
  - Corpus is auto-downloaded on first `--wildcard` run
  - Graceful fallback: if `nltk` is not installed, term is passed through unchanged
  - Max 20 variants per wildcard pattern to prevent query explosion
- New public functions: `expand_wildcards()`, `apply_wildcards_to_keywords()`, `_load_wordlist()`
- Header now prints `Wildcard : enabled` when `--wildcard` is active

### Changed
- `find_repo_of_the_day()` accepts new `wildcard: bool = False` parameter

---

## [1.9.0] — 2026-06-01

### Added
- `--bool-query` flag: full Boolean expression parser with `AND`, `OR`, `NOT`, and parentheses
- AST types `Term` and `BoolNode` with full docstrings and examples
- `parse_boolean_query()` — recursive-descent parser
- `_serialise_node()` — AST → GitHub query fragment serialiser
- `build_keyword_qualifier()` extended to accept `Term` / `BoolNode` directly (AST path)
- `--keyword-not` flag: exclude terms via `NOT "term"` clauses

---

## [1.8.0] — 2026-06-01

### Added
- `--keywords` (multi-keyword list) + `--keyword-op` (AND / OR connector)
- `build_keyword_qualifier()` helper centralises all keyword → GitHub query logic
- `_validate_search_in()` validates `--search-in` tokens up-front
- Mutual-exclusion guard: `--keyword` vs `--keywords` vs `--bool-query`

---

## [1.6.0] — 2026-06-01

### Added
- **Trending developers mode** (`--developers`) via PR #1:
  - Two-query strategy: recently-created active devs + `followers:>100`
  - Per-user `/users/{login}` enrichment loop with graceful fallback
  - `search_trending_developers()`, `format_developer()`, `build_dev_export_row()`
  - Developer CSV/JSON export with `DEV_EXPORT_FIELDS`

---

## [1.4.0] — 2026-06-01

### Added
- `--period` / `-p` named look-back shortcuts: `day` (1), `week` (7), `month` (30)
- `resolve_period()` helper — `--period` takes precedence over `--days`

---

## [1.3.0] — 2026-06-01

### Added
- `--output` / `-o` export formats: `text` (default), `json`, `csv`
- `--output-file` / `-f` to write exports to disk
- `export_json()`, `export_csv()`, `write_output()` helpers
- `EXPORT_FIELDS` / `DEV_EXPORT_FIELDS` column definitions

---

## [1.2.0] — 2026-06-01

### Added
- **Star velocity** — time-normalised daily star growth rate (`daily_velocity`)
- `elapsed_days()` helper for time-normalised velocity calculation
- `snapshots.json` stores UTC `saved_at` timestamps alongside star counts
- `format_velocity()` displays both raw delta and stars-per-day
- `--no-snapshot` flag to skip snapshot I/O for a single run
- `--clear-snapshots` flag to delete stored snapshot file

---

## [1.1.0] — 2026-06-01

### Added
- `--keyword` / `-k` single-keyword search against repo name and description
- `--search-in` / `-s` scope selector: `name`, `description`, `readme`
- Search mode switches to higher star thresholds (`>50` new, `>500` active)
- Deduplication across category buckets via `seen_ids` set

---

## [1.0.0] — 2026-06-01

### Added
- Initial release
- Browse mode: **New Today** (created today, >10 stars) and **Active Giants** (pushed today, >1000 stars)
- `--language` / `-l` language filter
- `--days` / `-d` look-back window (default: 1)
- `--top` / `-n` result count per category
- `--token` / `-t` CLI override for GitHub PAT
- `.env` support via `python-dotenv`
- Full docstrings, type hints, and `--version` flag
