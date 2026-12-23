"""The user's own repository. The original litcompass repository is only a starting point: nothing is pushed to it.

    python -m litcompass repo                     where this copy stands (original, personal, only local)
    python -m litcompass repo setup               detach this copy from the original, keep it as source of updates
    python -m litcompass repo create NAME         create a PRIVATE GitHub repository of the user (needs `gh`) and push
    python -m litcompass repo connect URL         use an empty private repository the user created on github.com
    python -m litcompass repo save -m "message"   commit the projects and push them to the user's repository
    python -m litcompass repo update              merge the new versions of the tool from the original

Projects are git-ignored, so that they never end up in the original or in a public copy by mistake: `save` adds them
explicitly, leaving out PDFs, full texts of papers and animations. The original is the remote `upstream`, with pushing
disabled. The maintainer's own copy is marked with `git config litcompass.role maintainer`.

Only the standard library here: the session hook imports this module before the requirements are installed.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ORIGINAL = "https://github.com/ManuelRiani/litcompass"
NO_PUSH = "no-push-to-the-original-litcompass"
SKIP_FILES = re.compile(r"(\.pdf|\.gif|\.tmp)$", re.I)
SKIP_DIRS = {"fulltext", "__pycache__"}
MAX_MB = 95      # GitHub refuses files over 100 MB


class RepoError(Exception):
    pass


def git(*args: str, check: bool = True, stdin: str | None = None) -> str:
    try:
        r = subprocess.run(["git", "-C", ROOT, *args], input=stdin, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except FileNotFoundError:
        raise RepoError("git is not installed: https://git-scm.com/downloads")
    if r.returncode and check:
        raise RepoError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip() if not r.returncode else ""


def slug(url: str) -> str:
    """Comparable form of a remote URL: https and ssh, with or without .git."""
    u = re.sub(r"\.git/?$", "", url.strip().rstrip("/"))
    m = re.search(r"github\.com[:/]+([^/]+/[^/]+)$", u, re.I)
    return (m.group(1) if m else u.replace("\\", "/")).lower()


def is_original(url: str) -> bool:
    return bool(url) and slug(url) == slug(ORIGINAL)


def state() -> dict:
    """kind: 'none' (no git repository) | 'maintainer' | 'original' (still tied to it) | 'local' | 'personal'"""
    top = git("rev-parse", "--show-toplevel", check=False)
    if not top or not os.path.samefile(top, ROOT):      # not a repository, or a folder inside someone else's
        return {"kind": "none", "origin": "", "upstream": ""}
    origin = git("config", "remote.origin.url", check=False)
    upstream = git("config", "remote.upstream.url", check=False)
    if git("config", "litcompass.role", check=False) == "maintainer":
        kind = "maintainer"
    elif is_original(origin):
        kind = "original"
    else:
        kind = "personal" if origin else "local"
    return {"kind": kind, "origin": origin, "upstream": upstream}


def _identity() -> list[str]:
    """Options for commits when the user never told git their name."""
    if git("config", "user.name", check=False) and git("config", "user.email", check=False):
        return []
    return ["-c", "user.name=litcompass user", "-c", "user.email=litcompass@localhost"]


def _not_maintainer(s: dict):
    if s["kind"] == "maintainer":
        raise RepoError("this is the maintainer's copy of the original: use git directly")


# ---------- setup ----------
def _branch() -> str:
    """Default branch of the original."""
    for b in ("main", "master"):
        if git("rev-parse", "-q", "--verify", f"upstream/{b}", check=False):
            return f"upstream/{b}"
    return ""


def link_history() -> bool:
    """Make updates mergeable. A copy made with "Use this template" or from a zip shares no history with the original:
    find the version it was made from (same files) and record it as an ancestor, without changing any file."""
    up = _branch()
    if not up:
        return False
    if git("merge-base", "HEAD", up, check=False):
        return True
    first = git("rev-list", "--max-parents=0", "HEAD").split()[-1]
    tree = git("rev-parse", first + "^{tree}")
    for line in git("log", "--format=%H %T", up).splitlines():
        commit, t = line.split()
        if t == tree:
            git(*_identity(), "merge", "-q", "-s", "ours", "--allow-unrelated-histories", "--no-edit",
                "-m", "Record the litcompass version this copy was made from", commit)
            return True
    return False


def setup() -> list[str]:
    s, out = state(), []
    _not_maintainer(s)
    if s["kind"] == "none":
        git("init", "-q", "-b", "main")
        git("add", "-A")
        git(*_identity(), "commit", "-q", "-m", "litcompass, as downloaded")
        out.append("local git repository created")
        s = state()
    if s["kind"] == "original":
        if s["upstream"]:
            git("remote", "remove", "origin")
        else:
            git("remote", "rename", "origin", "upstream")
        out.append("detached from the original repository")
    if not git("config", "remote.upstream.url", check=False):
        git("remote", "add", "upstream", ORIGINAL)
    git("remote", "set-url", "--push", "upstream", NO_PUSH)
    git("config", "remote.pushDefault", "origin")
    out.append("the original is now `upstream`: updates only, pushing disabled")
    try:
        git("fetch", "-q", "upstream")
        if not link_history():
            out.append("note: version of origin not recognised, `repo update` will not work on this copy")
    except RepoError as e:
        out.append(f"note: the original cannot be reached now, `repo update` will try again ({e})")
    return out


# ---------- personal repository ----------
def _ready_for_origin():
    if state()["kind"] in ("none", "original"):
        setup()
    s = state()
    _not_maintainer(s)
    if s["kind"] == "personal":
        raise RepoError(f"already connected to {s['origin']}")


def create(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,99}", name):
        raise RepoError("name: letters, digits, '-', '_' or '.'")
    if not shutil.which("gh"):
        raise RepoError("GitHub CLI (gh) is not installed: https://cli.github.com, or create an empty private "
                        "repository on https://github.com/new and use `repo connect URL`")
    if subprocess.run(["gh", "auth", "status"], capture_output=True).returncode:
        raise RepoError("not logged in to GitHub: the user runs `gh auth login` in a terminal, then try again")
    _ready_for_origin()
    r = subprocess.run(["gh", "repo", "create", name, "--private", "--source", ROOT, "--remote", "origin"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=ROOT)
    if r.returncode:
        raise RepoError(f"GitHub did not create the repository: {(r.stderr or r.stdout).strip()}")
    git("push", "-q", "-u", "origin", "HEAD")
    return git("config", "remote.origin.url")


def is_public(url: str) -> bool:
    """A repository that GitHub shows to anybody."""
    from urllib.error import URLError
    from urllib.request import Request, urlopen
    if "github.com" not in url.lower():
        return False
    try:
        with urlopen(Request(f"https://api.github.com/repos/{slug(url)}", headers={"User-Agent": "litcompass"}),
                     timeout=20) as r:
            return r.status == 200
    except (URLError, OSError):
        return False      # 404: private, or not existing (the push will tell)


def connect(url: str) -> str:
    if is_original(url):
        raise RepoError("that is the original litcompass: the user needs a repository of their own")
    if is_public(url):
        raise RepoError("that repository is public: projects contain notes and abstracts of papers. Make it private")
    _ready_for_origin()
    git("remote", "add", "origin", url)
    try:
        git("push", "-q", "-u", "origin", "HEAD")
    except RepoError:
        git("remote", "remove", "origin")
        raise
    return url


# ---------- save ----------
def project_files() -> tuple[list[str], list[str]]:
    """Files under projects/ to save, relative to the root, and those left out because too big."""
    keep, big = [], []
    for d, dirs, files in os.walk(os.path.join(ROOT, "projects")):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        for f in files:
            p = os.path.join(d, f)
            if SKIP_FILES.search(f):
                continue
            rel = os.path.relpath(p, ROOT).replace("\\", "/")
            (big if os.path.getsize(p) > MAX_MB << 20 else keep).append(rel)
    return sorted(keep), big


def save(message: str) -> list[str]:
    s, out = state(), []
    _not_maintainer(s)
    if s["kind"] in ("none", "original"):
        raise RepoError("this copy is still tied to the original: run `python -m litcompass repo setup` first")
    home = os.environ.get("LITCOMPASS_HOME")
    if home and os.path.abspath(home) != os.path.join(ROOT, "projects"):
        raise RepoError(f"the projects are in {home} (LITCOMPASS_HOME), outside this repository: save that folder")
    files, big = project_files()
    out += [f"not saved, over {MAX_MB} MB: {f}" for f in big]
    git("add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul", stdin="\0".join(files))
    git("add", "-u", "--", "projects")      # files deleted
    n = len(git("diff", "--cached", "--name-only", "--", "projects").splitlines())
    if n:
        git(*_identity(), "commit", "-q", "-m", message, "--", "projects")
    out.append(f"{n} files saved" if n else "nothing new to save")
    if s["kind"] == "local":
        out.append("only on this computer: no personal repository yet (`repo create NAME` or `repo connect URL`)")
        return out
    if is_public(s["origin"]):
        raise RepoError(f"saved on this computer but NOT pushed: {s['origin']} is public. Make it private first")
    git("push", "-q", "-u", "origin", "HEAD")
    out.append(f"pushed to {s['origin']}")
    return out


# ---------- update ----------
def update() -> list[str]:
    s = state()
    _not_maintainer(s)
    if s["kind"] in ("none", "original") or not s["upstream"]:
        setup()
    if git("status", "--porcelain", "--untracked-files=no"):
        raise RepoError("there are changes not saved: run `repo save` first (files outside projects/: commit or undo them)")
    git("fetch", "-q", "upstream")
    if not link_history():
        raise RepoError("the version this copy was made from is not recognised: download a new copy and move projects/ there")
    up = _branch()
    news = git("log", "--no-merges", "--format=- %s", f"HEAD..{up}").splitlines()
    if not news:
        return ["already up to date"]
    changed = git("diff", "--name-only", f"HEAD...{up}").splitlines()
    try:
        git(*_identity(), "merge", "-q", "--no-edit", up)
    except RepoError:
        conflicts = git("diff", "--name-only", "--diff-filter=U", check=False).splitlines()
        git("merge", "--abort", check=False)
        raise RepoError("nothing was updated: these files of the tool were changed in this copy too: "
                        + ", ".join(conflicts))
    out = [f"updated, {len(news)} changes:", *news]
    if "requirements.txt" in changed:
        out.append("new requirements: run `python -m pip install -r requirements.txt`")
    return out


# ---------- command line ----------
DESCRIPTION = {
    "none": "a plain folder: no history, no backup. `repo setup` prepares it",
    "original": "still tied to the original litcompass: run `repo setup` before working",
    "local": "a personal copy, only on this computer",
    "personal": "a personal repository",
    "maintainer": "the maintainer's copy of the original",
}


def cmd(a):
    try:
        if a.action == "setup":
            out = setup()
        elif a.action == "create":
            out = [f"private repository created: {create(_need(a.value, 'NAME'))}"]
        elif a.action == "connect":
            out = [f"connected and pushed to {connect(_need(a.value, 'URL'))}"]
        elif a.action == "save":
            out = save(a.message or "Save the litcompass projects")
        elif a.action == "update":
            out = update()
        else:
            s = state()
            out = [f"this copy is {DESCRIPTION[s['kind']]}" + (f": {s['origin']}" if s["kind"] == "personal" else "")]
    except RepoError as e:
        raise SystemExit(f"error: {e}")
    print("\n".join(out))


def _need(value: str | None, what: str) -> str:
    if not value:
        raise RepoError(f"{what} is missing")
    return value
