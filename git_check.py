"""Looks at what Git is about to save and stops you if something private is in it. Free, changes nothing.

    python git_check.py             what is about to be saved
    python git_check.py --history   everything that was ever saved, for keys only
"""
import re
import subprocess
import sys

SECRET = re.compile(r"sk-[A-Za-z0-9_\-]{20,}|lsv2_[A-Za-z0-9_]{16,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY|(?i:api_?key|secret|password|token)\s*[=:]\s*[\"'][A-Za-z0-9_\-]{16,}[\"']")
ALLOWED = (".py", ".md", ".txt", ".png", ".gitignore", ".env.example")


def git(*words):
    out = subprocess.run(["git", "-c", "core.quotepath=off", *words], capture_output=True)
    if out.returncode:
        sys.exit("Git said: " + out.stderr.decode("utf-8", "replace").strip())
    return out.stdout


def has_key(text):
    return SECRET.search(text.replace('\\"', '"'))         # a notebook writes " as \\"


def history():
    bad, commit = set(), "?"
    log = subprocess.Popen(["git", "log", "--all", "-p", "--no-color", "--format=commit %h"], stdout=subprocess.PIPE)
    for raw in log.stdout:
        line = raw.decode("utf-8", "replace")
        if line.startswith("commit "):
            commit = line.split()[1]
        elif line.startswith("+++ "):
            name = line[4:].strip().removeprefix("b/")
        elif line.startswith("+") and has_key(line):
            bad.add(f"{name}, commit {commit}: looks like a key or password")
    if log.wait():
        sys.exit("Git could not read the history.")
    if bad:
        print("STOP. A key may be in the old commits. Make a new key at the provider first, then ask Claude:\n  " + "\n  ".join(sorted(bad)))
        sys.exit(1)
    print("CLEAN HISTORY. No keys in any old commit.")


def main():
    if "--history" in sys.argv:
        return history()
    files = [f for f in git("ls-files", "-z").decode("utf-8").split("\0") if f]
    if not files:
        sys.exit("Git has no files yet. First run: git add .")
    bad = []
    for name in files:
        data = git("show", ":" + name)
        notebook = name.startswith("notebooks/") and name.endswith(".ipynb")     # already on GitHub, so only keys matter
        if not name.endswith(ALLOWED) and not notebook and not (name.startswith("evaluation/") and name.endswith(".json")):
            bad.append(f"{name}: this kind of file must stay private")
        if len(data) > 1_500_000 and not notebook:
            bad.append(f"{name}: {len(data) / 1e6:.1f} MB is too big for code")
        if not name.endswith(".png"):
            for n, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
                if has_key(line):
                    bad.append(f"{name}, line {n}: looks like a key or password")      # the line itself is never shown
    print(f"{len(files)} files checked.")
    if bad:
        print("STOP. Do not commit yet:\n  " + "\n  ".join(bad))
        sys.exit(1)
    print("CLEAN. No keys, PDFs, chats or databases. You can commit.")


if __name__ == "__main__":
    main()
