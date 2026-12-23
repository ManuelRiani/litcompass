"""Offline tests: a fake citation network replaces the web sources."""
from __future__ import annotations

import os

import pytest
import yaml

from litcompass import config, progress, report, rescore, study_plan
from litcompass.relevance import Relevance
from litcompass.run import Runner
from litcompass.seeds import add_to_yaml, remove_from_yaml
from litcompass.sources import Budget, SourceError, arxiv_records, normalize_doi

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

    def preprint_citations(self, doi):
        return []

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
    for x in ("2310.06825", "arXiv:2310.06825v2", "https://arxiv.org/abs/2310.06825", "arxiv.org/pdf/2310.06825v1.pdf",
              "10.48550/arXiv.2310.06825"):
        assert normalize_doi(x) == "10.48550/arxiv.2310.06825"
    assert normalize_doi("cond-mat/0207270") == "10.48550/arxiv.cond-mat/0207270"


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


# ---------- arXiv ----------
AX = "10.48550/arxiv."


class ArxivSources(FakeSources):
    """Preprints: 1 cites the seed and a1; 2 is the preprint of b2 (published) and cites the seed and a3."""
    META = {**FakeSources.META, AX + "2401.00001": ("Widget gizmo preprint", 2024, "preprint"),
            AX + "2401.00002": ("Widget arrays", 2023, "preprint")}
    REFS = {**FakeSources.REFS, AX + "2401.00001": ["10.1/s1", "10.1/a1", AX + "2401.00002"]}
    CITING = {"10.1/s1": [AX + "2401.00001", AX + "2401.00002"]}

    def __init__(self, fail=False):
        super().__init__()
        self.fail, self.calls = fail, 0

    def citations(self, doi):
        return [c for c in super().citations(doi) if not c.startswith(AX)]     # as OpenCitations

    def preprint_citations(self, doi):
        self.calls += 1
        if self.fail:
            raise SourceError("429")
        return self.CITING.get(doi, [])

    def metadata(self, doi):
        m = super().metadata(doi)
        return {**m, "published_doi": "10.1/b2"} if doi == AX + "2401.00002" else m


def _check_arxiv_graph(st):
    p1, p2 = AX + "2401.00001", AX + "2401.00002"
    assert st.is_core(p1) and (p1, "10.1/a1") in st.edges
    # the preprint of b2 is merged with it: one paper, all the links, also those found later
    assert st.nodes[p2]["same_as"] == "10.1/b2" and st.is_core("10.1/b2")
    assert (p1, "10.1/b2") in st.edges and not any(p2 in e for e in st.edges)
    assert p2 not in st.nbrs and all(p2 not in v for v in st.nbrs.values())


def test_arxiv_preprints_enter_and_merge_with_published_version(project):
    assert Runner(project, 1, sources=ArxivSources()).run() == "saturated"
    _check_arxiv_graph(_store(project))
    core = _store(project).core()
    assert rescore.rescore(project)[1:] == (0, 0) and _store(project).core() == core
    assert report.build_report(project, quiet=True)


def test_preprint_source_down_does_not_block(project, monkeypatch):
    monkeypatch.setattr("litcompass.run.PREPRINT_PAUSE", 0)
    src = ArxivSources(fail=True)
    assert Runner(project, 1, sources=src).run() == "saturated" and src.calls == 5
    st = _store(project)
    assert "10.1/b1" in st.core() and not any(n.get("errors") for n in st.nodes.values())
    assert Runner(project, 1, sources=ArxivSources()).run() == "saturated"     # the next run catches up
    _check_arxiv_graph(_store(project))


def test_arxiv_can_be_switched_off(project):
    cfg = yaml.safe_load(open(project.config_path))
    cfg["arxiv"] = False
    yaml.safe_dump(cfg, open(project.config_path, "w"))
    src = ArxivSources()
    Runner(project, 1, sources=src).run()
    assert src.calls == 0


def test_refresh_finds_new_preprints_at_the_cap(project):
    _set_limits(project, max_core_nodes=4)
    Runner(project, 1, sources=FakeSources()).run()
    Runner(project, 1, sources=ArxivSources()).run(refresh=50, min_age_days=0)
    n = _store(project).nodes[AX + "2401.00001"]
    assert _store(project).nodes["10.1/s1"]["preprints_on"]
    assert n["status"] == "core" and n["expanded"] and (n["doi"], "10.1/a1") in _store(project).edges


