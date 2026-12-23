# Architecture

litcompass maps the literature around any project. This document records how it works and why.

## 1. Principles

| Principle | Consequence |
|---|---|
| Zero marginal cost | Only free, keyless sources. OpenAlex is used only for single lookups by DOI or id, which cost 0 in its usage-based pricing (Feb 2026); searches and filtered lists are metered and never called. If OpenAlex ever reports a cost for a lookup, the client stops using it for the run and falls back to Crossref. |
| Deterministic pipeline | No model in the code: the filter, ranking and clustering are reproducible and run anywhere (laptop, CI). Work that needs judgement (choosing seeds and terms, writing advice) is done by the user's agent, through skills. |
| The model is not a source | Agents may only state papers and facts read from tool output. Seeds are verified by a lookup before being written. |
| Local first, private by default | Projects live in `projects/` (git-ignored) or in `$LITCOMPASS_HOME`. |
| Text files | `nodes.jsonl`, `edges.csv`, `runs.csv`: diffable, greppable, no database. |
| Respect publishers | Full texts only from copies listed as open access, one per command, one attempt per copy; a refusal is final. No scraping, no bulk download. |

## 2. Layout

```
litcompass/            Python package (CLI: python -m litcompass)
  config.py            projects, active project, defaults
  sources.py           OpenCitations, OpenAlex lookup, Crossref (metadata, references, search), arXiv preprints
  store.py             nodes/edges/runs on disk
  relevance.py         the filter
  run.py               expansion loop and refresh (maintenance)
  rescore.py           offline re-filtering
  report.py            PageRank, Louvain threads, overview.md, exports
  study_plan.py        staged study path
  reading_list.py      by thread / by topic (personalized PageRank)
  research.py          a new research in a folder of its own (new)
  repo.py              the user's own repository: setup, create, connect, save, update
  fulltext.py          text of one open-access paper (read)
  seeds.py vocab.py check.py inspect_cmd.py progress.py status.py cli.py
templates/project.yaml template of a new project
examples/              example project
.claude/skills/        agent workflows (Claude Code and GitHub Copilot)
.github/prompts/       the same workflows as VS Code prompt files
AGENTS.md CLAUDE.md .github/copilot-instructions.md   agent instructions
```

## 3. Expansion (`run.py`)

1. Seeds enter at wave (depth) 0 (metadata fetched once).
2. Breadth-first by waves, until time is up, the cap is hit or nothing is left:
   1. expand every admitted paper of the nearest wave (seeds first, then most linked, then most cited): references
      always; citing papers only for seeds and for papers that are relevant (`score ≥ admit_score_linked`) and not
      hubs (`cited_by ≤ forward_max_cited_by`);
   2. screen every candidate discovered by that wave, best connected first (screening after the whole wave is
      expanded means each candidate is judged with all its links known);
   3. move to the next wave.
3. Stop conditions: `max_core_nodes` (the size of the graph) or **saturation** (no candidate passes the filter, the
   frontier closes by itself). Because waves are processed in order, a graph
   cut by the cap contains the nearest papers, and in the last wave the best connected ones. Admissible papers found
   after the cap stay `candidate`: raising the cap resumes from them (`rescore` treats them the same way, and gives
   precedence to the papers already in the graph).
4. Why no depth limit (removed in 0.2): citation distance is not topical distance. A narrow topic can be exhausted at
   distance 2 while relevant work sits at 3; a broad topic explodes at 2 (×8 per wave has been observed).
   Relevance is the filter's job; size is the cap's. The depth is still tracked, as a drift indicator: `status`
   prints admitted/screened per wave and warns when the rate jumps up (drift) or falls under 2% (saturation).
5. Checkpoint every `checkpoint_minutes`; every run is logged in `runs.csv` and resumes from the saved state.
6. **Refresh** (`--refresh K`): re-downloads the citing papers of the K most central papers whose last refresh is
   older than `--min-age-days`; new papers (flag `fresh`) go through the same filter and are expanded, before the normal waves. This is the maintenance
   mode once the graph is complete, and complete often means at the cap: fresh papers may therefore exceed
   `max_core_nodes` by `limits.refresh_margin` (10%), a bounded total, not 10% per refresh. When the margin is used up,
   `status` says so.
7. **Source errors** on a single paper (HTTP 400, repeated timeouts) do not stop the run: the paper is skipped and
   tried again by the next runs (`errors`, `error_on` on the node); after 3 failed runs it is set aside for 7 days, so
   the graph can still be finished. 5 papers failing in a row mean that the source is down: the run stops with an
   error. References are saved before asking for the citing papers, the heavier request.

