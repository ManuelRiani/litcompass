"""Clients for free, keyless bibliographic sources.

- OpenCitations Index v2: the citation graph (who cites whom), by DOI, in both directions.
- OpenAlex: ONLY single-work lookups by DOI or id (cost 0 in OpenAlex usage-based pricing): metadata, abstract, open
  access, and the references of arXiv preprints (OpenCitations and Crossref have none).
- Crossref: fallback for metadata and references, and keyword search used to find seed papers.
- Semantic Scholar: ONLY which arXiv preprints cite a paper, unknown to OpenCitations. Without a key it often answers
  "too many requests": callers treat it as an extra.
- DataCite: fallback metadata of arXiv preprints. arXiv API: keyword search of preprints, to find seeds.

OpenAlex searches and filtered lists are metered and are never used. If OpenAlex ever reports a non-zero cost
for a single lookup, the client stops using it for the rest of the run and falls back to Crossref.
"""
from __future__ import annotations

import html
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from urllib.parse import quote

import requests

from . import __version__

log = logging.getLogger(__name__)

DOI_IN_FIELD = re.compile(r"doi:(10\.\S+)")
DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
ARXIV_DOI = "10.48550/arxiv."
ARXIV_RE = re.compile(r"^(?:arxiv:\s*|(?:https?://)?(?:www\.)?arxiv\.org/(?:abs|pdf|html)/)?"
                      r"(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[a-z]{2})?/\d{7})(?:v\d+)?(?:\.pdf)?$")


class SourceError(Exception):
    pass


def normalize_doi(s: str) -> str | None:
    """Accepts a bare DOI, doi:..., a doi.org URL, or an arXiv id or URL. Returns the lowercase DOI or None."""
    s = (s or "").strip().strip("<>\"'").lower()
    m = ARXIV_RE.match(s)
    if m:
        return ARXIV_DOI + m.group(1)
    s = re.sub(r"^(https?://)?(dx\.)?doi\.org/", "", s)
    s = re.sub(r"^doi:\s*", "", s)
    s = s.rstrip(".,;")
    return s if DOI_RE.match(s) else None


def arxiv_id(doi: str) -> str | None:
    """'10.48550/arxiv.2310.06825' -> '2310.06825'; None if the DOI is not an arXiv one."""
    return doi[len(ARXIV_DOI):] if doi.startswith(ARXIV_DOI) else None


class Budget:
    """Counts requests and stops the run when time is up."""

    def __init__(self, max_minutes: float):
        self.t0 = time.monotonic()
        self.deadline = self.t0 + max_minutes * 60
        self.requests = 0

    def expired(self) -> bool:
        return time.monotonic() >= self.deadline

    def elapsed_min(self) -> float:
        return (time.monotonic() - self.t0) / 60


