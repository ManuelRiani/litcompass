"""Offline tests: a fake citation network replaces the web sources."""
from __future__ import annotations

import os

import pytest
import yaml

from litcompass import config, progress, report, rescore, study_plan
from litcompass.relevance import Relevance
from litcompass.run import Runner
from litcompass.seeds import add_to_yaml, remove_from_yaml
from litcompass.sources import Budget, SourceError, normalize_doi

REL = {"weak_cap": 3, "admit_score": 10, "admit_score_linked": 6, "admit_links_any": 5,
       "terms": {3: ["widget"], 2: ["gizmo"], 1: ["device"], -3: ["banana"]}}


class FakeHttp:
    def __init__(self):
        self.budget = Budget(10)


class FakeSources:
    """A tiny literature: s1 (seed) cites a1..a4; b1..b3 cite s1; x1 is off-topic; review r1 cites a1, a2."""

    META = {
        "10.1/s1": ("Widget theory", 2010, "article"),
        "10.1/a1": ("Early widget experiments", 1990, "article"),
        "10.1/a2": ("Gizmo widget coupling", 1995, "article"),
        "10.1/a3": ("Widget measurement methods", 2000, "article"),
        "10.1/a4": ("Banana ripening", 2001, "article"),
        "10.1/b1": ("Widget design rules", 2021, "article"),
        "10.1/b2": ("Widget arrays", 2023, "article"),
        "10.1/b3": ("A review of widget technology", 2024, "review"),
        "10.1/r1": ("Widget gizmo devices: a survey", 2015, "article"),
    }
    REFS = {"10.1/s1": ["10.1/a1", "10.1/a2", "10.1/a3", "10.1/a4"], "10.1/b1": ["10.1/a1", "10.1/a2", "10.1/s1"],
            "10.1/b2": ["10.1/a1", "10.1/b1", "10.1/s1"], "10.1/b3": ["10.1/s1", "10.1/b1", "10.1/b2", "10.1/a3"],
            "10.1/r1": ["10.1/a1", "10.1/a2"], "10.1/a2": ["10.1/a1"], "10.1/a3": ["10.1/a1", "10.1/a2"]}

    def __init__(self):
        self.http = FakeHttp()

    def references(self, doi):
        return list(self.REFS.get(doi, []))

    def citations(self, doi):
        return sorted(c for c, rs in self.REFS.items() if doi in rs)

    def metadata(self, doi):
        if doi not in self.META:
            return None
        t, y, ty = self.META[doi]
        return {"title": t, "year": y, "type": ty, "venue": "J. Widgets", "authors": ["Ann Author"], "cited_by": 10,
                "retracted": False, "abstract": "", "topic": "", "subfield": "", "oa_url": "", "openalex": "",
                "meta_src": "fake"}


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("LITCOMPASS_HOME", str(tmp_path))
    p = config.create("demo", "Demo project", "Widgets.")
    cfg = yaml.safe_load(open(p.config_path))
    cfg["seeds"] = [{"doi": "10.1/s1", "note": "seed"}]
    cfg["relevance"] = REL
    cfg["report"]["min_cluster_size"] = 2
    yaml.safe_dump(cfg, open(p.config_path, "w"))
    return p


def test_normalize_doi():
    assert normalize_doi("https://doi.org/10.1109/ABC.2020.1") == "10.1109/abc.2020.1"
    assert normalize_doi("doi:10.1234/x.") == "10.1234/x"
    assert normalize_doi("not a doi") is None


def test_relevance_title_counts_double():
    r = Relevance(REL)
    assert r.score("widget", "")[0] == 6
    assert r.score("", "widget")[0] == 3
    assert r.score("widget banana", "")[0] == 0
    assert r.score("device device", "device")[0] == 2   # weak terms count once, title double, capped at weak_cap


def test_seed_yaml_editing_keeps_comments():
    txt = "project:\n  title: x\n# keep me\nseeds: []\n\nlimits:\n  max_depth: 2\n"
    out = add_to_yaml(txt, [("10.1/a", 'say "hi"')])
    assert "# keep me" in out and yaml.safe_load(out)["seeds"] == [{"doi": "10.1/a", "note": "say 'hi'"}]
    out = add_to_yaml(out, [("10.1/b", "")])
    assert [s["doi"] for s in yaml.safe_load(out)["seeds"]] == ["10.1/a", "10.1/b"]
    out, ok = remove_from_yaml(out, "10.1/a")
    assert ok and [s["doi"] for s in yaml.safe_load(out)["seeds"]] == ["10.1/b"]
    out, ok = remove_from_yaml(out, "10.1/b")
    assert ok and yaml.safe_load(out)["seeds"] == []
    assert yaml.safe_load(out)["limits"]["max_depth"] == 2


