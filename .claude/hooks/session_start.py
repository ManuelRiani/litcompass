"""SessionStart hook: tells the agent where the user stands, and starts the conversation at the first opening.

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


def projects():
    home = os.environ.get("LITCOMPASS_HOME") or os.path.join(ROOT, "projects")
    if not os.path.isdir(home):
        return []
    return sorted(d for d in os.listdir(home) if os.path.isfile(os.path.join(home, d, "project.yaml")))


def language():
    if os.name == "nt":
        import ctypes
        code = locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), "")
    else:
        code = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or ""
    return code[:2].lower() if code[:2].isalpha() else "en"


def build(source):
    sys.path.insert(0, ROOT)
    from litcompass import repo
    try:
        kind = repo.state()["kind"]
    except repo.RepoError:
        kind = "no git"
    if kind == "maintainer":
        return {"additionalContext": "This is the maintainer's development copy of litcompass, not a user's copy: do "
                "not start the first-run interview unless asked. The tool itself is what is being worked on."}
    lang, found = language(), projects()
    missing = [pip for mod, pip in MODULES.items() if importlib.util.find_spec(mod) is None]
    lines = [f"litcompass session. System language: {lang} (use it until the user writes in another one).",
             f"Python {sys.version_info[0]}.{sys.version_info[1]} at {sys.executable}"
             + ("" if sys.version_info >= (3, 10) else " — TOO OLD, 3.10 or later is needed"),
             "Missing requirements: " + (", ".join(missing) + " (`python -m pip install -r requirements.txt`)"
                                         if missing else "none"),
             f"This copy: {repo.DESCRIPTION.get(kind, 'git is not installed')}."]
    out = {}
    if found:
        lines.append(f"Projects: {', '.join(found)}. Follow \"Start of a session\" in AGENTS.md: status, journal, then "
                     "propose the next step.")
    else:
        lines.append("FIRST RUN, no project yet. Whatever the first message is, unless it asks for something else, "
                     "follow \"First run\" in AGENTS.md. Reply at once, without calling "
                     "any tool: 4-5 plain lines of welcome, then ONE question, what they are working on (or, if they "
                     "already said it, the one thing you most need to know next). No lists, commands, file names, "
                     "missing packages or repository status: those are for you, to deal with after their answer.")
        if source == "startup":
            hello = HELLO.get(lang, HELLO["en"])
            out = {"initialUserMessage": "Ciao! Ho appena aperto litcompass, cominciamo." if lang == "it"
                   else "Hi! I have just opened litcompass, let's start.", "_system": hello}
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
