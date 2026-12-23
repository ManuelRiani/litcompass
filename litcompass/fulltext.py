"""Full text of one open-access paper, for the agent to read.

    python -m litcompass read DOI                    get the text (once), print its outline with page numbers
    python -m litcompass read DOI --pages 3-5        print some pages
    python -m litcompass read DOI --find REGEX       print the passages matching, with page numbers
    python -m litcompass read DOI --file paper.pdf   use a PDF the user got (paywalled papers)

Only copies that OpenAlex lists as open access, one paper per command. A site that refuses is not insisted upon: the
next copy is tried, then the paper is reported as not available. The PDF is not kept: its text goes to
study/fulltext/ in the project, a folder that git ignores. Copies whose title does not match the paper are discarded
or flagged, because the lists of copies contain mistakes.
"""
from __future__ import annotations

import io
import json
import os
import re
import unicodedata

from .config import Project, show
from .sources import Http, Sources, SourceError, normalize_doi
from .store import Store

MAX_COPIES = 4
MAX_PAGES = 600
VERSIONS = {"publishedVersion": "published version", "acceptedVersion": "accepted manuscript",
            "submittedVersion": "preprint, may differ from the published version"}
HEADING = re.compile(r"^\s*((?:\d{1,2}(?:\.\d{1,2}){0,2}\.?|[IVX]{1,5}\.|[A-H]\.)\s+[A-Z][^.;=]{2,80}|"
                     r"(?:abstract|introduction|background|methods?|materials and methods|results|discussion|"
                     r"results and discussion|conclusions?|references|appendix)\b.{0,30})\s*$", re.I)


class PdfError(Exception):
    pass


# ---------- PDF -> text ----------
def pdf_pages(data: bytes) -> tuple[list[str], list[tuple[int, str]]]:
    """-> (text of each page, outline as (page, heading))"""
    try:
        import logging

        from pypdf import PdfReader
    except ImportError:
        raise PdfError("pypdf is missing: `python -m pip install --user pypdf`")
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [clean(p.extract_text() or "") for p in reader.pages[:MAX_PAGES]]
    except Exception as e:   # pypdf raises many kinds of errors on damaged files
        raise PdfError(f"unreadable PDF ({type(e).__name__})")
    if sum(map(len, pages)) < 200 * max(1, min(len(pages), 5)):
        raise PdfError("no text in the PDF (scanned pages)")
    outline: list[tuple[int, str]] = []

    def walk(items):
        for it in items:
            if isinstance(it, list):
                walk(it)
            else:
                outline.append((reader.get_destination_page_number(it) + 1, " ".join(str(it.title).split())))
    try:
        walk(reader.outline)
    except Exception:   # a broken outline is not a reason to lose the text
        outline = []
    return pages, outline if len(outline) >= 3 else headings(pages)


def clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).encode("utf-8", "ignore").decode("utf-8")
    text = re.sub(r"(?<=[a-z])-\n(?=[a-z])", "", text)      # words split at the end of a line
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def headings(pages: list[str]) -> list[tuple[int, str]]:
    """Lines that look like section titles (when the PDF has no outline)."""
    out, seen = [], set()
    for i, p in enumerate(pages, 1):
        for line in p.splitlines():
            t = " ".join(line.split())
            if HEADING.match(t) and t.lower() not in seen:
                seen.add(t.lower())
                out.append((i, t))
    return out[:60]


# ---------- is it the right paper? ----------
def title_match(title: str, pages: list[str]) -> str:
    """'exact' | 'similar' | 'no': the title of the paper against the first two pages."""
    def words(s):
        return re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKD", re.sub(r"<[^>]+>", "", s)).lower())
    head = words(" ".join(pages[:2]))
    if not words(title):
        return "no"
    if "".join(words(title)) in "".join(head):
        return "exact"
    long = {w for w in words(title) if len(w) > 3} or set(words(title))
    return "similar" if len(long & set(head)) >= 0.7 * len(long) else "no"


# ---------- storage ----------
def path(project: Project, doi: str) -> str:
    return project.path("study", "fulltext", re.sub(r"[^a-z0-9.\-]+", "_", doi) + ".json")


def load(project: Project, doi: str) -> dict | None:
    p = path(project, doi)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def save(project: Project, rec: dict):
    p = path(project, rec["doi"])
    os.makedirs(os.path.dirname(p), exist_ok=True)
    ignore = os.path.join(os.path.dirname(p), ".gitignore")
    if not os.path.exists(ignore):     # other people's texts are not to be published, even if the project is in git
        with open(ignore, "w", encoding="utf-8") as f:
            f.write("*\n")
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=1)
    os.replace(p + ".tmp", p)


