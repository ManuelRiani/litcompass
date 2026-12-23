"""SessionStart hook: tells the agent where the user stands, and starts the conversation in a starting point (no project
yet) and in a research just created.

Standard library only: it runs before the requirements are installed. Any problem ends silently: AGENTS.md has the same
instructions, for tools that do not run hooks.
"""
import importlib.util
import json
import locale
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MODULES = {"requests": "requests", "yaml": "PyYAML", "networkx": "networkx", "numpy": "numpy", "scipy": "scipy",
           "matplotlib": "matplotlib", "pypdf": "pypdf", "truststore": "truststore"}
HELLO = {"it": "litcompass è pronto. Scrivi qualcosa, anche solo «ciao», e cominciamo.",
         "en": "litcompass is ready. Type anything, even just \"hi\", and we will start."}


def home():
    return os.environ.get("LITCOMPASS_HOME") or os.path.join(ROOT, "projects")


def projects():
    if not os.path.isdir(home()):
        return []
    return sorted(d for d in os.listdir(home()) if os.path.isfile(os.path.join(home(), d, "project.yaml")))


def just_created(slug):
    """Only the brief: no seeds, no graph."""
    if os.path.exists(os.path.join(home(), slug, "data", "nodes.jsonl")):
        return False
    with open(os.path.join(home(), slug, "project.yaml"), encoding="utf-8") as f:
        return any(line.startswith("seeds: []") for line in f)


def language():
    if os.name == "nt":
        import ctypes
        code = locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), "")
    else:
        code = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or ""
    return code[:2].lower() if code[:2].isalpha() else "en"


def build(source):
    sys.path.insert(0, ROOT)
    from litcompass import repo, research
    try:
        kind = repo.state()["kind"]
    except repo.RepoError:
        kind = "no git"
    others = [f"{os.path.basename(d)} ({d})" for d in research.existing()]
    others = "Researches already created next to this folder: " + ("; ".join(others) if others else "none") + "."
    if kind == "maintainer":
        return {"additionalContext": "This is the maintainer's development copy of litcompass, not a user's copy: do "
                "not start the interview unless asked. The tool itself is what is being worked on. It is also a "
                "starting point: when the user asks for a new research, follow \"Starting point\" in AGENTS.md, from "
                "step 2; never create a project in this folder. " + others}
    lang, found = language(), projects()
    missing = [pip for mod, pip in MODULES.items() if importlib.util.find_spec(mod) is None]
    lines = [f"litcompass session. System language: {lang} (use it until the user writes in another one).",
             f"Python {sys.version_info[0]}.{sys.version_info[1]} at {sys.executable}"
             + ("" if sys.version_info >= (3, 10) else " — TOO OLD, 3.10 or later is needed"),
             "Missing requirements: " + (", ".join(missing) + " (`python -m pip install -r requirements.txt`)"
                                         if missing else "none"),
             f"This copy: {repo.DESCRIPTION.get(kind, 'git is not installed')}."]
    out, hello = {}, ""
    if len(found) == 1 and just_created(found[0]):
        lines.append(f"RESEARCH JUST CREATED: {found[0]}. The brief collected in the starting point is in projects/"
                     f"{found[0]}/project.yaml: read it, do not ask again what it says. Greet in one line, sum up the "
                     "brief in 2-3 plain lines, then go on with the litcompass-setup skill from what is missing.")
        hello = "Ciao! Cominciamo questa ricerca." if lang == "it" else "Hi! Let's start this research."
    elif found:
        lines.append(f"Projects: {', '.join(found)}. Follow \"Start of a session\" in AGENTS.md: status, journal, then "
                     "propose the next step.")
    else:
        lines.append(others)
        lines.append("STARTING POINT: no research lives here, each one gets a folder of its own. Whatever the first "
                     "message is, unless it asks for something else, follow \"Starting point\" in AGENTS.md. Reply at "
                     "once, without calling any tool: 4-5 plain lines of welcome (one line if there are researches "
                     "already: then name them and ask whether to start a new one or go on with one of those), then ONE "
                     "question, what they want to research (or, if they already said it, the one thing you most need to "
                     "know next). No commands, missing packages or repository status: those are for you, to deal with "
                     "after their answer.")
        hello = ("Ciao! Ho appena aperto litcompass, cominciamo." if lang == "it"
                 else "Hi! I have just opened litcompass, let's start.")
    if hello and source == "startup":
        out = {"initialUserMessage": hello, "_system": HELLO.get(lang, HELLO["en"])}
    return {"additionalContext": "\n".join(lines), **out}


def main():
    try:
        source = json.load(sys.stdin).get("source", "startup")
    except ValueError:
        source = "startup"
    ctx = build(source)
    hello = ctx.pop("_system", None)
    out = {"hookSpecificOutput": {"hookEventName": "SessionStart", **ctx}}
    if hello:
        out["systemMessage"] = hello
    print(json.dumps(out))      # ASCII only: safe on every console


if __name__ == "__main__":
    main()
