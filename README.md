# litcompass

**Map the literature around your project, then get told what to study, in what order.**

You describe your project. litcompass starts from a handful of seed papers, follows citations in both directions,
keeps only what is relevant to you, and turns the resulting citation graph into:

- a **map** of the field: foundational papers, research threads, recent work (`reports/overview.md`);
- a **study plan**: orientation → foundations → threads → frontier, with progress tracking (`reports/study_plan.md`);
- **reading lists** by thread or by topic, ranked by (personalized) PageRank, with open-access links when known.

It is designed to be driven by an AI coding agent: open the folder in **Claude Code** or **VS Code with GitHub
Copilot**, say what you are working on, and the agent runs the setup interview, finds and verifies seeds, builds the
relevance filter from real vocabulary, tunes it with you, and turns the plan into study advice.

**Zero cost, no keys.** [OpenCitations](https://opencitations.net) for the citation graph,
[OpenAlex](https://openalex.org) only for free single-paper lookups (metadata, abstract, open-access link, references of
preprints), [Crossref](https://www.crossref.org) for fallback metadata and seed search, [arXiv](https://arxiv.org),
[Semantic Scholar](https://www.semanticscholar.org) and [DataCite](https://datacite.org) for arXiv preprints. No LLM API
calls in the code, no paid endpoints. Full texts are read one at a time, only from open-access copies.

## Start here

This repository is a **starting point** that you keep and use again: each time you want to explore a topic, you talk
about it here and get a **new folder, named after that research**, where the work goes on. Nothing you do goes back to
this repository.

1. **Download it once**: *Code → Download ZIP* on this page, then extract it where you keep your work (no GitHub account
   needed), or `git clone https://github.com/ManuelRiani/litcompass`.
2. **Open the litcompass folder** with one of these:

   | Tool | How the conversation starts |
   |---|---|
   | Claude Code in VS Code | open a new conversation: Claude speaks first |
   | Claude Code in the app or in the terminal | open the folder, accept to trust it, type anything (even "hi") |
   | GitHub Copilot (VS Code, agent mode) | Copilot Chat → Agent → `/litcompass-setup` |
   | Other agents | ask them to follow `AGENTS.md` |

3. **Say what you want to research.** After a couple of questions the agent proposes some names, you choose, and it creates
   the folder next to this one.
4. **Open the new folder** in the same way as in step 2 (in the app or in VS Code: a new session on that folder; in the
   terminal: `cd` there, then `claude`). The first chat ends here: each research has its own folder, its own chats and its
   own memory. The agent tells you the path and how to do it. There it already knows the topic: it completes the interview, finds the starting papers
   and lets you choose, then builds the map. You do not need to type commands.
5. **Another topic, months later?** Open the litcompass folder again and ask for a new research.

```
AI_Systems/
  litcompass/                   the starting point: always clean, always reusable
  urban-green-cooling/          a research
  perovskite-stability/         another research
```

You need [Python 3.10+](https://www.python.org/downloads/) and, to save your work, [git](https://git-scm.com/downloads).

**Your own repositories.** Each research folder is detached from this repository and, if you want, gets a **private** one on
your GitHub account (with the [GitHub CLI](https://cli.github.com), or in one you create). The research is saved there
at the end of each session, without PDFs and full texts. Without GitHub everything stays on your computer.
**Updates:** new researches start from the latest version. In an existing one ask "update litcompass": the tool is updated,
your research is not touched.

## What the agent can do

Four workflows ship with the repo, as [agent skills](https://agentskills.io) in `.claude/skills/` (read by both
Claude Code and Copilot) and as VS Code prompt files in `.github/prompts/`:

| Skill | What it does |
|---|---|
| `/litcompass-setup` | New research: topic → name → its own folder; there, interview → project brief → verified seeds → relevance vocabulary → pilot run → first tuning |
| `/litcompass-build` | Continue building, status, filter tuning with samples, caps, monthly refresh |
| `/litcompass-study` | Study plan tailored to your goals and background, reading lists, Q&A with DOIs, progress |
| `/litcompass-close` | End of session: appends to the project's `DIARY.md`, rewrites `WIP.md` for the next chat |

Each project keeps a **journal**: `DIARY.md` (what was done, session by session) and `WIP.md` (what is open and how
the next session starts). Agents read WIP.md when a session starts and update both when you say you want to close
the chat, so a new chat, in Claude Code or Copilot, picks up where the last one stopped.

The agent instructions (`AGENTS.md`, imported by `CLAUDE.md` and referenced by `.github/copilot-instructions.md`)
forbid the agent from inventing papers: every DOI comes from a search result or from you, and every statement
about a paper cites its DOI and whether it comes from the abstract or only the metadata.

### On a work PC

No admin rights are needed: `python -m pip install --user -r requirements.txt` (use `py` if `python` is not found; behind
a company package mirror, use its index as usual). HTTPS proxies are supported through the system's certificates.

## Quick start without an agent

```bash
python -m litcompass new my-topic --title "My topic"            # creates ../my-topic
cd ../my-topic
python -m litcompass seeds search "your topic keywords" --sort cited
python -m litcompass seeds add 10.xxxx/yyyy 10.xxxx/zzzz      # verified before being written
# edit projects/my-topic/project.yaml: description and relevance.terms (see the comments in the file)
python -m litcompass vocab --from seeds                        # words that really occur in your seeds
python -m litcompass check --fetch                             # do your seeds pass your own filter?
python -m litcompass run --max-minutes 15                      # repeat until `status` says complete
python -m litcompass status --samples 10                       # review admitted / rejected samples
python -m litcompass study-plan                                # -> projects/my-topic/reports/study_plan.md
python -m litcompass read 10.xxxx/yyyy                         # full text, if open access: outline, --pages, --find
python -m litcompass mark 10.xxxx/yyyy --as read               # track progress
```

`pip install -e .` also gives you a `litcompass` command. All commands: `python -m litcompass --help`.

## How it works

1. **Seeds** (`project.yaml → seeds`) enter the graph at depth 0.
2. The graph grows **in waves** (distance from the seeds), nearest wave first: every admitted paper of a wave is
   **expanded** (its references and, if it is relevant and not a mega-hub, its citing papers), then every paper it
   discovered is screened, then the next wave starts.
3. Every discovered paper is **screened** by a deterministic filter: weighted regex terms on title and abstract
   (title counts double, negative weights for off-topic fields), combined with how many graph papers it is linked
   to. A rejected paper can come back later if it becomes well connected.
4. It stops at `max_core_nodes` papers (the size you want) or when the filter admits nothing more at the frontier
   (*saturated*). There is no depth limit: size is set by the cap, relevance by the filter. `status` shows the
   admission rate per wave, to spot topic drift. Runs are resumable.
5. **Report**: PageRank for importance, Louvain clustering on direct citation + bibliographic coupling +
   co-citation for research threads, labels from distinctive title terms.
6. **3D animation**: when the graph is finished, `render` draws it as a rotating 3D force layout (an
   Obsidian-like graph view, as a GIF): one dot per paper, colored by thread, sized by citations inside the graph,
   seeds in white, the most central papers labelled, the threads listed at the side. Give the threads readable names
   with `threads set K "Name"` (the agent proposes them).
7. **Study plan**: reviews/books for orientation, the most central papers in chronological order, the key papers of
   each thread, and the recent papers the graph already cites most. `--focus REGEX` bends everything towards a
   sub-topic with personalized PageRank.

Details and design rationale: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Your data

Each project lives in `projects/<slug>/`. The folder is git-ignored, so your topics do not end up in a public copy by
mistake; `python -m litcompass repo save` adds it to your private repository. Set `LITCOMPASS_HOME` to keep projects
elsewhere, e.g. in a synced folder (then `repo save` does not cover them).

| File | Content |
|---|---|
| `project.yaml` | brief, seeds, relevance filter, limits — the only file you (or your agent) edit |
| `DIARY.md` · `WIP.md` | session journal: what was done, what is open (written by the agent at every close) |
| `reports/overview.md` | the map |
| `reports/study_plan.md` | the study plan, with checkboxes |
| `reports/graph3d.gif` · `graph3d.png` | rotating 3D view of the graph, and a still |
| `threads.yaml` | readable names of the research threads |
| `exports/core_papers.csv` · `exports/core.graphml` | table and graph for Excel, Gephi, Cytoscape, networkx |
| `data/` | all papers seen (admitted, rejected, pending) and all citations — managed by the code |
| `study/progress.csv` | what you read, with notes |
| `study/fulltext/` | texts of the open-access papers opened with `read` (never put in git) |

Optional environment variables: `CONTACT_EMAIL` (added to the User-Agent and Crossref requests: polite and
faster), `OPENCITATIONS_TOKEN` (free token, higher limits), `OPENALEX_API_KEY` (free key; lookups are free anyway),
`SEMANTIC_SCHOLAR_API_KEY` (free key on request: fewer refusals when looking for preprints).

An example project, with real seed papers and a first-draft filter, is in
[`examples/urban-green-cooling/`](examples/urban-green-cooling/project.yaml).

## Limits

- Coverage is that of OpenCitations and Crossref: papers without a DOI (many theses, some books) and references not deposited by publishers are missed. OpenCitations lags a few months.
- arXiv preprints are covered (`arxiv: false` in `project.yaml` to do without). Which preprints cite a paper comes from
  Semantic Scholar, which without a key sometimes refuses: those papers are asked again later, `status` counts them.
- Abstracts are missing for part of the literature (publishers that do not deposit them): those papers are judged
  on title and links only.
- `read` needs an open-access PDF that the site lets programs download: paywalled papers and some publishers' sites are
  out (`--file` takes a PDF you have). Formulas and tables may come out garbled.
- The filter is lexical: it needs a few tuning rounds, which is what the agent workflow is for.

## License

MIT. Data retrieved from OpenCitations, OpenAlex (CC0), Crossref, arXiv, Semantic Scholar and DataCite follows their terms.
