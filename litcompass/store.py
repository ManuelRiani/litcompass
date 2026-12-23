"""Graph state as plain text files, readable and diffable in git.

data/nodes.jsonl  one paper per line (DOI as key), sorted by DOI
data/edges.csv    citing,cited  (edges discovered while expanding graph papers)
data/runs.csv     run log

Node status: core (admitted to the graph) | candidate (discovered, not yet screened) | rejected | unresolved (no metadata)
| duplicate (preprint of a paper stored under its published DOI, `same_as`)
"""
from __future__ import annotations

import csv
import json
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone

MAX_ERRORS = 3         # after this many failed runs a paper is set aside...
RETRY_AFTER_DAYS = 7   # ...and tried again only after this many days


def deferred(n: dict) -> bool:
    """The sources keep failing on this paper: skip it for a while, so that the graph can be finished."""
    limit = (datetime.now(timezone.utc) - timedelta(days=RETRY_AFTER_DAYS)).strftime("%Y-%m-%d")
    return n.get("errors", 0) >= MAX_ERRORS and n.get("error_on", "") > limit


class Store:
    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.nodes: dict[str, dict] = {}
        self.edges: set[tuple[str, str]] = set()
        self.nbrs: dict[str, set[str]] = defaultdict(set)
        self.count_core = 0

    # ---------- I/O ----------
    @classmethod
    def load(cls, data_dir: str) -> "Store":
        st = cls(data_dir)
        p = os.path.join(data_dir, "nodes.jsonl")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        n = json.loads(line)
                        st.nodes[n["doi"]] = n
        p = os.path.join(data_dir, "edges.csv")
        if os.path.exists(p):
            with open(p, encoding="utf-8", newline="") as f:
                for row in csv.DictReader(f):
                    st._link(row["citing"], row["cited"])
        st.count_core = st.count("core")
        return st

    def save(self):
        os.makedirs(self.data_dir, exist_ok=True)
        tmp = os.path.join(self.data_dir, "nodes.jsonl.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for doi in sorted(self.nodes):
                f.write(json.dumps(self.nodes[doi], ensure_ascii=False, sort_keys=True) + "\n")
        os.replace(tmp, os.path.join(self.data_dir, "nodes.jsonl"))
        tmp = os.path.join(self.data_dir, "edges.csv.tmp")
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(["citing", "cited"])
            w.writerows(sorted(self.edges))
        os.replace(tmp, os.path.join(self.data_dir, "edges.csv"))

    def log_run(self, row: dict):
        os.makedirs(self.data_dir, exist_ok=True)
        p = os.path.join(self.data_dir, "runs.csv")
        new = not os.path.exists(p)
        with open(p, "a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(row), lineterminator="\n")
            if new:
                w.writeheader()
            w.writerow(row)

    def runs(self) -> list[dict]:
        p = os.path.join(self.data_dir, "runs.csv")
        if not os.path.exists(p):
            return []
        with open(p, encoding="utf-8") as f:
            return list(csv.DictReader(f))

    # ---------- graph ----------
    def _link(self, citing: str, cited: str):
        self.edges.add((citing, cited))
        self.nbrs[citing].add(cited)
        self.nbrs[cited].add(citing)

    def add_edge(self, citing: str, cited: str) -> bool:
        if citing == cited or (citing, cited) in self.edges:
            return False
        self._link(citing, cited)
        return True

    def resolve(self, doi: str) -> str:
        """The DOI under which a paper is stored: the published one, for a preprint merged with it."""
        return self.nodes.get(doi, {}).get("same_as") or doi

    def merge(self, preprint: str, published: str) -> dict:
        """The same work under two DOIs: move links and metadata of the preprint to the published version."""
        old = self.nodes[preprint]
        new = self.nodes.setdefault(published, {"doi": published, "status": "candidate", "depth": old.get("depth", 1),
                                                "added": old.get("added", "")})
        if not new.get("meta_src"):
            new.update({k: v for k, v in old.items() if k not in new and k not in ("errors", "error_on", "seed")})
        for o in self.nbrs.pop(preprint, set()):
            self.nbrs[o].discard(preprint)
            for a, b in ((preprint, o), (o, preprint)):
                if (a, b) in self.edges:
                    self.edges.discard((a, b))
                    self.add_edge(published if a == preprint else a, published if b == preprint else b)
        self.nodes[preprint] = {"doi": preprint, "status": "duplicate", "same_as": published,
                                "added": old.get("added", "")}
        return new

    def is_core(self, doi: str) -> bool:
        return self.nodes.get(doi, {}).get("status") == "core"

    def core(self) -> set[str]:
        return {d for d, n in self.nodes.items() if n.get("status") == "core"}

    def core_links(self, doi: str) -> int:
        return sum(1 for d in self.nbrs.get(doi, ()) if self.is_core(d))

    def core_depth(self, doi: str) -> int | None:
        ds = [self.nodes[d].get("depth", 0) for d in self.nbrs.get(doi, ()) if self.is_core(d)]
        return min(ds) + 1 if ds else None

    def count(self, status: str) -> int:
        return sum(1 for n in self.nodes.values() if n.get("status") == status)

    def waves(self) -> list[dict]:
        """Per expansion wave (distance from the seeds): admitted, rejected, pending, expanded, admission rate."""
        from collections import defaultdict
        w = defaultdict(lambda: {"core": 0, "rejected": 0, "candidate": 0, "unresolved": 0, "expanded": 0})
        for n in self.nodes.values():
            d = n.get("depth")
            if d is None or n.get("status") not in ("core", "rejected", "candidate", "unresolved"):
                continue
            w[d][n["status"]] += 1
            if n.get("status") == "core" and n.get("expanded"):
                w[d]["expanded"] += 1
        out = []
        for d in sorted(w):
            r = w[d]
            screened = r["core"] + r["rejected"]
            out.append({"wave": d, **r, "screened": screened,
                        "rate": (r["core"] / screened) if screened else None})
        return out

    def core_digraph(self):
        import networkx as nx
        core = self.core()
        G = nx.DiGraph()   # sorted: node order drives Louvain and the layout, which must not vary between runs
        G.add_nodes_from(sorted(core))
        G.add_edges_from(sorted((a, b) for a, b in self.edges if a in core and b in core))
        return G
