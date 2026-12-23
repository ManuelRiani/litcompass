"""New researches from the same starting point, with a local git repository in place of the original on GitHub."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest
import yaml

from litcompass import repo, research

REAL = repo.ROOT


def git(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), "-c", "user.name=T", "-c", "user.email=t@t", *args],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.fixture
def start(tmp_path, monkeypatch):
    """The starting point as downloaded (no git), and the original it comes from."""
    monkeypatch.delenv("LITCOMPASS_HOME", raising=False)
    for k, v in (("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig")), ("GIT_CONFIG_NOSYSTEM", "1")):
        monkeypatch.setenv(k, v)
    work = tmp_path / "work" / "litcompass"
    work.mkdir(parents=True)
    research._copy_tool(str(work))
    dev, bare = tmp_path / "dev", tmp_path / "original.git"
    shutil.copytree(work, dev)
    git(dev, "init", "-q", "-b", "main")
    git(dev, "add", "-A")
    git(dev, "commit", "-q", "-m", "one")
    git(tmp_path, "clone", "-q", "--bare", str(dev), str(bare))
    monkeypatch.setattr(repo, "ORIGINAL", str(bare))
    monkeypatch.setattr(repo, "ROOT", str(work))
    return work


def hook(folder):
    r = subprocess.run([sys.executable, os.path.join(folder, ".claude", "hooks", "session_start.py")],
                       input='{"source": "startup"}', capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)["hookSpecificOutput"]


def test_two_researches_from_the_same_starting_point(start):
    before = sorted(os.listdir(start / "projects"))
    assert "STARTING POINT" in hook(start)["additionalContext"] and research.existing() == []
    a, notes = research.new("urban-green-cooling", "Città più fresche", "Alberi: \"ombra\"\nTetti verdi", "it",
                            ["Scrivere un capitolo", "b: c"], "conosco il clima")
    b, _ = research.new("solar-cells")
    assert notes == [] and [os.path.dirname(x) for x in (a, b)] == [str(start.parent)] * 2
    cfg = yaml.safe_load(open(os.path.join(a, "projects", "urban-green-cooling", "project.yaml"), encoding="utf-8"))["project"]
    assert (cfg["title"], cfg["language"], cfg["background"]) == ("Città più fresche", "it", "conosco il clima")
    assert cfg["goals"] == ["Scrivere un capitolo", "b: c"] and "ombra" in cfg["description"]
    # detached, brief saved, nothing left to save; the starting point is as before and knows its researches
    assert git(a, "remote", "get-url", "--push", "upstream") == repo.NO_PUSH and git(a, "remote") == "upstream"
    assert "projects/urban-green-cooling/project.yaml" in git(a, "ls-files") and not git(a, "status", "--porcelain")
    assert sorted(os.listdir(start / "projects")) == before
    assert research.existing() == sorted([a, b])
    assert "urban-green-cooling" in hook(start)["additionalContext"]
    ctx = hook(a)
    assert "RESEARCH JUST CREATED: urban-green-cooling" in ctx["additionalContext"] and ctx["initialUserMessage"]


def test_from_a_research_nothing_of_it_is_copied(start, monkeypatch):
    a, _ = research.new("first")
    monkeypatch.setattr(repo, "ROOT", a)
    b, _ = research.new("second")
    assert research.projects_in(b) == ["second"] and "first" not in git(b, "ls-files")


def test_without_network(start, monkeypatch):
    monkeypatch.setattr(repo, "ORIGINAL", str(start.parent / "nowhere.git"))
    (start / "projects" / "mine").mkdir()
    (start / "projects" / "mine" / "project.yaml").write_text("x: 1\n")
    (start / "private notes.txt").write_text("x\n")
    a, notes = research.new("offline")
    assert "copied from this folder" in notes[0] and research.projects_in(a) == ["offline"]
    assert not os.path.exists(os.path.join(a, "private notes.txt"))
    assert repo.ROOT == str(start)


def test_refusals_create_nothing(start, monkeypatch):
    research.new("taken")
    before = sorted(os.listdir(start.parent))
    for name, parent, why in (("Not Valid", "", "lowercase"), ("../x", "", "lowercase"), ("taken", "", "already exists"),
                              ("x", str(start / "docs"), "inside"), ("x", str(start.parent / "none"), "no such folder")):
        with pytest.raises(repo.RepoError, match=why):
            research.new(name, parent=parent)
    monkeypatch.setenv("LITCOMPASS_HOME", str(start))
    with pytest.raises(repo.RepoError, match="LITCOMPASS_HOME"):
        research.new("x")
    assert sorted(os.listdir(start.parent)) == before


def test_the_list_of_the_tool_is_complete():
    """A new file at the top of the repository must be added to TOOL, or copies without network would miss it."""
    if not os.path.isdir(os.path.join(REAL, ".git")):
        pytest.skip("not a git repository")
    top = {f.split("/")[0] for f in git(REAL, "ls-files").splitlines() if not f.startswith("projects/")}
    assert top == {t for t in research.TOOL if "/" not in t}