def test_full_pipeline(project):
    reason = Runner(project, 1, sources=FakeSources()).run()
    assert reason == "saturated"
    from litcompass.store import Store
    st = Store.load(project.data_dir)
    core = st.core()
    assert {"10.1/s1", "10.1/a1", "10.1/b1"} <= core
    assert "10.1/a4" not in core                      # off-topic (negative term)
    assert st.nodes["10.1/s1"]["seed"]

    assert report.build_report(project, quiet=True)
    rows = report.load_table(project)
    assert rows and {r["kind"] for r in rows} >= {"paper", "review"}

    progress.save(project, {"10.1/a1": {"doi": "10.1/a1", "status": "read", "date": "2026-01-01", "note": ""}})
    text = study_plan.build_plan(project)
    assert "## 1. Orientation" in text and "[x]" in text
    assert os.path.exists(project.path("reports", "study_plan.md"))

    # tightening the filter offline removes papers, loosening brings them back
    cfg = yaml.safe_load(open(project.config_path))
    cfg["relevance"]["admit_score"] = 99
    cfg["relevance"]["admit_score_linked"] = 99
    cfg["relevance"]["admit_links_any"] = 99
    yaml.safe_dump(cfg, open(project.config_path, "w"))
    n_core, gained, lost = rescore.rescore(project)
    assert n_core == 1 and lost > 0                   # only the seed survives


def _set_limits(project, **lim):
    cfg = yaml.safe_load(open(project.config_path))
    cfg["limits"].update(lim)
    yaml.safe_dump(cfg, open(project.config_path, "w"))


def test_waves_saturate(project):
    assert Runner(project, 1, sources=FakeSources()).run() == "saturated"
    from litcompass.store import Store
    st = Store.load(project.data_dir)
    waves = {w["wave"]: w for w in st.waves()}
    assert waves[0]["core"] == 1 and all(w["candidate"] == 0 for w in waves.values())
    assert "10.1/a4" not in st.core()


def test_node_cap_keeps_admissible_papers_pending(project):
    _set_limits(project, max_core_nodes=3)
    assert Runner(project, 1, sources=FakeSources()).run() == "max_core_nodes"
    from litcompass.store import Store
    st = Store.load(project.data_dir)
    assert st.count("core") == 3
    # nearest wave first: everything admitted is a direct neighbour of the seed
    assert all(st.nodes[d].get("depth", 0) <= 1 for d in st.core())
    # raising the cap resumes from the pending papers
    _set_limits(project, max_core_nodes=100)
    assert Runner(project, 1, sources=FakeSources()).run() == "saturated"
    assert Store.load(project.data_dir).count("core") > 3


def test_journal_files(project):
    from litcompass import journal
    assert os.path.exists(project.path("DIARY.md")) and os.path.exists(project.path("WIP.md"))
    assert journal.open_items(project)                       # template has a first step
    with open(project.path("DIARY.md"), "a", encoding="utf-8") as f:
        f.write("\n## 2026-11-16 — first\n- Done: a\n\n## 2026-11-17 — second\n- Done: b\n")
    assert journal.last_entries(project, 1).startswith("## 2026-11-17")
    os.remove(project.path("WIP.md"))
    assert journal.ensure(project) == [project.path("WIP.md")]


def test_threads_and_render(project):
    Runner(project, 1, sources=FakeSources()).run()
    report.build_report(project, quiet=True)
    from litcompass import render, threads
    th = [t for t in threads.summary(project) if t["cluster"] > 0]
    assert th
    threads.save(project, {th[0]["terms"]: "Widget core"})
    table = project.path("exports", "core_papers.csv")     # same timestamp, as when written in the same clock tick
    os.utime(threads.path(project), ns=(os.stat(table).st_mtime_ns,) * 2)
    rows = report.load_table(project)                      # threads.yaml is not older: table is rebuilt
    assert any(r["cluster_name"] == "Widget core" for r in rows)
    out = render.render(project, frames=3, quiet=True, lang="it")
    assert out and os.path.getsize(out) > 0 and os.path.exists(project.path("reports", "graph3d.png"))