class Http:
    MIN_INTERVAL = {"api.opencitations.net": 0.5, "api.openalex.org": 0.15, "api.crossref.org": 0.25,
                    "api.semanticscholar.org": 1.1, "api.datacite.org": 0.3, "export.arxiv.org": 3.0, "arxiv.org": 3.0}

    def __init__(self, budget: Budget | None = None):
        self.budget = budget or Budget(10 ** 6)
        self.s = requests.Session()
        self.contact = os.environ.get("CONTACT_EMAIL", "").strip()
        ua = f"litcompass/{__version__} (open-source literature citation graph; non-commercial research)"
        if self.contact:
            ua += f" mailto:{self.contact}"
        self.s.headers["User-Agent"] = ua
        self.oc_token = os.environ.get("OPENCITATIONS_TOKEN", "").strip()
        self.openalex_key = os.environ.get("OPENALEX_API_KEY", "").strip()
        self.s2_key = os.environ.get("SEMANTIC_SCHOLAR_API_KEY", "").strip()
        self.last: dict[str, float] = {}

    def get(self, url: str, headers: dict | None = None, tries: int = 4) -> requests.Response | None:
        host = url.split("/")[2]
        last_err = None
        for attempt in range(tries):
            last_try = attempt == tries - 1   # no point in waiting after it
            wait = self.MIN_INTERVAL.get(host, 0.3) - (time.monotonic() - self.last.get(host, 0))
            if wait > 0:
                time.sleep(wait)
            self.last[host] = time.monotonic()
            self.budget.requests += 1
            try:
                r = self.s.get(url, headers=headers or {}, timeout=60)
            except requests.RequestException as e:
                last_err = e
                log.warning("network error %s: %s", host, e)
                time.sleep(0 if last_try else 2 ** attempt * 2)
                continue
            if r.status_code == 200:
                return r
            if r.status_code == 404:
                return None
            if r.status_code == 429:
                if host == "api.openalex.org" and _nonzero(r.headers.get("x-ratelimit-cost-required-usd")):
                    raise PaidCall("OpenAlex asks for budget on a single lookup: source suspended")
                ra = min(float(r.headers.get("retry-after", 10) or 10), 120)
                last_err = "429, too many requests"
                if not last_try:
                    log.warning("429 from %s, waiting %.0fs", host, ra)
                    time.sleep(ra)
                continue
            if r.status_code >= 500:
                time.sleep(0 if last_try else 2 ** attempt * 3)
                continue
            raise SourceError(f"HTTP {r.status_code} from {url}")
        raise SourceError(f"too many failed attempts: {url}" + (f" (last error: {last_err})" if last_err else ""))

    def get_json(self, url: str, headers: dict | None = None, tries: int = 4):
        r = self.get(url, headers, tries)
        if r is None:
            return None
        try:
            return r.json()
        except ValueError:
            raise SourceError(f"invalid JSON from {url}")


    def download(self, url: str, max_mb: int = 60) -> bytes:
        """One PDF, one attempt: a refusal is final."""
        if not re.match(r"https?://", url):
            raise SourceError("not a web address")
        host = url.split("/")[2]
        time.sleep(max(0.0, self.MIN_INTERVAL.get(host, 0.3) - (time.monotonic() - self.last.get(host, -1e9))))
        self.last[host] = time.monotonic()
        self.budget.requests += 1
        try:
            with self.s.get(url, timeout=60, stream=True) as r:
                if r.status_code != 200:
                    raise SourceError("the site refuses automatic access" if r.status_code in (401, 403, 429)
                                      else f"HTTP {r.status_code}")
                data = b""
                for chunk in r.iter_content(1 << 16):
                    data += chunk
                    if len(data) >= 1024 and b"%PDF-" not in data[:1024]:
                        raise SourceError("not a PDF (a web page)")
                    if len(data) > max_mb << 20:
                        raise SourceError(f"larger than {max_mb} MB")
        except requests.RequestException as e:
            raise SourceError(f"network error ({type(e).__name__})")
        if b"%PDF-" not in data[:1024]:
            raise SourceError("not a PDF (a web page)")
        return data


class PaidCall(SourceError):
    pass


def _nonzero(v) -> bool:
    try:
        return float(v or 0) > 0
    except ValueError:
        return False


def _doi_from_field(field: str) -> str | None:
    m = DOI_IN_FIELD.search(field or "")
    return m.group(1).lower().rstrip(".") if m else None


