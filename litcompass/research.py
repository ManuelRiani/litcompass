"""A new research, in a folder of its own. The litcompass folder is a starting point that can be used again and again.

    python -m litcompass new                      researches found next to this folder
    python -m litcompass new NAME --title "..." --description "..." [--goal "..."] [--background "..."]
                                 [--language it] [--dir PARENT]

`new` creates PARENT/NAME (default: next to this folder) with the latest published version of the tool, detached from
the original, and a project with the same name holding the brief. Nothing of this folder's own projects is copied.
Without network the tool is copied from this folder.

Only the standard library here: the session hook imports this module before the requirements are installed.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager

from . import repo

NAME = re.compile(r"[a-z0-9][a-z0-9\-_]{0,63}")
# The tool itself: what a copy made without network takes from this folder.
TOOL = (".claude", ".github", ".gitignore", "AGENTS.md", "CLAUDE.md", "LICENSE", "README.md", "docs", "examples",
        "litcompass", "projects/README.md", "pyproject.toml", "requirements.txt", "templates", "tests")
NOT_TOOL = shutil.ignore_patterns("__pycache__", "*.pyc", "settings.local.json", "worktrees", "*.pdf", "*.tmp")


def projects_in(folder: str) -> list[str]:
    home = os.path.join(folder, "projects")
    try:
        return sorted(d for d in os.listdir(home) if os.path.isfile(os.path.join(home, d, "project.yaml")))
    except OSError:
        return []


def existing(parent: str | None = None) -> list[str]:
    """Folders next to this one that are litcompass researches."""
    parent = parent or os.path.dirname(repo.ROOT)
    try:
        dirs = [os.path.join(parent, d) for d in sorted(os.listdir(parent))]
    except OSError:
        return []
    return [d for d in dirs if os.path.isfile(os.path.join(d, "litcompass", "config.py")) and projects_in(d)
            and not os.path.samefile(d, repo.ROOT)]


@contextmanager
def _at(folder: str):
    """The functions of `repo` work on another folder."""
    old, repo.ROOT = repo.ROOT, folder
    try:
        yield
    finally:
        repo.ROOT = old


def _copy_tool(dest: str):
    for item in TOOL:
        src, dst = os.path.join(repo.ROOT, item), os.path.join(dest, item)
        if os.path.isdir(src):
            shutil.copytree(src, dst, ignore=NOT_TOOL)
        elif os.path.exists(src):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)


def _get_tool(dest: str) -> list[str]:
    if not shutil.which("git"):
        _copy_tool(dest)
        return ["note: git is not installed (https://git-scm.com/downloads): no history and no backup for now. "
                "Once installed, run `python -m litcompass repo setup` in the new folder"]
    r = subprocess.run(["git", "clone", "-q", "--single-branch", "--origin", "upstream", repo.ORIGINAL, dest],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    out = []
    if r.returncode:
        _copy_tool(dest)
        out.append("note: the original cannot be reached now, the tool was copied from this folder")
    with _at(dest):
        return out + [x for x in repo.setup() if x.startswith("note")]


def _write_brief(path: str, language: str, goals: list[str], background: str):
    with open(path, encoding="utf-8") as f:
        txt = f.read()
    # JSON strings and lists are valid YAML
    for key, old, value in (("language", '"en"', language), ("goals", "[]", goals), ("background", '""', background)):
        if value:
            new = f"  {key}: {json.dumps(value, ensure_ascii=False)}"
            txt = re.sub(rf"(?m)^  {key}: {re.escape(old)}", lambda m: new, txt, count=1)
    with open(path, "w", encoding="utf-8") as f:
        f.write(txt)


def new(name: str, title: str = "", description: str = "", language: str = "", goals: list[str] | None = None,
        background: str = "", parent: str = "") -> tuple[str, list[str]]:
    """Returns the new folder and the notes to show."""
    if not NAME.fullmatch(name):
        raise repo.RepoError("name: lowercase letters, digits, '-' or '_' (max 64 characters), e.g. urban-green-cooling")
    if os.environ.get("LITCOMPASS_HOME"):
        raise repo.RepoError("LITCOMPASS_HOME is set, so all copies share the same projects: use `init` instead, or "
                             "unset it to give each research its own folder")
    root = os.path.realpath(repo.ROOT)
    parent = os.path.realpath(parent or os.path.dirname(root))
    if os.path.normcase(parent + os.sep).startswith(os.path.normcase(root + os.sep)):
        raise repo.RepoError("the new folder cannot be inside this one: choose another place with --dir")
    if not os.path.isdir(parent):
        raise repo.RepoError(f"no such folder: {parent}")
    dest = os.path.join(parent, name)
    if os.path.exists(dest):
        raise repo.RepoError(f"{dest} already exists: choose another name")
    notes = _get_tool(dest)
    r = subprocess.run([sys.executable, "-m", "litcompass", "init", name, "--title", title or name,
                        "--description=" + description], cwd=dest, capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if r.returncode:
        raise repo.RepoError(f"{dest} was created, but not its project: {(r.stderr or r.stdout).strip()}")
    _write_brief(os.path.join(dest, "projects", name, "project.yaml"), language, goals or [], background)
    if shutil.which("git"):
        with _at(dest):
            repo.save("Start the research")
    return dest, notes


def cmd(a):
    if not a.name:
        found = existing()
        print("\n".join(["researches next to this folder:", *("  " + d for d in found)]) if found
              else "no researches next to this folder yet: `python -m litcompass new NAME --title \"...\"`")
        return
    try:
        dest, notes = new(a.name, a.title, a.description, a.language, a.goal, a.background, a.dir)
    except (repo.RepoError, OSError) as e:
        raise SystemExit(f"error: {e}")
    print("\n".join([f"research created: {dest}", *notes,
                     "Next: tell the user, step by step, to open that folder in a new session: the research goes on there, "
                     "not in this chat. This folder stays a starting point."]))
