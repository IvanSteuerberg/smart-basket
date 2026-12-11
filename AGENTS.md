# Instructions for AI agents

Guidance for any AI assistant (Claude, Gemini, DeepSeek, Copilot…) working in this repository. General project context lives in [README.md](README.md) and `docs/idea-base/idea.tex`.

## Language

- Code, identifiers, comments, commit messages and repository docs (README, this file) in **English**.
- The academic documents under `docs/` (concept document and prompt log) stay in **Spanish**.
- Talk to the author in Spanish.

## Session routine

The author works from several computers, and documents edited outside the repo have drifted before. The repo is the single source of truth.

1. **Start:** `git pull`. Read `knowledge/index.md` and the current week in the activity log ("Planificado para el resto de la semana") to see where things stand.
2. **During:** when a session produces a decision or finding worth recording, offer a prompt log entry with two sources (see below).
3. **End:** add the session's activities to the activity log; if the session taught something worth keeping (an approach that failed or worked, with its measured evidence), add it to `docs/lecciones-aprendidas/lecciones-aprendidas.tex`, the living lessons-learned document for the final report; if it used a new tool or model, add it to `docs/herramientas/herramientas.tex`; record knowledge changes in `knowledge/log.md`; update `scripts/osf_index.json` if documents or pending assignments changed; if the session changed the catalog (canonicals, categories, which product goes where), export `catalog/catalog-snapshot.json` again with `scripts/catalog_snapshot.py export`, because the database is not in the repository. Then ask the author before committing, pushing and publishing to OSF.
4. **Pace:** the author spreads work across days so the weekly activity log reflects real progress. Propose what to do next day by day instead of chaining many phases in one session.

## Current phase

- The project moved from design to **implementation** on 2026-11-03. The stack is set in decision 0008; the first deliveries are the skeleton, the basket optimizer and the rule-based preprocessor.
- Do not assume a technology (database, framework, language) is chosen unless it is recorded as a decision in `knowledge/decisions/`.
- Always favor a scoped **MVP** that can be justified in the academic context.

## Knowledge base (`knowledge/`)