# ---------- getting the text ----------
def fetch(src: Sources, doi: str, title: str = "") -> tuple[dict | None, list[str]]:
    """Try the open copies, best version first. -> (record or None, what went wrong with each copy)"""
    oa = src.open_copies(doi)
    title = title or oa["title"]
    problems, similar = [], None
    for c in oa["copies"][:MAX_COPIES]:
        try:
            pages, outline = pdf_pages(src.http.download(c["url"]))
        except (SourceError, PdfError) as e:
            problems.append(f"{c['url']}: {e}")
            continue
        match = title_match(title, pages)
        rec = {"doi": doi, "title": title, **c, "title_match": match, "outline": outline, "pages": pages}
        if match == "exact":
            return rec, problems
        problems.append(f"{c['url']}: " + ("title not identical" if match == "similar" else "it is another paper"))
        if match == "similar" and similar is None:
            similar = rec
    return similar, problems


def from_file(doi: str, title: str, file: str) -> dict:
    with open(file, "rb") as f:
        pages, outline = pdf_pages(f.read())
    return {"doi": doi, "title": title, "url": "", "version": "", "license": "", "title_match": title_match(title, pages),
            "from_file": os.path.basename(file), "outline": outline, "pages": pages}


# ---------- output ----------
def page_range(s: str, n: int) -> list[int]:
    m = re.fullmatch(r"\s*(\d+)(?:\s*-\s*(\d+))?\s*", s)
    if not m:
        raise SystemExit("--pages: use N or N-M, e.g. 3-5")
    a, b = int(m.group(1)), int(m.group(2) or m.group(1))
    out = [i for i in range(a, b + 1) if 1 <= i <= n]
    if not out:
        raise SystemExit(f"--pages: the text has pages 1-{n}")
    return out


def passages(pages: list[str], regex: str, n: int = 12, width: int = 250) -> tuple[list[tuple[int, str]], int]:
    try:
        rx = re.compile(regex, re.I)
    except re.error as e:
        raise SystemExit(f"--find: invalid regex ({e})")
    out, total = [], 0
    for i, p in enumerate(pages, 1):
        flat, end = " ".join(p.split()), -1
        for m in rx.finditer(flat):
            total += 1
            if m.start() < end or len(out) >= n:      # already inside the previous passage
                continue
            a, end = max(0, m.start() - width), min(len(flat), m.end() + width)
            out.append((i, ("…" if a else "") + flat[a:end] + ("…" if end < len(flat) else "")))
    return out, total


def cmd(project: Project, a):
    doi = normalize_doi(a.doi)
    if not doi:
        raise SystemExit(f"not a DOI or arXiv id: {a.doi}")
    st = Store.load(project.data_dir)
    doi = st.resolve(doi)
    title = (st.nodes.get(doi) or {}).get("title") or ""
    rec = None if a.file else load(project, doi)
    if rec is None:
        if a.file:
            if not title:
                title = (Sources(Http()).metadata(doi) or {}).get("title") or ""
            try:
                rec, problems = from_file(doi, title, a.file), []
            except (OSError, PdfError) as e:
                raise SystemExit(f"cannot read {a.file}: {e}")
        else:
            rec, problems = fetch(Sources(Http()), doi, title)
        if rec is None:
            print(f"# {title or doi}\n\nNo readable open copy: what follows in the conversation can only rely on the "
                  "abstract.")
            print("\n".join(f"- {p}" for p in problems) if problems else "- OpenAlex lists no open-access PDF")
            print(f"\nIf the user has access: https://doi.org/{doi}, then "
                  f"`python -m litcompass read {doi} --file <the PDF>`")
            return
        save(project, rec)
    pages = rec["pages"]
    print(f"# {rec['title'] or doi}\n")
    src = f"file {rec['from_file']}" if rec.get("from_file") else rec["url"]
    print(f"- doi:{doi} · {len(pages)} pages · source: {src}"
          + (f" · {VERSIONS.get(rec['version'], rec['version'])}" if rec.get("version") else "")
          + (f" · license {rec['license']}" if rec.get("license") else ""))
    if rec["title_match"] != "exact":
        print("- ⚠ the title of the paper is not on its first pages as expected: check that this is the right paper "
              "(`--pages 1`) before using it")
    print("- page numbers are those of the PDF; formulas and tables may be garbled by the text extraction\n")
    if a.pages:
        for i in page_range(a.pages, len(pages)):
            print(f"=== page {i} ===\n{pages[i - 1]}\n")
    if a.find:
        found, total = passages(pages, a.find)
        print(f"## /{a.find}/: {total} matches" + (f", first {len(found)} passages" if total > len(found) else "") + "\n")
        for i, t in found:
            print(f"- p. {i}: {t}\n")
    if not a.pages and not a.find:
        print("## Outline\n")
        print("\n".join(f"- p. {i}: {t}" for i, t in rec["outline"]) or "(no headings recognised)")
        print(f"\nText saved in {show(path(project, doi))}. Read it with --pages N-M or --find REGEX.")
