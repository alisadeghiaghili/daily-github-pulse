# daily-github-pulse

> Jeden Tag wissen, was auf GitHub, GitLab, Gitea und Bitbucket gerade durch die Decke geht.

[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](https://python.org)
[![Tests](https://github.com/alisadeghiaghili/daily-github-pulse/actions/workflows/tests.yml/badge.svg)](https://github.com/alisadeghiaghili/daily-github-pulse/actions)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Contributing](https://img.shields.io/badge/contributions-welcome-brightgreen)](CONTRIBUTING.md)

[فارسی](README.md) | [English](README.en.md)

---

`daily-github-pulse` macht Trending-Entdeckung zu einem einzigen Befehl:

```bash
daily-github-pulse                                    # GitHub (Standard)
daily-github-pulse --forge gitlab                     # GitLab
daily-github-pulse --forge gitea --gitea-url https://codeberg.org
daily-github-pulse --forge github,gitlab              # Beide zusammengeführt
```

Das Ergebnis: Repositories, die **heute** die meisten Sterne gesammelt haben, zusammen mit der echten täglichen Wachstumsrate — nicht nur die Gesamtanzahl.

```
======================================================================
#1  openai/openai-python
    Stars: 24,312  Forks: 3,201  Lang: Python
  Δ +418 ⭐ total  |  ~418.0 ⭐/day
    https://github.com/openai/openai-python
```

---

## In 30 Sekunden loslegen

```bash
git clone https://github.com/alisadeghiaghili/daily-github-pulse.git
cd daily-github-pulse
pip install -e ".[rich,wildcard]"

# Empfehlung: GitHub-Token hinzufügen (Core-API: 60 → 5.000 Anfragen/Std.; Suche: 10 → 30 Anfragen/Min.)
cp .env.example .env
# GITHUB_TOKEN=ghp_... in .env setzen

daily-github-pulse
```

Keine komplexe Konfiguration. Einfach starten.

---

## Praxisbeispiele

```bash
# Beste Python-Repos der letzten Woche
daily-github-pulse -l python -p week

# Auf der Suche nach LLM- und Agent-Projekten?
daily-github-pulse --bool-query '(LLM OR GPT) AND agent AND NOT benchmark'

# Wildcard: analy?e → analyse OR analyze
daily-github-pulse --keywords "analy?e" --wildcard

# Trendige Entwickler
daily-github-pulse --developers -l python

# CSV-Export
daily-github-pulse -l go -o csv -f ergebnisse.csv

# KI-Filter — nur produktionsreife Inference-Server
daily-github-pulse --keywords LLM --ai-filter --ai-filter-query "produktionsreife LLM-Inference-Server"
```

> **Hinweis zur CSV-Ausgabe:** Zur Verhinderung von CSV-Formelinjection werden Textzellen, die mit `=`, `+`, `-` oder `@` beginnen, in der Ausgabe mit `'` vorangestellt. Entferne dieses Präfix, wenn du die CSV programmatisch verarbeitest.

> **Hinweis zu Wildcards:** Ohne `nltk` — oder wenn kein Wort passt — kann `--wildcard` nicht erweitern; das Tool warnt und durchsucht den Begriff wörtlich. Der erste erfolgreiche Durchlauf lädt einmalig den NLTK-`words`-Wortschatz (~10 MB).

> **Hinweise zu den Forges:** GitLab, Gitea und Bitbucket haben keine Trending-Seite — die Ergebnisse sind die stärksten Kandidaten im Zeitraum, clientseitig gefiltert. Die Bitbucket-Suche ist best effort (ihre API dokumentiert weder Sortierung nach Sternen noch Volltextsuche). `--developers` funktioniert vollständig nur auf GitHub; Gitea liefert seine meistgefolgten Nutzer, GitLab veröffentlicht keine Follower-Zahlen, und Bitbucket hat keine Nutzersuche.

---

## Warum dieses Tool?

| Das Problem | Die Lösung |
|---|---|
| GitHub Trending zeigt nur die Gesamtanzahl der Sterne | **Star Velocity** — die tatsächliche Wachstumsrate heute (`⭐/day`) |
| Suche ist binär — entweder Treffer oder nicht | **Vollständige Boolean-Suche**: `(LLM OR GPT) AND agent AND NOT survey` |
| Wildcard-Muster müssen manuell erweitert werden | **Wildcard-Erweiterung** via NLTK: `analy?e` → `analyse OR analyze` |
| Ergebnisse sind voll mit Papers und Übersichtsartikeln | **KI-Filter** — Absicht in natürlicher Sprache beschreiben |
| Jeder Aufruf beginnt bei Null | **Snapshots** — Stern-Delta seit dem letzten Aufruf |

---

## Wie Star Velocity funktioniert

Bei jedem Aufruf werden die Sternanzahlen in `~/.daily-github-pulse/snapshots.json` gespeichert. Beim nächsten Aufruf erscheinen zwei Zahlen:

- **Δ raw** — gesamte Sterne seit dem letzten Snapshot
- **~N ⭐/day** — zeitnormalisierte Tagesrate (bleibt sinnvoll, auch nach mehreren Wochen Pause)

```bash
# Snapshot für diesen Aufruf überspringen
daily-github-pulse --no-snapshot

# Alle gespeicherten Snapshots löschen
daily-github-pulse --clear-snapshots
```

---

## Stichwortsuche

### Einzelnes Stichwort

```bash
daily-github-pulse --keyword "vector database"
```

### Mehrere Stichwörter mit Boolean-Operator

```bash
# AND: beide Begriffe müssen vorkommen
daily-github-pulse --keywords LLM agent --keyword-op AND

# OR: mindestens ein Begriff
daily-github-pulse --keywords LLM GPT Claude --keyword-op OR

# Ausschließen von Begriffen
daily-github-pulse --keywords LLM agent --keyword-not benchmark survey
```

### Vollständiger Boolean-Ausdruck

```bash
daily-github-pulse --bool-query '(LLM OR GPT) AND agent AND NOT benchmark'
```

| Syntax | Bedeutung | Beispiel |
|---|---|---|
| `A AND B` | Beide müssen vorkommen | `LLM AND agent` |
| `A OR B` | Mindestens einer | `LLM OR GPT` |
| `NOT A` | Begriff ausschließen | `NOT benchmark` |
| `(A OR B) AND C` | Gruppierung | `(LLM OR GPT) AND agent` |
| `"mehrere Wörter"` | Phrase als ein Begriff | `"large language model"` |

### Wildcard-Erweiterung

Erfordert `pip install nltk`.

```bash
# ? = genau ein Zeichen
daily-github-pulse --keywords "analy?e" --wildcard
# → Abfrage wird zu: (analyse OR analyze)

# * = beliebig viele Zeichen
daily-github-pulse --keywords "optimiz*" agent --wildcard
# → Abfrage wird zu: (optimize OR optimized OR optimizing ...) AND agent
```

> Ohne `nltk` (oder wenn kein Wort passt) kann `--wildcard` nicht erweitern — das Tool warnt und durchsucht den Begriff wörtlich. Der erste erfolgreiche Durchlauf lädt einmalig den NLTK-`words`-Wortschatz (~10 MB).

### Suchbereich

```bash
# Standard: nur Name und Beschreibung
daily-github-pulse --keywords MCP server

# Auch README durchsuchen (langsamer — ein extra API-Aufruf pro Seite)
daily-github-pulse --keywords MCP server --search-in name,description,readme
```

---

## KI-Relevanzfilter

Ergebnisse werden durch ein LLM nachgefiltert, das Beschreibung und README jedes Repos liest und entscheidet, ob es zur Absicht passt.

```bash
daily-github-pulse --keywords LLM --ai-filter --ai-filter-query "produktionsreife LLM-Inference-Server"

# Mit Fallback, wenn das LLM nicht verfügbar ist
daily-github-pulse --keywords agent --ai-filter --ai-filter-query "autonome Coding-Agenten" --ai-filter-fallback passthrough
```

### Unterstützte Backends

**OpenAI-kompatibel** (OpenAI, Ollama, LM Studio, Groq, Together AI, OpenRouter, vLLM):

```env
AI_PROVIDER=openai
AI_BASE_URL=https://api.openai.com/v1
AI_MODEL=gpt-4o-mini
AI_API_KEY=sk-...
```

**Lokales Ollama:**

```env
AI_BASE_URL=http://localhost:11434/v1
AI_MODEL=llama3.2
AI_API_KEY=ollama
```

**Anthropic (natives Claude-API):**

```env
AI_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
ANTHROPIC_MODEL=claude-haiku-4-5
```

| `--ai-filter-fallback` | Verhalten bei nicht verfügbarem LLM |
|---|---|
| `fail` _(Standard)_ | Beenden mit Fehler |
| `passthrough` | Warnung + alle Ergebnisse ungefiltert anzeigen |

---

## GitHub Rate Limits

| Authentifizierung | Search-API | Core-API |
|---|---|---|
| Kein Token | 10 Anfragen/Min. | 60 Anfragen/Std. |
| Mit Token | 30 Anfragen/Min. | 5.000 Anfragen/Std. |

`--developers` ruft zusätzlich pro Ergebnis ein Profil ab (höchstens `-n` zusätzliche Core-API-Aufrufe pro Lauf).

Token erstellen → [github.com/settings/tokens](https://github.com/settings/tokens)

---

## Alle Optionen

<details>
<summary>Vollständige Flag-Referenz</summary>

| Kategorie | Flag | Beschreibung |
|---|---|---|
| Forge | `--forge NAME[,NAME...]` | Zu durchsuchende Plattform: `github` (Standard), `gitlab`, `gitea`, `bitbucket` |
| Forge | `--gitea-url URL` | Gitea/Codeberg Instanz-URL |
| Modus | `--developers` | Trendige Entwickler statt Repos anzeigen |
| Filter | `-l LANG` | Programmiersprache (z.B. `python`, `go`, `rust`) |
| Filter | `-p PERIOD` | Zeitfenster: `day` / `week` / `month` |
| Filter | `-n N` | Ergebnisse pro Kategorie (Standard: 10) |
| Suche | `--keyword TERM` | Einzelnes Stichwort (legacy) |
| Suche | `--keywords A B` | Mehrere Stichwörter mit Boolean-Operator |
| Suche | `--keyword-op AND\|OR` | Operator für `--keywords` |
| Suche | `--keyword-not A B` | Begriffe ausschließen |
| Suche | `--bool-query 'EXPR'` | Vollständiger Boolean-Ausdruck |
| Suche | `--search-in SCOPE` | `name`, `description`, `readme` |
| Suche | `--wildcard` | Wildcard-Erweiterung via NLTK |
| Ausgabe | `-o json\|csv` | Ausgabeformat |
| Ausgabe | `-f DATEI` | In Datei schreiben statt stdout |
| Snapshot | `--no-snapshot` | Velocity-Tracking für diesen Aufruf deaktivieren |
| Snapshot | `--clear-snapshots` | Alle gespeicherten Snapshots löschen |
| KI | `--ai-filter` | LLM-Relevanzfilter aktivieren |
| KI | `--ai-filter-query "QUERY"` | Absicht in natürlicher Sprache |
| KI | `--ai-filter-fallback` | `fail` oder `passthrough` |
| Auth | `--token TOKEN` | **Veraltet** — im `--help` ausgeblendet. `GITHUB_TOKEN` als Umgebungsvariable bevorzugen (Leck-Risiko in Prozesslisten) |
| Auth | env `GITLAB_TOKEN` / `GITEA_TOKEN` | GitLab-/Gitea-Tokens (bevorzugte Methode) |
| Sonstiges | `--version` | Version anzeigen |

</details>

---

## Export

```bash
# JSON nach stdout (mit jq pipen)
daily-github-pulse -o json | jq '.[].full_name'

# CSV in Datei
daily-github-pulse -o csv -f ergebnisse.csv

# Entwickler als JSON
daily-github-pulse --developers -o json
```

**CSV-Felder (Repos):** `rank`, `category`, `full_name`, `stars`, `star_delta`, `daily_velocity`, `forks`, `language`, `description`, `created_at`, `updated_at`, `url`

**CSV-Felder (Entwickler):** `rank`, `login`, `name`, `company`, `location`, `public_repos`, `followers`, `following`, `url`

---

## Tests ausführen

```bash
pip install pytest
pytest tests/ -v
```

381 Tests — kein Internetzugang erforderlich (alle APIs vollständig gemockt).

---

## Mitwirken

Alle Details in [CONTRIBUTING.md](CONTRIBUTING.md) — Setup, Code-Stil, Commit-Konventionen und PR-Checkliste.

---

## Lizenz

[MIT](LICENSE)