# ---------- robustness ----------
def _store(project):
    from litcompass.store import Store
    return Store.load(project.data_dir)


class FailingSources(FakeSources):
    """`references` fails for the DOIs in `bad` (all of them if None)."""

    def __init__(self, bad=None):
        super().__init__()
        self.bad = bad

    def references(self, doi):
        if self.bad is None or doi in self.bad:
            raise SourceError(f"HTTP 400 for {doi}")
        return super().references(doi)


def test_one_failing_paper_does_not_block_the_run(project):
    from litcompass.store import MAX_ERRORS, deferred
    for _ in range(MAX_ERRORS - 1):
        assert Runner(project, 1, sources=FailingSources({"10.1/a1"})).run().startswith("incomplete")
        st = _store(project)
        assert all(n.get("expanded") for d, n in st.nodes.items() if st.is_core(d) and d != "10.1/a1")
    # after a few runs it is set aside and the graph can be finished
    assert Runner(project, 1, sources=FailingSources({"10.1/a1"})).run() == "saturated"
    assert deferred(_store(project).nodes["10.1/a1"])
    # some days later it is tried again, and a success clears the errors
    st = _store(project)
    st.nodes["10.1/a1"]["error_on"] = "2020-01-01"
    st.save()
    assert Runner(project, 1, sources=FakeSources()).run() == "saturated"
    n = _store(project).nodes["10.1/a1"]
    assert n["expanded"] and "errors" not in n


def test_source_down_stops_the_run(project):
    assert Runner(project, 1, sources=FakeSources()).run() == "saturated"
    st = _store(project)
    for d in st.core():
        st.nodes[d]["expanded"] = False
    st.save()
    assert Runner(project, 1, sources=FailingSources()).run().startswith("error")
    assert Runner(project, 1, sources=FakeSources()).run() == "saturated"      # and the next one recovers


class NewPaperSources(FakeSources):
    META = {**FakeSources.META, "10.1/new": ("Widget breakthrough", 2026, "article"),
            "10.1/new2": ("Widget breakthrough, part two", 2026, "article"),
            "10.1/off": ("Banana breakthrough", 2026, "article")}
    REFS = {**FakeSources.REFS, "10.1/new": ["10.1/s1", "10.1/a1", "10.1/a2"], "10.1/new2": ["10.1/s1"],
            "10.1/off": ["10.1/s1"]}


def test_refresh_admits_new_papers_at_the_cap(project):
    _set_limits(project, max_core_nodes=4)
    assert Runner(project, 1, sources=FakeSources()).run() == "max_core_nodes"
    before = _store(project).core()
    Runner(project, 1, sources=NewPaperSources()).run(refresh=50, min_age_days=0)
    st = _store(project)
    # margin = 10% of 4, rounded up = 1: the best connected new paper enters, nothing else does
    assert st.core() == before | {"10.1/new"} and st.nodes["10.1/new"]["expanded"]
    assert st.nodes["10.1/new2"]["status"] == "candidate"
    # a second refresh cannot go past the margin, and rescore keeps the graph as it is
    Runner(project, 1, sources=NewPaperSources()).run(refresh=50, min_age_days=0)
    assert _store(project).core() == st.core()
    assert rescore.rescore(project) == (5, 0, 0)


def test_rescore_keeps_papers_over_the_cap_pending(project):
    assert Runner(project, 1, sources=FakeSources()).run() == "saturated"
    full = _store(project).core()
    _set_limits(project, max_core_nodes=3)
    assert rescore.rescore(project)[0] == 3
    st = _store(project)
    # pending if still admissible; b2 needs two links to the graph and has lost them
    assert {d for d in full if st.nodes[d]["status"] == "candidate"} == full - st.core() - {"10.1/b2"}
    assert st.nodes["10.1/a4"]["status"] == "rejected"
    _set_limits(project, max_core_nodes=100)
    assert Runner(project, 1, sources=FakeSources()).run() == "saturated"
    assert _store(project).core() == full


def test_reading_list_n(project, capsys):
    from litcompass.cli import main
    Runner(project, 1, sources=FakeSources()).run()

    def count(*args):
        main(["-p", "demo", "reading-list", *args])
        return capsys.readouterr().out.count("https://doi.org/")
    assert count("--topic", "widget", "--n", "5") == 5
    assert count("--topic", "widget") == 7            # default 15: everything but the seed
    assert count("--n", "1") < count()