Node states: `core`, `candidate`, `rejected` (metadata kept for `rescore`), `unresolved` (no metadata).

## 3b. arXiv preprints

OpenCitations knows who cites a preprint through its DOI (`10.48550/arxiv.ID`) but has no references *of* preprints, and
Crossref does not register them. Without more, preprints are dead ends and are never discovered as citing papers.

- **References of a preprint**: `referenced_works` of OpenAlex, one free lookup per reference to turn ids into DOIs. Part
  of the normal expansion. Compared with Semantic Scholar on a few papers (Dec 2026) it finds about as many.
- **Preprints citing a paper**: Semantic Scholar, one request per paper whose citing papers are wanted. Keyless access is
  shared and often refused (429), so it is an extra step (`preprints_on` on the node) that never blocks: after a refusal
  the run does other work for 60 s, after 5 in a row it gives up until the next run.
- **Preprint and published version**: OpenAlex answers a lookup by arXiv DOI with the published DOI, if there is one. The
  preprint is then merged with it (`status: duplicate`, `same_as`), links included. `seeds add` does the same.
- **Metadata**: OpenAlex, falling back to DataCite. **Seeds**: `seeds search --source arxiv`.

## 4. Relevance filter (`relevance.py`)

Score = Σ weights of matched regex terms; a match in the title counts double; weight-1 terms contribute at most
`weak_cap`; negative weights subtract. A paper is admitted if any of:

- it has a strong term (weight ≥ 2) and score ≥ `admit_score`;
- it is linked to ≥ 2 graph papers, has a strong term and score ≥ `admit_score_linked`;
- it is linked to ≥ `admit_links_any` graph papers and score ≥ 0.

Non-research types (errata, paratext, peer reviews, datasets…) and retracted papers are never admitted.
`rescore` recomputes everything offline after a change, iterating link-based admissions to convergence and
recomputing depths by BFS from the seeds. Why lexical and not embeddings/LLM: zero cost, reproducible, explainable
to the user ("which term let this in?"), and tunable in minutes with `status --samples` and `vocab --contrast`.

## 5. Map (`report.py`)

- **PageRank** (α = 0.85) on the directed graph of admitted papers: centrality within the user's perimeter, not
  global citation counts.
- **Threads**: Louvain (`report.resolution`, seed 42) on a similarity graph = direct citations (weight 1) +
  bibliographic coupling and co-citation (weight 1/(n−1) per shared paper, groups larger than 60 ignored).
  Clusters smaller than `min_cluster_size` go to group 0. Labels: c-TF-IDF on title uni/bigrams; words present in
  > 30% of all titles and `generic_terms` are excluded. Numbering can change between runs.
- `kind`: `review` (OpenAlex type or title pattern), `book` (book/chapter types), `paper`.

Determinism: nodes, edges and title terms are processed in sorted order, so the same graph always gives the same
clusters, numbers and labels (Python randomizes set order per process). This is what lets `threads.yaml` names stick:
each name is stored with the automatic terms of its thread and applied only while they match.

## 5b. 3D animation (`render.py`)

Spring layout in 3D (networkx, fixed seed) on the citation graph, with links inside a thread weighted ×3 so threads
form clouds. Each frame rotates the cloud around the vertical axis with a fixed tilt and a perspective projection
drawn with matplotlib 2D collections (depth sorted, nearer = brighter and bigger): about 1 s per frame for ~4000
papers. Default 96 frames at 10 fps: one turn in ~10 s, ~2 minutes of rendering, a GIF of ~10–12 MB.
Seeds are drawn as white dots. Lines: not every citation (a dense graph turns into fog) but, for each paper, its 2 closest links (same thread first, then most shared neighbours), `--links K` to change. The GIF uses a fixed palette (each hue blended with the surface at 18 opacities, plus grays) so the thread colors stay exact. Colors: the validated 8-hue categorical palette (dark-mode steps),
assigned to the 8 largest threads in fixed order; smaller threads fold into "other threads" (more hues would not be
distinguishable). Runs automatically when a run ends saturated or at the cap (`--no-render` to skip).

## 6. Study plan (`study_plan.py`)

Score = global PageRank, or PageRank personalized on the papers matching `--focus` / `study.focus`.

1. **Orientation**: top reviews/books, with at least a couple from the last 8 years.
2. **Foundations**: top research papers, shown oldest first.
3. **Threads**: top threads by summed score, their key papers oldest first.
4. **Frontier**: papers from the last `recent_years`, by citations inside the graph.

Seeds are excluded by default (the user chose them). Progress from `study/progress.csv` is shown as checkboxes.
The agent skill `litcompass-study` adds the part code cannot do: why each paper matters for *this* project and what
to look for in it, based on abstracts, adapted to the user's stated background.