def test_arxiv_search_parsing():
    xml = """<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
    <entry><id>http://arxiv.org/abs/2401.00001v2</id><published>2024-01-01T00:00:00Z</published>
    <title>Widget\n  preprint</title><summary>Text</summary><author><name>Ann Author</name></author></entry>
    <entry><id>http://arxiv.org/abs/cond-mat/0207270v1</id><published>2002-07-10T00:00:00Z</published>
    <title>Old</title><arxiv:doi>10.1103/X.1</arxiv:doi></entry></feed>"""
    a, b = arxiv_records(xml)
    assert (a["doi"], a["title"], a["year"]) == (AX + "2401.00001", "Widget preprint", 2024)
    assert b["doi"] == "10.1103/x.1"


# ---------- full text ----------
def _pdf(*pages):
    """A minimal PDF with one text line per item of each page."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for lines in pages:
        text = "BT /F1 10 Tf 12 TL 50 750 Td " + " ".join(f"({t}) Tj T*" for t in lines) + " ET"
        objs.append(f"<< /Length {len(text)} >>\nstream\n{text}\nendstream")
        kids.append(len(objs) + 1)
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objs)} 0 R "
                    "/Resources << /Font << /F1 3 0 R >> >> >>")
    objs[1] = f"<< /Type /Pages /Count {len(kids)} /Kids [{' '.join(f'{k} 0 R' for k in kids)}] >>"
    out, pos = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        pos.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{p:010d} 00000 n \n".encode() for p in pos)
    return out + f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()


FILL = ["Widgets are studied here in some detail, with many words on every page."] * 8
RIGHT = _pdf(["Widget theory", "Abstract", *FILL], ["2 Results", "The widget efficiency is 42 percent.", *FILL])
WRONG = _pdf(["Banana ripening", *FILL], FILL)
SIMILAR = _pdf(["A theory of the widget", *FILL], FILL)


class CopySources:
    """Open copies served from memory; an Exception stands for a refusal."""

    def __init__(self, **files):
        self.files, self.http, self.asked = files, self, []

    def open_copies(self, doi):
        return {"title": "Widget theory", "copies": [{"url": u, "version": "", "license": ""} for u in self.files]}

    def download(self, url):
        self.asked.append(url)
        if isinstance(self.files[url], Exception):
            raise self.files[url]
        return self.files[url]


def test_fulltext_picks_the_right_copy():
    from litcompass.fulltext import fetch
    refused = SourceError("the site refuses automatic access")
    rec, problems = fetch(CopySources(a=refused, b=WRONG, c=SIMILAR, d=RIGHT), "10.1/s1")
    assert (rec["url"], rec["title_match"], len(problems)) == ("d", "exact", 3)
    assert (2, "2 Results") in rec["outline"]
    rec, _ = fetch(CopySources(b=WRONG, c=SIMILAR), "10.1/s1")
    assert (rec["url"], rec["title_match"]) == ("c", "similar")           # usable, but flagged
    rec, problems = fetch(CopySources(a=refused, b=WRONG, c=b"%PDF-1.4 broken"), "10.1/s1")
    assert rec is None and len(problems) == 3


def test_read_command(project, monkeypatch, capsys, tmp_path):
    from litcompass import fulltext
    from litcompass.cli import main
    src = CopySources(a=RIGHT)
    monkeypatch.setattr(fulltext, "Sources", lambda http: src)

    def read(*args):
        main(["-p", "demo", "read", "10.1000/s1", *args])
        return capsys.readouterr().out
    assert "p. 2: 2 Results" in read()
    assert "=== page 2 ===" in read("--pages", "2") and "=== page 1 ===" not in read("--pages", "2-9")
    assert "- p. 2: " in read("--find", r"efficiency is \d+")
    assert src.asked == ["a"]                                             # downloaded once, then local
    folder = project.path("study", "fulltext")
    assert open(os.path.join(folder, ".gitignore")).read() == "*\n"
    assert not any(f.endswith(".pdf") for f in os.listdir(folder))
    # nothing open: say so, and accept the PDF of the user
    src.files = {}
    os.remove(fulltext.path(project, "10.1000/s1"))
    assert "No readable open copy" in read()
    (tmp_path / "mine.pdf").write_bytes(RIGHT)
    monkeypatch.setattr(src, "metadata", lambda doi: {"title": "Widget theory"}, raising=False)
    assert "file mine.pdf" in read("--file", str(tmp_path / "mine.pdf"))