class Sources:
    def __init__(self, http: Http):
        self.http = http
        self.openalex_ok = True
        self.oa_dois: dict[str, str | None] = {}   # OpenAlex id -> DOI

    # ---------- graph ----------
    def references(self, doi: str) -> list[str]:
        """DOIs cited by `doi`. OpenCitations, falling back to OpenAlex (preprints) or Crossref (the rest)."""
        out = self._oc("references", doi, "cited")
        if out:
            return out
        if arxiv_id(doi):
            return self._openalex_references(doi)
        m = self.http.get_json(f"https://api.crossref.org/works/{quote(doi)}")
        refs = ((m or {}).get("message") or {}).get("reference") or []
        return sorted({r["DOI"].lower() for r in refs if r.get("DOI")} - {doi})

    def citations(self, doi: str) -> list[str]:
        """DOIs citing `doi` (OpenCitations)."""
        return self._oc("citations", doi, "citing")

    def _openalex_references(self, doi: str) -> list[str]:
        """The reference list is made of OpenAlex ids: one free lookup each to get the DOI."""
        if not self.openalex_ok:
            return []
        try:
            w = self._openalex_get(f"doi:{quote(doi)}", "referenced_works") or {}
            ids = [u.rsplit("/", 1)[-1] for u in w.get("referenced_works") or []]
            for i in ids:
                if i not in self.oa_dois:
                    self.oa_dois[i] = normalize_doi((self._openalex_get(i, "doi") or {}).get("doi") or "")
        except PaidCall as e:
            log.error("%s", e)
            self.openalex_ok = False
            return []
        return sorted({self.oa_dois[i] for i in ids} - {None, doi})

    def _oc(self, op: str, doi: str, key: str) -> list[str]:
        h = {"authorization": self.http.oc_token} if self.http.oc_token else None
        data = self.http.get_json(f"https://api.opencitations.net/index/v2/{op}/doi:{quote(doi)}", headers=h) or []
        out = {_doi_from_field(row.get(key, "")) for row in data}
        out.discard(None)
        out.discard(doi)
        return sorted(out)

    # ---------- arXiv preprints (Semantic Scholar) ----------
    def preprint_citations(self, doi: str) -> list[str]:
        """DOIs of the arXiv preprints citing `doi`; if `doi` is itself a preprint, of all the papers citing it."""
        ax = arxiv_id(doi)
        pid = f"arXiv:{ax}" if ax else f"DOI:{doi}"
        h = {"x-api-key": self.http.s2_key} if self.http.s2_key else None
        out, offset = set(), 0
        while offset is not None and offset < 9000:      # the API does not go past 10000 results
            data = self.http.get_json(f"https://api.semanticscholar.org/graph/v1/paper/{quote(pid, safe='/:')}/citations"
                                      f"?fields=externalIds&limit=1000&offset={offset}", headers=h, tries=1) or {}
            for row in data.get("data") or []:
                ids = (row.get("citingPaper") or {}).get("externalIds") or {}
                d = normalize_doi(ids.get("DOI") or "") or normalize_doi(f"arxiv:{ids.get('ArXiv') or ''}")
                if d and (ax or arxiv_id(d)):
                    out.add(d)
            offset = data.get("next")
        return sorted(out - {doi})

    # ---------- metadata ----------
    def metadata(self, doi: str) -> dict | None:
        if self.openalex_ok:
            try:
                m = self._openalex(doi)
                if m:
                    return m
            except PaidCall as e:
                log.error("%s", e)
                self.openalex_ok = False
        return self._datacite(doi) if arxiv_id(doi) else self._crossref(doi)

    def _openalex_get(self, key: str, fields: str) -> dict | None:
        """One work by `doi:...` or OpenAlex id. Raises PaidCall if it is not free any more."""
        url = f"https://api.openalex.org/works/{key}?select={fields}"
        if self.http.openalex_key:
            url += f"&api_key={quote(self.http.openalex_key)}"
        r = self.http.get(url)
        if r is None:
            return None
        if _nonzero(r.headers.get("x-ratelimit-cost-usd")):
            raise PaidCall("OpenAlex charged a single lookup: source suspended")
        try:
            return r.json()
        except ValueError:
            raise SourceError(f"invalid JSON from OpenAlex for {key}")

    def open_copies(self, doi: str) -> dict:
        """Title and open-access PDFs known to OpenAlex, published versions first."""
        w = self._openalex_get(f"doi:{quote(doi)}", "title,locations") or {}
        rank = {"publishedVersion": 0, "acceptedVersion": 1}
        copies = {}
        for loc in sorted((x for x in w.get("locations") or [] if x.get("is_oa") and x.get("pdf_url")),
                          key=lambda x: rank.get(x.get("version"), 2)):
            copies.setdefault(loc["pdf_url"], {"url": loc["pdf_url"], "version": loc.get("version") or "",
                                               "license": loc.get("license") or ""})
        ax = arxiv_id(doi)
        if ax and not any("arxiv.org" in u for u in copies):
            u = f"https://arxiv.org/pdf/{ax}"
            copies[u] = {"url": u, "version": "submittedVersion", "license": ""}
        return {"title": w.get("title") or "", "copies": list(copies.values())}

    def _openalex(self, doi: str) -> dict | None:
        fields = ("id,doi,title,publication_year,type,cited_by_count,is_retracted,open_access,"
                  "primary_location,authorships,abstract_inverted_index,primary_topic")
        w = self._openalex_get(f"doi:{quote(doi)}", fields)
        if w is None:
            return None
        abstract = ""
        ii = w.get("abstract_inverted_index") or {}
        if ii:
            pos = sorted((p, t) for t, ps in ii.items() for p in ps)
            abstract = " ".join(t for _, t in pos)
        src = ((w.get("primary_location") or {}).get("source") or {})
        topic = w.get("primary_topic") or {}
        oa = w.get("open_access") or {}
        rec = {
            "title": w.get("title") or "",
            "year": w.get("publication_year"),
            "type": w.get("type"),
            "venue": src.get("display_name") or "",
            "authors": [a["author"]["display_name"] for a in (w.get("authorships") or [])[:6] if a.get("author")],
            "cited_by": w.get("cited_by_count") or 0,
            "retracted": bool(w.get("is_retracted")),
            "abstract": abstract,
            "topic": topic.get("display_name") or "",
            "subfield": ((topic.get("subfield") or {}).get("display_name")) or "",
            "oa_url": oa.get("oa_url") or "",
            "openalex": (w.get("id") or "").rsplit("/", 1)[-1],
            "meta_src": "openalex",
        }
        published = normalize_doi(w.get("doi") or "")
        if arxiv_id(doi) and published and not arxiv_id(published):
            rec["published_doi"] = published   # the preprint later appeared in a journal or proceedings
        return rec

    def _datacite(self, doi: str) -> dict | None:
        data = self.http.get_json(f"https://api.datacite.org/dois/{quote(doi)}")
        return datacite_record((data or {}).get("data", {}).get("attributes") or {}, doi) if data else None

    def _crossref(self, doi: str) -> dict | None:
        m = self.http.get_json(f"https://api.crossref.org/works/{quote(doi)}")
        if not m:
            return None
        return crossref_record(m.get("message") or {})

    # ---------- seed search (arXiv and Crossref, free and keyless) ----------
    def search_arxiv(self, query: str, rows: int = 20, since: int | None = None, until: int | None = None) -> list[dict]:
        """All the words (or "quoted phrases") of the query must occur. arXiv does not know citation counts."""
        words = [a or b for a, b in re.findall(r'"([^"]+)"|([^\s"]+)', query)]
        q = " AND ".join(f'all:"{w}"' for w in words)
        if since or until:
            q += f" AND submittedDate:[{since or 1991}01010000 TO {until or 2100}12312359]"
        r = self.http.get(f"https://export.arxiv.org/api/query?search_query={quote(q)}&max_results={min(rows, 100)}"
                          "&sortBy=relevance")
        try:
            return arxiv_records(r.text) if r is not None else []
        except ET.ParseError:
            raise SourceError("invalid answer from arXiv")

    def search(self, query: str, rows: int = 20, since: int | None = None, until: int | None = None) -> list[dict]:
        url = (f"https://api.crossref.org/works?query.bibliographic={quote(query)}&rows={min(rows, 100)}"
               "&select=DOI,title,author,issued,published,container-title,is-referenced-by-count,type")
        flt = []
        if since:
            flt.append(f"from-pub-date:{since}")
        if until:
            flt.append(f"until-pub-date:{until}")
        if flt:
            url += "&filter=" + ",".join(flt)
        if self.http.contact:
            url += f"&mailto={quote(self.http.contact)}"
        data = self.http.get_json(url) or {}
        out = []
        for it in (data.get("message") or {}).get("items") or []:
            rec = crossref_record(it)
            rec["doi"] = (it.get("DOI") or "").lower()
            out.append(rec)
        return out