## 6b. Full text (`fulltext.py`)

`read DOI` lets the agent base its advice on the paper and not only on the abstract. OpenAlex lists the open copies
(one free lookup); up to 4 are tried, published version first, and the text is extracted page by page with pypdf.

- **Right paper?** The list of copies contains mistakes (another paper by the same group, for instance). A copy is
  accepted if the title is on its first two pages; if only most of the words are there it is used as a last resort, with a
  warning; otherwise it is discarded.
- **Pages, not the whole text**: the command prints the outline, then the pages or passages asked for. This keeps the
  conversation small and gives a page number to cite.
- **Storage**: `study/fulltext/<doi>.json`, with its own `.gitignore`. The PDF is not kept.
- **Limits**: no OCR for scanned papers; formulas and tables may be garbled.

## 7. Agent integration

- `AGENTS.md` is the single source of instructions (read natively by Copilot and other agents); `CLAUDE.md` imports
  it with `@AGENTS.md`; `.github/copilot-instructions.md` points to it.
- Skills follow the open Agent Skills format (`SKILL.md` with `name`/`description` frontmatter). Claude Code reads
  `.claude/skills/`; GitHub Copilot (VS Code, CLI, coding agent) reads `.github/skills/` and `.claude/skills/`,
  so one copy serves both. `.github/prompts/*.prompt.md` expose the same workflows as `/` commands in VS Code
  and simply link to the SKILL.md files.

## 7b. Session journal

Agents have no memory between chats, and the user may switch between Claude Code and Copilot. Each project therefore
keeps `DIARY.md` (append-only log, one entry per session) and `WIP.md` (open items and the first step of the next
session, rewritten at every close). `litcompass journal` prints both and creates them if missing (projects created
before this feature); `status` lists the open WIP items. The close procedure is the `litcompass-close` skill,
triggered when the user says they want to close the chat.

## 7c. A starting point, not a shared repository (`research.py`, `repo.py`)

The downloaded folder is reusable: it holds no project, and each research gets a folder of its own, named after its
topic, and from there its own private repository.

- **Two kinds of folder, no marker**: a folder with no project is a starting point, one with a project is a research.
  Nothing to configure, and it stays true when a research is cloned on another computer.
- **The name comes first**: the agent talks about the topic and proposes names before anything is created, because a
  folder cannot be renamed comfortably while a session is open in it, and Claude Code ties chats to the path.
- **`new`** clones the published version (so a research starts up to date even from an old download), next to the starting
  point, detaches it and creates the project with the brief. The clone never comes from the folder in use, which may
  hold other projects. Without network the tool's own files are copied, from a fixed list (`TOOL`).
- **Hand over**: the brief travels in `project.yaml`; the hook in the new folder sees a brief without seeds and tells the
  agent to go on from there.

- **Start**: the `SessionStart` hook (`.claude/settings.json` → `.claude/hooks/session_start.py`, standard library only)
  tells the agent which kind of folder this is, which researches exist next to it and what is missing. In a starting
  point and in a research just created it also supplies the first user message, so the conversation starts by itself where Claude Code supports it (VS Code
  extension, SDK, cloud, `-p`); in the terminal it shows an invitation to type anything. "Starting point" in `AGENTS.md` says
  the same for tools without hooks.
- **Detaching**: `repo setup` renames the original to `upstream` and disables pushing to it.
- **Why projects stay git-ignored** even in a personal repository: the files of the tool remain identical to the
  original, so updates merge without conflicts, and nobody publishes a project by accident. `repo save` adds the files
  with `git add -f`, except PDFs, full texts, GIFs and files over 95 MB, and refuses public repositories.
- **Updates**: an ordinary merge of `upstream`. Copies made with "Use this template" or from a zip have no common history:
  `setup` looks for the original version with the same files as the first commit and records it as an ancestor
  (`merge -s ours`), without touching files. On a conflict the merge is undone and the files are named.
- **Maintainer**: `git config litcompass.role maintainer` in the original's working copy turns off `repo` and the
  automatic conversation; `new` works, so the maintainer's copy is a starting point too.

## 8. Running in the cloud (optional)

`.github/workflows/expand.yml` runs `python -m litcompass run` and commits the results. It needs the project data to
be committed: use it in your own **private** repository, after `repo save`, then enable the schedule in the workflow file.

## 9. Known limits and ideas

- Coverage gaps: no-DOI documents, missing deposited references, OpenCitations update lag (months).
- Preprints of other servers (SSRN, bioRxiv…) are covered only as far as Crossref and OpenCitations know them.
- Thread numbering is not stable across runs; a persistent mapping by overlap would help long-lived projects.
