"""The user's own repository, with local git repositories in place of GitHub."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from litcompass import repo

REAL = repo.ROOT


def run(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), "-c", "user.name=T", "-c", "user.email=t@t", *args],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """original (work copy + bare), and a function that puts the user in a given folder"""
    monkeypatch.delenv("LITCOMPASS_HOME", raising=False)
    for k, v in (("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig")), ("GIT_CONFIG_NOSYSTEM", "1")):
        monkeypatch.setenv(k, v)                     # nobody told git their name; no settings of this computer
    dev, bare = tmp_path / "dev", tmp_path / "original.git"
    (dev / "projects").mkdir(parents=True)
    (dev / ".gitignore").write_text("projects/*\n!projects/README.md\n")
    (dev / "projects" / "README.md").write_text("projects\n")
    (dev / "tool.py").write_text("v = 1\n")
    run(dev, "init", "-q", "-b", "main")
    run(dev, "add", "-A")
    run(dev, "commit", "-q", "-m", "one")
    run(tmp_path, "clone", "-q", "--bare", str(dev), str(bare))
    run(dev, "remote", "add", "origin", str(bare))
    monkeypatch.setattr(repo, "ORIGINAL", str(bare))

    class World:
        original = bare

        def release(self, text, message):
            (dev / "tool.py").write_text(text)
            run(dev, "commit", "-qam", message)
            run(dev, "push", "-q", "origin", "main")

        def enter(self, folder):
            monkeypatch.setattr(repo, "ROOT", str(folder))
            p = folder / "projects" / "demo"
            (p / "study" / "fulltext").mkdir(parents=True)
            (p / "project.yaml").write_text("x: 1\n")
            (p / "study" / "fulltext" / "a.json").write_text("{}")
            (p / "mine.pdf").write_bytes(b"%PDF-")
            return folder

        def clone(self):
            run(tmp_path, "clone", "-q", str(bare), str(tmp_path / "clone"))
            return self.enter(tmp_path / "clone")

        def download(self, name="zip"):
            shutil.copytree(dev, tmp_path / name, ignore=shutil.ignore_patterns(".git"))
            return self.enter(tmp_path / name)

        def mine(self):
            run(tmp_path, "init", "-q", "--bare", "-b", "main", str(tmp_path / "mine.git"))
            return str(tmp_path / "mine.git")
    return World()


def head(bare):
    return run(bare, "rev-parse", "main")


def test_clone_becomes_personal_and_never_touches_the_original(world):
    me, before = world.clone(), head(world.original)
    assert repo.state()["kind"] == "original"
    with pytest.raises(repo.RepoError, match="repo setup"):
        repo.save("x")
    repo.setup()
    assert repo.state()["kind"] == "local"
    assert subprocess.run(["git", "-C", str(me), "push", "upstream", "main"], capture_output=True).returncode != 0
    assert "only on this computer" in " ".join(repo.save("first"))
    mine = world.mine()
    repo.connect(mine)
    assert repo.state()["kind"] == "personal"
    (me / "projects" / "demo" / "WIP.md").write_text("todo\n")
    assert "1 files saved" in repo.save("second")
    files = run(mine, "ls-tree", "-r", "--name-only", "main").splitlines()
    assert "projects/demo/project.yaml" in files and "projects/demo/WIP.md" in files
    assert not any("fulltext" in f or f.endswith(".pdf") for f in files)
    assert repo.save("again")[0] == "nothing new to save"
    os.remove(me / "projects" / "demo" / "WIP.md")
    assert "1 files saved" in repo.save("deleted")
    assert head(world.original) == before


@pytest.mark.parametrize("how", ["clone", "download"])
def test_update_brings_new_versions_and_keeps_projects(world, how):
    me = getattr(world, how)()
    if how == "download":
        world.release("v = 2\n", "two")              # the original moves on before the first session
    repo.setup()
    repo.save("mine")
    world.release("v = 3\n", "three")
    out = repo.update()
    assert "- three" in out and (me / "tool.py").read_text() == "v = 3\n"
    assert (me / "projects" / "demo" / "project.yaml").exists()
    assert repo.update() == ["already up to date"]


def test_update_conflict_changes_nothing(world):
    me = world.clone()
    repo.setup()
    (me / "tool.py").write_text("v = 'mine'\n")
    with pytest.raises(repo.RepoError, match="not saved"):
        repo.update()
    run(me, "commit", "-qam", "my change")
    world.release("v = 2\n", "two")
    with pytest.raises(repo.RepoError, match="tool.py"):
        repo.update()
    assert (me / "tool.py").read_text() == "v = 'mine'\n" and not run(me, "status", "--porcelain", "-uno")


def test_refuses_the_original_public_repositories_and_the_maintainer(world, monkeypatch):
    me = world.clone()
    with pytest.raises(repo.RepoError, match="original"):
        repo.connect(str(world.original))
    monkeypatch.setattr(repo, "is_public", lambda url: True)
    with pytest.raises(repo.RepoError, match="public"):
        repo.connect("https://github.com/x/y")
    run(me, "config", "litcompass.role", "maintainer")
    for f in (repo.setup, repo.update, lambda: repo.save("x")):
        with pytest.raises(repo.RepoError, match="maintainer"):
            f()


def test_same_repository_whatever_the_url():
    for u in ("https://github.com/ManuelRiani/litcompass.git", "git@github.com:manuelriani/litcompass.git"):
        assert repo.is_original(u)
    assert not repo.is_original("https://github.com/someone/litcompass")


def test_session_hook(tmp_path):
    """The hook of a fresh copy starts the conversation; with a project it only gives the context."""
    for d in ("litcompass", ".claude"):
        shutil.copytree(os.path.join(REAL, d), tmp_path / d, ignore=shutil.ignore_patterns("__pycache__"))

    def hook(source="startup"):
        env = {k: v for k, v in os.environ.items() if k != "LITCOMPASS_HOME"}
        r = subprocess.run([sys.executable, str(tmp_path / ".claude" / "hooks" / "session_start.py")], env=env,
                           input=json.dumps({"source": source}), capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)
    out = hook()
    assert "STARTING POINT" in out["hookSpecificOutput"]["additionalContext"]
    assert out["hookSpecificOutput"]["initialUserMessage"] and out["systemMessage"]
    assert "initialUserMessage" not in hook("clear")["hookSpecificOutput"]
    (tmp_path / "projects" / "demo").mkdir(parents=True)
    (tmp_path / "projects" / "demo" / "project.yaml").write_text("seeds:\n  - doi: x\n")
    out = hook()
    assert "Projects: demo" in out["hookSpecificOutput"]["additionalContext"] and "systemMessage" not in out
    json.load(open(os.path.join(REAL, ".claude", "settings.json")))