def _record(**kw) -> dict:
    return {"title": "", "year": None, "type": "preprint", "venue": "arXiv", "authors": [], "cited_by": 0,
            "retracted": False, "abstract": "", "topic": "", "subfield": "", "oa_url": "", "openalex": "", **kw}


def datacite_record(a: dict, doi: str) -> dict:
    names = [f"{c.get('givenName') or ''} {c.get('familyName') or ''}".strip() or c.get("name") or ""
             for c in (a.get("creators") or [])[:6]]
    abstract = next((d.get("description") or "" for d in a.get("descriptions") or []
                     if d.get("descriptionType") == "Abstract"), "")
    return _record(title=" ".join((((a.get("titles") or [{}])[0]).get("title") or "").split()),
                   year=a.get("publicationYear"), authors=names, abstract=" ".join(abstract.split()),
                   cited_by=a.get("citationCount") or 0, oa_url=f"https://arxiv.org/abs/{arxiv_id(doi)}",
                   meta_src="datacite")


def arxiv_records(xml: str) -> list[dict]:
    ns = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
    out = []
    for e in ET.fromstring(xml).findall("a:entry", ns):
        def text(tag):
            return " ".join((e.findtext(tag, "", ns) or "").split())
        url = text("a:id")
        preprint = normalize_doi(url)
        if not preprint:
            continue
        published = normalize_doi(text("x:doi"))
        out.append(_record(doi=published or preprint, title=text("a:title"), abstract=text("a:summary"),
                           year=int(text("a:published")[:4] or 0) or None, oa_url=url, meta_src="arxiv",
                           venue=text("x:journal_ref") or "arXiv", cited_by=None,
                           authors=[" ".join((n.text or "").split()) for n in e.findall("a:author/a:name", ns)[:6]]))
    return out


def crossref_record(m: dict) -> dict:
    abstract = html.unescape(re.sub(r"<[^>]+>", " ", m.get("abstract") or ""))
    year = None
    for k in ("published", "published-print", "published-online", "issued"):
        dp = (m.get(k) or {}).get("date-parts") or [[None]]
        if dp and dp[0] and dp[0][0]:
            year = dp[0][0]
            break
    return {
        "title": html.unescape(" ".join(((m.get("title") or [""])[0] or "").split())),
        "year": year,
        "type": m.get("type"),
        "venue": html.unescape((m.get("container-title") or [""])[0] or ""),
        "authors": [f"{a.get('given', '')} {a.get('family', '')}".strip() for a in (m.get("author") or [])[:6]],
        "cited_by": m.get("is-referenced-by-count") or 0,
        "retracted": False,
        "abstract": " ".join(abstract.split()),
        "topic": "",
        "subfield": "",
        "oa_url": "",
        "openalex": "",
        "meta_src": "crossref",
    }
