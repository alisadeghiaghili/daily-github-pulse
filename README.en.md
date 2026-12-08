# daily-github-pulse

> Find out what's blowing up on GitHub — every single day.

[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](https://python.org)
[![Tests](https://github.com/alisadeghiaghili/daily-github-pulse/actions/workflows/tests.yml/badge.svg)](https://github.com/alisadeghiaghili/daily-github-pulse/actions)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Contributing](https://img.shields.io/badge/contributions-welcome-brightgreen)](CONTRIBUTING.md)

[فارسی](README.md) | [Deutsch](README.de.md)

---

Find out what's blowing up across **GitHub, GitLab, Gitea/Codeberg, and Bitbucket** — every single day.

`daily-github-pulse` turns trending discovery into a single command:

```bash
daily-github-pulse                           # GitHub (default)
daily-github-pulse --forge gitlab            # GitLab
daily-github-pulse --forge gitea --gitea-url https://codeberg.org
daily-github-pulse --forge github,gitlab     # Merged from both
python -m daily_github_pulse                 # Same CLI via module
```

You get a ranked list of repositories that gained the most stars **today**, along with a real daily growth rate — not just a total star count.

If `rich` is installed the output renders as a colour table with clickable links:

```
╭──────────────────────────────────────────────────────────────╮
│  🔍  Trending Repositories  — last 1 day                     │
╰──────────────────────────────────────────────────────────────╯

  #   Forge     Repository             ⭐ Stars   Δ Stars          Forks   Lang       Description
 ────────────────────────────────────────────────────────────────────────────────────────────────
  1   GITHUB    openai/openai-python   24,312   +418 ⭐ ~418/day   3,201   Python     OpenAI Python client
  2   GITHUB    astral-sh/uv           18,901   +312 ⭐ ~312/day   1,102   Rust       Fast Python package manager
```

---

## Get Started in 30 Seconds

```bash
git clone https://github.com/alisadeghiaghili/daily-github-pulse.git
cd daily-github-pulse
pip install -e ".[rich,wildcard]"   # package + coloured output + wildcard

# Recommended: add a GitHub token (core API: 60 → 5,000 req/hr; search: 10 → 30 req/min)
cp .env.example .env
# Set GITHUB_TOKEN=ghp_... inside .env

daily-github-pulse
```

No complex setup. No config files. Just run it.

---

## Real-World Examples

```bash
# Top Python repos this week
daily-github-pulse -l python -p week

# Looking for LLM + agent projects?
daily-github-pulse --bool-query '(LLM OR GPT) AND agent AND NOT benchmark'

# Wildcard: analy?e → analyse OR analyze
daily-github-pulse --keywords "analy?e" --wildcard

# Trending developers
daily-github-pulse --developers -l python

# Export to CSV
daily-github-pulse -l go -o csv -f results.csv

# AI-powered filter — only production-ready inference servers
daily-github-pulse --keywords LLM --ai-filter --ai-filter-query "production-ready LLM inference servers"
```

> **CSV output note:** To prevent CSV formula injection, string cells beginning with `=`, `+`, `-`, or `@` are prefixed with `'` in the output. Strip this prefix if you consume the CSV programmatically.

> **Wildcard caveat:** without `nltk` — or when no word matches — `--wildcard` cannot expand; the tool warns and searches the literal term. The first successful expansion downloads the NLTK `words` corpus (~10 MB) once.

> **Forge notes:** GitLab, Gitea, and Bitbucket have no trending page — results are the most-starred candidates in the look-back window, filtered client-side. Bitbucket search is best effort (its API documents neither star-sorting nor full-text search). `--developers` works fully on GitHub; Gitea returns its most-followed users; GitLab publishes no follower counts; Bitbucket has no user search at all.

---

## Why This Tool?

| The Problem | The Solution |
|---|---|
| GitHub Trending only shows total star counts | **Star velocity** — actual growth rate today (`⭐/day`) |
| Search is binary — keyword matches or it doesn't | **Full boolean search**: `(LLM OR GPT) AND agent AND NOT survey` |
| Wildcard patterns require manual expansion | **Wildcard expansion** via NLTK: `analy?e` → `analyse OR analyze` |
| Results are flooded with papers and surveys | **AI filter** — describe your intent in plain English |
| Every run starts from zero | **Snapshots** — star delta since your last run |
| Plain-text output is hard to scan | **Rich UI** — colour tables, clickable links, progress bar |

---

## Rich Terminal Output (optional)

`rich` is included as a recommended dependency in `requirements.txt`. When installed:

- Rounded colour tables with per-column styles
- Clickable hyperlinks on repo and developer names
- Language colour-coding (Python → yellow, Rust → red, Go → cyan, …)
- Δ Stars in green (positive) or red (negative)
- Spinner + progress bar during the AI filter stage

Without `rich` the tool falls back to its original plain-text output automatically — no crash, no warning.

```bash
pip install rich   # one-time install
```

---

## How Star Velocity Works

On every run, star counts are saved to `~/.daily-github-pulse/snapshots.json`. The next time you run it, two numbers appear next to each repo:

- **Δ raw** — total stars gained since the last snapshot
- **~N ⭐/day** — time-normalised daily rate (stays meaningful even after a two-week gap)

```bash
# Skip saving a snapshot for this run
daily-github-pulse --no-snapshot

# Wipe all stored snapshots
daily-github-pulse --clear-snapshots
```

---

## Keyword Search

### Single keyword

```bash
daily-github-pulse --keyword "vector database"
```

### Multi-keyword boolean

```bash
# AND: both terms must appear
daily-github-pulse --keywords LLM agent --keyword-op AND

# OR: either term
daily-github-pulse --keywords LLM GPT Claude --keyword-op OR

# Exclude terms
daily-github-pulse --keywords LLM agent --keyword-not benchmark survey
```

### Full boolean expression

```bash
daily-github-pulse --bool-query '(LLM OR GPT) AND agent AND NOT benchmark'
```

| Syntax | Meaning | Example |
|---|---|---|
| `A AND B` | Both must appear | `LLM AND agent` |
| `A OR B` | Either must appear | `LLM OR GPT` |
| `NOT A` | Exclude term | `NOT benchmark` |
| `(A OR B) AND C` | Grouping | `(LLM OR GPT) AND agent` |
| `"multi word"` | Quoted phrase | `"large language model"` |

### Wildcard expansion

Requires `pip install nltk`.

```bash
# ? = exactly one character
daily-github-pulse --keywords "analy?e" --wildcard
# → query becomes: (analyse OR analyze)

# * = zero or more characters
daily-github-pulse --keywords "optimiz*" agent --wildcard
# → query becomes: (optimize OR optimized OR optimizing ...) AND agent
```

> Without `nltk` (or when no word matches), `--wildcard` cannot expand — the tool warns and searches the literal term. The first successful expansion downloads the NLTK `words` corpus (~10 MB) once.

### Search scope

```bash
# Default: name and description only
daily-github-pulse --keywords MCP server

# Also search README content
daily-github-pulse --keywords MCP server --search-in name,description,readme
```

---

## AI Relevance Filter

Post-filter results through an LLM that reads each repo's description and README snippet, then decides whether it matches your intent.

```bash
daily-github-pulse --keywords LLM --ai-filter --ai-filter-query "production-ready LLM inference servers"

# With graceful fallback when LLM is unavailable
daily-github-pulse --keywords agent --ai-filter --ai-filter-query "autonomous coding agents" --ai-filter-fallback passthrough
```

### Supported Backends

**OpenAI-compatible** (OpenAI, Ollama, LM Studio, Groq, Together AI, OpenRouter, vLLM):

```env
AI_PROVIDER=openai
AI_BASE_URL=https://api.openai.com/v1
AI_MODEL=gpt-4o-mini
AI_API_KEY=sk-...
```

**Local Ollama:**

```env
AI_BASE_URL=http://localhost:11434/v1
AI_MODEL=llama3.2
AI_API_KEY=ollama
```

**Anthropic (native Claude API):**

```env
AI_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
ANTHROPIC_MODEL=claude-haiku-4-5
```

| `--ai-filter-fallback` | Behaviour when LLM is unavailable |
|---|---|
| `fail` _(default)_ | Exit with error |
| `passthrough` | Warn and return all results unfiltered |

---

## GitHub Rate Limits

| Auth state | Search API | Core API |
|---|---|---|
| No token | 10 req/min | 60 req/hr |
| With token | 30 req/min | 5,000 req/hr |

`--developers` additionally fetches a profile per result (up to `-n` extra core-API requests per run).

Get a token → [github.com/settings/tokens](https://github.com/settings/tokens)

---

## All Options

<details>
<summary>Full flag reference</summary>

| Category | Flag | Description |
|---|---|---|
| Forge | `--forge NAME[,NAME...]` | Forge(s) to search: `github` (default), `gitlab`, `gitea`, `bitbucket` |
| Forge | `--gitea-url URL` | Gitea/Codeberg instance URL (default: `https://gitea.com`) |
| Mode | `--developers` | Show trending developers instead of repos |
| Filter | `-l LANG` | Programming language (e.g. `python`, `go`, `rust`) |
| Filter | `-p PERIOD` | Time window: `day` / `week` / `month` |
| Filter | `-n N` | Results per category (default: 10) |
| Search | `--keyword TERM` | Single keyword (legacy) |
| Search | `--keywords A B` | Multiple keywords with boolean operator |
| Search | `--keyword-op AND\|OR` | Connector for `--keywords` |
| Search | `--keyword-not A B` | Terms to exclude |
| Search | `--bool-query 'EXPR'` | Full boolean expression |
| Search | `--search-in SCOPE` | `name`, `description`, `readme` |
| Search | `--wildcard` | Wildcard expansion via NLTK |
| Output | `-o json\|csv` | Output format |
| Output | `-f FILE` | Write to file instead of stdout |
| Snapshot | `--no-snapshot` | Disable velocity tracking for this run |
| Snapshot | `--clear-snapshots` | Delete all stored snapshots |
| AI | `--ai-filter` | Enable LLM relevance filter |
| AI | `--ai-filter-query "QUERY"` | Natural-language description of your intent |
| AI | `--ai-filter-fallback` | `fail` or `passthrough` |
| Auth | `--token TOKEN` | **Deprecated** — hidden from `--help`. Prefer `GITHUB_TOKEN` env var (process-listing leak risk) |
| Auth | env `GITLAB_TOKEN` / `GITEA_TOKEN` | GitLab / Gitea tokens (preferred method) |
| Other | `--version` | Show version |

</details>

---

## Export

```bash
# JSON to stdout (pipe into jq)
daily-github-pulse -o json | jq '.[].full_name'

# CSV to file
daily-github-pulse -o csv -f results.csv

# Developers as JSON
daily-github-pulse --developers -o json
```

**CSV fields (repos):** `rank`, `category`, `full_name`, `stars`, `star_delta`, `daily_velocity`, `forks`, `language`, `description`, `created_at`, `updated_at`, `url`

**CSV fields (developers):** `rank`, `login`, `name`, `company`, `location`, `public_repos`, `followers`, `following`, `url`

---

## Running Tests

```bash
pip install pytest
pytest tests/ -v
```

**434 tests** — no network access required (all APIs fully mocked).

| Test file | Coverage |
|---|---|
| `tests/test_github_repo.py` | All core functions, search, boolean parser, wildcard, snapshots |
| `tests/test_rich_display.py` | All `rich_display.py` public functions, rich + fallback paths |
| `tests/test_github.py` | GitHub forge client |
| `tests/test_gitlab.py` | GitLab forge client |
| `tests/test_gitea.py` | Gitea/Codeberg forge client |
| `tests/test_bitbucket.py` | Bitbucket forge client |
| `tests/test_stage0_stability.py` | Entry point VERSION, multi-forge velocity keys, AI filter adapters |
| `tests/test_stage2_api.py` | SearchQuery, HTTP/rate-limit helpers, snapshot prune, CLI wiring + error paths |
| `tests/test_export.py` | Export row builders, JSON/CSV serialisation, injection escaping |
| `tests/test_ai_filter.py` | LLM relevance filter — config, providers, fallbacks |
| `tests/test_compat_shims.py` | Root compat shims stay identity-equal to the package |

---

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup instructions, code style, commit conventions, and the PR checklist.

---

## License

[MIT](LICENSE)
