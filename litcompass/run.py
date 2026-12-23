"""One expansion run of the citation graph.

    python -m litcompass run [--max-minutes N] [--refresh K] [--min-age-days D]

Loop, breadth-first by waves (wave = distance from the seeds):
  1. expand every admitted paper of the nearest wave (references + citing papers from OpenCitations)
     then add the arXiv preprints citing them, unknown to OpenCitations (Semantic Scholar, best effort)
  2. screen every candidate it discovered (metadata + relevance filter), best connected first
  3. move to the next wave
Stops when time is up, when the node cap (limits.max_core_nodes) is hit, or when nothing is left to screen or expand:
"saturated", the relevance filter has closed the frontier. There is no depth limit: the size is set by the cap, the
relevance by the filter. A paper on which the sources fail is skipped and tried again by the next runs; the run stops
with an error only when several papers in a row fail (source down). When the graph is finished (saturated or at the
cap) the 3D animation is rendered.

--refresh K: before the loop, re-download the citing papers of the K most central graph papers whose last
refresh is older than --min-age-days. This is the maintenance mode: once the graph is complete it catches new work.
The new papers are screened and expanded first, and may exceed the node cap by limits.refresh_margin (10%).
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

from .config import Project, node_caps
from .relevance import SKIP_TYPES, Relevance
from .sources import Budget, Http, Sources, SourceError, arxiv_id
from .store import Store, deferred

log = logging.getLogger("litcompass")
MAX_ERRORS_IN_A_ROW = 5   # consecutive papers failing: the source is down, stop
PREPRINT_PAUSE = 60        # seconds without asking for preprints after a refusal (the rest of the run goes on)
MAX_PREPRINT_ERRORS = 5    # refusals in a row: do without preprints until the next run


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class Runner:
    def __init__(self, project: Project, max_minutes: float | None = None, sources: Sources | None = None):
        self.project = project
        self.cfg = project.load_config()
        lim = self.cfg["limits"]
        self.max_core, self.max_fresh = node_caps(self.cfg)
        self.ckpt = float(lim["checkpoint_minutes"])
        self.forward_max = int(lim["forward_max_cited_by"])
        self.budget = Budget(max_minutes if max_minutes is not None else float(lim["max_minutes"]))
        self.src = sources or Sources(Http(self.budget))
        if sources is not None:
            self.src.http.budget = self.budget
        self.rel = Relevance(self.cfg["relevance"])
        self.st = Store.load(project.data_dir)
        self.stats = {"screened": 0, "admitted": 0, "rejected": 0, "expanded": 0, "refreshed": 0, "new_edges": 0}
        self.last_save = time.monotonic()
        self.failed: set[str] = set()   # papers skipped in this run because a source failed on them
        self.errors_in_a_row = 0
        self.use_preprints = self.cfg["arxiv"]
        self.preprint_errors = 0
        self.preprint_resume = 0.0            # monotonic time
        self.no_preprints: set[str] = set()   # papers for which the source failed in this run: asked last

    # ---------- source errors ----------
    def attempt(self, fn, doi: str) -> bool:
        """fn(doi), surviving a source error on this single paper. Raises when too many papers fail in a row."""
        try:
            fn(doi)
        except SourceError as e:
            log.warning("skipped %s: %s", doi, e)
            self.errors_in_a_row += 1
            if self.errors_in_a_row >= MAX_ERRORS_IN_A_ROW:
                raise SourceError(f"{self.errors_in_a_row} papers in a row failed, source down? Last: {e}") from e
            return False
        self.errors_in_a_row = 0
        return True

    def step(self, action: str, doi: str):
        """Screen or expand one paper, keeping count of its failures across runs."""
        n = self.st.nodes[doi]
        n["errors"], n["error_on"] = n.get("errors", 0) + 1, today()   # stays if the attempt fails, even if it raises
        self.failed.add(doi)
        if self.attempt(self.screen if action == "screen" else self.expand, doi):
            del n["errors"], n["error_on"]
            self.failed.discard(doi)

    # ---------- seeds ----------
    def reopen_preprints(self):
        """Preprints expanded by versions that could not get their references: expand them again."""
        for d, n in self.st.nodes.items():
            if arxiv_id(d) and n.get("expanded") and not n.get("arxiv_refs"):
                n["expanded"] = False

    def init_seeds(self):
        if not self.cfg["seeds"]:
            raise SourceError("no seeds in project.yaml: add some with `python -m litcompass seeds add DOI`")
        for s in self.cfg["seeds"]:
            doi = str(s["doi"]).lower()
            n = self.st.nodes.setdefault(doi, {"doi": doi, "added": today()})
            if n.get("status") != "core":
                n.update(status="core", expanded=False)
                self.st.count_core += 1
            n.pop("same_as", None)
            n.update(seed=True, depth=0, note=s.get("note", ""))
            if not n.get("title"):
                self.attempt(self.fetch_seed, doi)

    def fetch_seed(self, doi: str):
        if not self.fetch_meta(self.st.nodes[doi]):
            log.warning("seed %s: no metadata found (check the DOI)", doi)

    def fetch_meta(self, n: dict) -> bool:
        m = self.src.metadata(n["doi"])
        if not m:
            return False
        n.update(m)
        self.rel.rescore_node(n)
        return True

    # ---------- wave scheduling ----------
    def next_step(self) -> tuple[str | None, list[str]]:
        """Breadth-first by waves. A wave is fully expanded, then all the candidates it discovered are screened
        (best connected first), then the next wave is expanded.
        Returns ("expand"|"preprints"|"screen"|None, DOIs)."""
        exp, cands, pre = [], [], []
        for doi, n in self.st.nodes.items():
            s = n.get("status")
            if doi in self.failed or deferred(n):
                continue
            if s == "core" and not n.get("expanded"):
                exp.append((n.get("depth", 0), not n.get("seed"), -self.st.core_links(doi),
                            -(n.get("cited_by") or 0), doi))
            elif s == "core" and self.wants_preprints(n):
                pre.append((doi in self.no_preprints, n.get("depth", 0), -(n.get("cited_by") or 0), doi))
            elif s == "candidate":
                links = self.st.core_links(doi)
                if links:
                    cands.append((n.get("depth", 99), -links, doi))
        d_exp = min(e[0] for e in exp) if exp else float("inf")
        d_cand = min(c[0] for c in cands) if cands else float("inf")
        if time.monotonic() < self.preprint_resume and (cands or exp):
            pre = []
        d_pre = min(p[1] for p in pre) if pre else float("inf")
        if cands and d_cand <= min(d_exp, d_pre):
            return "screen", [c[2] for c in sorted(c for c in cands if c[0] == d_cand)[:50]]
        if pre and d_pre < d_exp:
            return "preprints", [p[3] for p in sorted(p for p in pre if p[1] == d_pre)[:10]]
        if exp:
            return "expand", [e[4] for e in sorted(e for e in exp if e[0] == d_exp)[:10]]
        return None, []

    def screen(self, doi: str):
        n = self.st.nodes[doi]
        if n.get("meta_src"):          # metadata already known (e.g. held back by the node cap)
            self.rel.rescore_node(n)
        elif not self.fetch_meta(n):
            n["status"] = "unresolved"
        self.stats["screened"] += 1
        if n["status"] == "unresolved":
            return
        published = n.pop("published_doi", None)
        if published:
            n = self.st.merge(doi, published)
            if n["status"] == "core" or (n["status"] == "rejected"
                                         and not self.rel.admissible(n, self.st.core_links(published))):
                return
        self.decide(n)

    def decide(self, n: dict):
        if self.rel.admissible(n, self.st.core_links(n["doi"])):
            if self.st.count_core >= (self.max_fresh if n.get("fresh") else self.max_core):
                n["status"] = "candidate"   # admissible but over the cap: stays pending until the cap is raised
                return
            n.update(status="core", expanded=False, admitted=today(),
                     depth=self.st.core_depth(n["doi"]) or n.get("depth", 1))
            self.st.count_core += 1
            self.stats["admitted"] += 1
        else:
            n["status"] = "rejected"   # metadata and abstract stay: `rescore` needs them if the filter changes
            self.stats["rejected"] += 1

    # ---------- expansion ----------
    def wants_forward(self, n: dict) -> bool:
        """Download citing papers only for seeds and for relevant, non-hub papers."""
        return bool(n.get("seed") or (n.get("score", 0) >= self.cfg["relevance"]["admit_score_linked"]
                                      and (n.get("cited_by") or 0) <= self.forward_max))

    def _attach(self, doi: str, found: list[tuple[str, str]], fresh: bool = False):
        d = self.st.nodes[doi].get("depth", 0)
        touched = set()
        for citing, cited in found:
            citing, cited = self.st.resolve(citing), self.st.resolve(cited)
            if citing == cited:
                continue
            other = cited if citing == doi else citing
            if self.st.add_edge(citing, cited):
                self.stats["new_edges"] += 1
            o = self.st.nodes.get(other)
            if o is None:
                self.st.nodes[other] = {"doi": other, "status": "candidate", "depth": d + 1, "added": today()}
                if fresh:
                    self.st.nodes[other]["fresh"] = True   # found by a refresh: may use the margin over the cap
            else:
                if o.get("status") in ("candidate", "rejected"):
                    o["depth"] = min(o.get("depth", 99), d + 1)
                touched.add(other)
        # a rejected paper that is now linked to more graph papers can come back in
        for o in touched:
            on = self.st.nodes[o]
            if on.get("status") == "rejected" and on.get("title") is not None \
                    and self.rel.admissible(on, self.st.core_links(o)):
                self.decide(on)

    def expand(self, doi: str):
        n = self.st.nodes[doi]
        refs = [(doi, r) for r in self.src.references(doi)]
        self._attach(doi, refs)        # kept even if the citing papers (heavier request) fail
        forward = self.wants_forward(n)
        cites = [(c, doi) for c in self.src.citations(doi)] if forward else []
        self._attach(doi, cites)
        if arxiv_id(doi):
            n["arxiv_refs"] = True
        n.update(expanded=True, expanded_on=today(), forward=forward, n_refs=len(refs), n_cites=len(cites))
        if forward:
            n["refreshed_on"] = today()
        self.stats["expanded"] += 1

    # ---------- arXiv preprints ----------
    def wants_preprints(self, n: dict) -> bool:
        return bool(self.use_preprints and n.get("expanded") and not n.get("preprints_on")
                    and self.wants_forward(n))

    def preprints(self, doi: str, fresh: bool = False):
        """Add the arXiv preprints citing a paper. An extra: a failure never blocks the run nor counts against the paper,
        which is asked again after a pause, or by the next run."""
        n = self.st.nodes[doi]
        wait = self.preprint_resume - time.monotonic()
        if wait > 0:
            log.info("waiting %.0fs before asking Semantic Scholar again", wait)
            time.sleep(min(wait, max(self.budget.deadline - time.monotonic(), 0)))   # nothing else left to do
            if self.budget.expired():
                return
        try:
            citing = self.src.preprint_citations(doi)
        except SourceError as e:
            self.no_preprints.add(doi)
            self.preprint_errors += 1
            self.preprint_resume = time.monotonic() + PREPRINT_PAUSE
            log.info("preprints citing %s not available now: %s", doi, e)
            if self.preprint_errors >= MAX_PREPRINT_ERRORS:
                self.use_preprints = False
                log.warning("Semantic Scholar is not answering: going on without the citing preprints, "
                            "the next run asks again")
            return
        self.preprint_errors = 0
        self._attach(doi, [(c, doi) for c in citing], fresh)
        n["preprints_on"] = today()

    # ---------- maintenance ----------
    def refresh(self, k: int, min_age_days: int):
        import networkx as nx
        G = self.st.core_digraph()
        if not G.number_of_nodes():
            return
        pr = nx.pagerank(G) if G.number_of_edges() else {d: 1.0 for d in G}
        limit = (datetime.now(timezone.utc) - timedelta(days=min_age_days)).strftime("%Y-%m-%d")
        todo = [d for d in sorted(pr, key=lambda d: -pr[d])
                if self.st.nodes[d].get("expanded") and self.wants_forward(self.st.nodes[d])
                and (self.st.nodes[d].get("refreshed_on") or self.st.nodes[d].get("expanded_on") or "") <= limit][:k]
        log.info("refresh: %d papers", len(todo))
        for doi in todo:
            if self.budget.expired():
                break
            self.attempt(self.refresh_one, doi)
            self.maybe_checkpoint()
        # also the papers left behind by previous runs: at the node cap the main loop never gets to them
        for doi in [d for d in sorted(pr, key=lambda d: -pr[d]) if self.wants_preprints(self.st.nodes[d])][:k]:
            if self.budget.expired() or not self.use_preprints:
                break
            self.preprints(doi, fresh=True)
            self.maybe_checkpoint()

    def refresh_one(self, doi: str):
        self._attach(doi, [(c, doi) for c in self.src.citations(doi)], fresh=True)
        self.st.nodes[doi].pop("preprints_on", None)   # ask again for the preprints citing it
        self.st.nodes[doi]["refreshed_on"] = today()
        self.stats["refreshed"] += 1

    def add_fresh(self):
        """Screen the papers found by a refresh, best connected first, and expand the admitted ones. They come before
        the normal waves and may exceed the node cap by the margin: otherwise a full graph would never get new work."""
        todo = [d for d, n in self.st.nodes.items() if n.get("fresh") and not deferred(n)
                and (n.get("status") == "candidate" or (n.get("status") == "core" and not n.get("expanded")))]
        for doi in sorted(todo, key=lambda d: (-self.st.core_links(d), d)):
            for action, status in (("screen", "candidate"), ("expand", "core")):
                if self.budget.expired():
                    return
                n = self.st.nodes[doi]
                if doi in self.failed or n.get("status") != status:
                    continue
                if status == "candidate" and self.st.count_core >= self.max_fresh:
                    continue
                self.step(action, doi)
            self.maybe_checkpoint()

    # ---------- loop ----------
    def maybe_checkpoint(self):
        if time.monotonic() - self.last_save > self.ckpt * 60:
            self.st.save()
            self.last_save = time.monotonic()
            log.info("checkpoint: %s | core=%d req=%d %.1f min", self.stats, self.st.count_core,
                     self.budget.requests, self.budget.elapsed_min())

    def run(self, refresh: int = 0, min_age_days: int = 30) -> str:
        reason = "saturated"   # nothing left to screen or expand: the filter has closed the frontier
        try:
            self.reopen_preprints()
            self.init_seeds()
            if refresh:
                self.refresh(refresh, min_age_days)
                self.add_fresh()
            while True:
                if self.budget.expired():
                    reason = "time"
                    break
                if self.st.count_core >= self.max_core:
                    reason = "max_core_nodes"   # candidates stay pending: raise the cap to continue
                    break
                action, dois = self.next_step()
                if action is None:
                    n_failed = sum(1 for d in self.failed if not deferred(self.st.nodes[d]))
                    if n_failed:
                        reason = f"incomplete: {n_failed} papers skipped after source errors, run again"
                    break
                for doi in dois:
                    if action == "preprints":
                        if self.use_preprints and (doi == dois[0] or time.monotonic() >= self.preprint_resume):
                            self.preprints(doi)
                    else:
                        self.step(action, doi)
                    if self.budget.expired() or self.st.count_core >= self.max_core:
                        break
                self.maybe_checkpoint()
        except SourceError as e:
            log.error("run stopped: %s", e)
            reason = f"error: {e}"
        finally:
            self.st.save()
            row = {"date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "minutes": round(self.budget.elapsed_min(), 1), "requests": self.budget.requests,
                   **self.stats, "core_total": self.st.count("core"),
                   "candidates": self.st.count("candidate"), "rejected_total": self.st.count("rejected"),
                   "edges_total": len(self.st.edges), "stop": reason}
            self.st.log_run(row)
            log.info("end of run: %s", row)
        return reason


def cmd(project: Project, args):
    reason = Runner(project, args.max_minutes).run(refresh=args.refresh, min_age_days=args.min_age_days)
    print(f"run finished: {reason}")
    if not args.no_report:
        from . import report
        report.build_report(project)
        if reason in ("saturated", "max_core_nodes") and not getattr(args, "no_render", False):
            # end of the research: draw the graph
            try:
                from . import render
                render.render(project)
            except ImportError as e:
                print(f"3D animation skipped ({e}): `python -m pip install --user matplotlib`, "
                      "then `python -m litcompass render`")