Engineering knowledge (vision, requirements, architecture, decisions, glossary) lives in `knowledge/`, an [Open Knowledge Format](https://github.com/open-knowledge-format/open-knowledge-format) v0.3 bundle ([spec](https://github.com/open-knowledge-format/open-knowledge-format/blob/main/SPEC.md)). Read `knowledge/index.md` first.

- One concept per file, with YAML frontmatter. `type` is required; also set `title`, `description`, `tags`, `status` (`draft` | `stable` | `deprecated`) and `generated: { by, at }` (RFC 3339 date-time with UTC offset). Only bump `generated.at` on meaningful changes, not typo fixes. A `deprecated` concept points to its replacement with `superseded_by`.
- Actors: agents as `<producer>/<version>` (e.g. `claude-code/claude-opus-5-5`); the author as `human:IvanSteuerberg`. Only the author adds `verified` entries.
- Decisions go in `knowledge/decisions/NNNN-short-title.md` (`type: Architecture Decision`) with Context, Decision, Consequences and, when relevant, Revisit when. Cite the prompt log entry they come from in `sources`.
- Links are bundle-root-relative (`/decisions/0001-...md`). In path fields such as `sources[].resource`, a value without a leading `/` resolves from the file's own folder, so files outside the bundle are reached as `../../docs/...`; anything that is not a file gets a URL, never free text.
- Every change gets a bullet in `knowledge/log.md` under a `YYYY-MM-DD` heading (newest first), and new concepts are listed in `knowledge/index.md`.
- The bundle is in English. The academic documents in `docs/` stay in Spanish and narrate how decisions were reached; the bundle states what was decided.

## Prompt log (memoria de prompts)

Use of generative AI in the project is documented in `docs/memoria-prompts/`. It is a graded deliverable.

- Each month has its own file at `docs/memoria-prompts/entradas/<mes>.tex`, included via `\input` from `memoria-prompts.tex` (uncomment the line when starting a new month).
- Each relevant interaction is a `\subsection{Señal de Tiempo N: <tema>}` with this structure:
  1. **Fecha**, **Asistente Virtual Utilizado** and **Objetivo**.
  2. A `tcolorbox` *Prompt Introducido* (`colback=promptcolor`).
  3. One *Insights de <asistente>* box per AI consulted (`colback=responsecolor`): an own summary, not a verbatim copy.
  4. A **Decisión de Ingeniería / Aplicación al Proyecto** paragraph.
- "Señal de Tiempo" numbering continues across months. Check the last number in the latest month file before adding one.
- **Two sources per entry.** Write a self-contained prompt (the second AI has no session context). It must ask to search the web for current information (state today's date) and cite sources with URLs, and to run no commands and edit no files; without it, models answer with outdated knowledge (Señal de Tiempo 5). Send the same prompt to the second source from an empty temporary folder so it cannot touch the repo:
  - **Fundamental decisions (author's rule, 2026-12-02):** the sources are the agent in the session (Opus or Fable) and **Gemini 4 Neon through `agy`**, with or without project context. DeepSeek is not used for decisions.
  - **DeepSeek (second source for other entries):** DeepSeek V4.1 Flash through OpenCode Go, with the `claude-run.ps1` launcher of the author's `entregas` skill: `claude-run.ps1 -Proveedor go -Modelo deepseek-v4.1-flash -Carpeta <empty folder> -Encargo <prompt.md> -Permitidos 'WebSearch,WebFetch'`, with the launcher's default limits (60 min, 10 min without activity). A broad prompt with web research can take more than 15 minutes, and the launcher cannot resume a session that was cut off, so a tight limit throws away all the research. It reads the Go key from the author's vault and never prints it. The answer is the `result` field of the `result` line of its log in `%TEMP%\entregas-logs`. Save it as `fuentes/YYYY-MM-DD-stN-deepseek.md`.
  - **Gemini (optional third source):** `agy -p "<prompt>" --model gemini-4-hydrogen-high --disable-slash-commands`; it can search the web but tends to anchor on older models. On the author's main Windows machine the binary is `%LOCALAPPDATA%\agy\bin\agy.exe`. Save it as `fuentes/YYYY-MM-DD-stN-gemini.md`.

  Save each raw answer with the prompt in `docs/memoria-prompts/fuentes/` and summarize it in its own *Insights de <asistente>* box. State in the entry that the agent in the session answered with project context and the other sources without it.
- Entries are for fundamental decisions only (for example local or cloud AI, data sources, the OLTP/OLAP split, which is central to the course), a few per month. Design that follows from them (adapters, tooling, schema details) goes to `knowledge/` without an entry. When a session produces a fundamental decision or finding, offer the author to draft the matching entry.
- If an AI answer already recorded contains an incorrect or unverified claim, point it out instead of taking it for granted.

## Activity log (registro de actividad)

`docs/registro-actividad/registro-actividad.tex` records all course work week by week (Monday to Sunday) and is published to OSF.

- After any session that produces work, add one `\actividad{Tipo}{Descripción}{Resultado}` per activity under the day's `\subsection*{<Weekday> <d> de <mes>}`, inside the current week's `\section*{Semana N: <range>}`. Types: Clase, Tarea, Investigación, Decisión, Documentación, Análisis, Visita.
- Keep it high level and point to the artifact (Señal de Tiempo, decision number, file) instead of repeating its content.
- The current week ends with "Planificado para el resto de la semana". When a week closes, write its one-line `\textit{Resumen:}`, remove the plan, and open the next week. Assignments not yet done stay in "Encargos pendientes".

## Publishing to OSF

The author's OSF project (`ysmkz`, private, shared with the professor) receives the compiled PDFs. `python scripts/osf_publish.py` shows what would change; `--apply` compiles and uploads. Documents keep a fixed name in OSF, which stores every upload as a new version, so never create dated copies. After publishing or moving files, regenerate the index on the wiki home page with `python scripts/osf_index.py --apply`; descriptions, statuses and pending assignments live in `scripts/osf_index.json` (Spanish, keep it current). OSF folders: `01-proyecto`, `02-informes`, `03-lecturas`, `04-referencias`, `05-notas-de-clase` (`dd-mm-yyyy.txt`), `06-guias`, `99-archivo`. New documents to publish are added to `DOCUMENTS` in `scripts/osf_publish.py` (`.tex` sources are compiled to PDF; other files are uploaded as they are). Only publish with the author's go-ahead. The token lives in `.env` (`OSF_TOKEN`, git-ignored): never print or commit it.

## LaTeX

- Build from each document's folder (`\input` paths are relative).
- Build outputs (PDFs and auxiliary files) are not versioned; see `.gitignore`.

## Git

- Do not commit or push unless the author asks. Pushing matters: other computers only see what is on GitHub.
- Short, imperative commit messages in English ("Add…", "Fix…").
