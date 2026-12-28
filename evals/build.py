"""Build the public evaluation set: a git repository and its answer key.

    python evals/build.py ../radarhound-evals

Every file in ``cases/`` holds one small change: the files before and after
it, and what is wrong with it. Each change becomes a branch of the new
repository. The answers go into ``key.json`` beside the repository, where the
reviewer cannot read them.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

CASES = Path(__file__).resolve().parent / "cases"
# A fixed author and date, so that everyone gets the same commits.
WHO = "Radarhound evals <evals@radarhound.invalid> 1767225600 +0000"
SECTION = re.compile(r"## (Key|Before: (\S+)|After: (\S+))")


class CaseError(Exception):
    """A case file or a target folder that cannot be used."""


def read_case(path):
    """Parse one case file; a CaseError names the file and the mistake."""
    try:
        return _parse(path)
    except (LookupError, TypeError, ValueError) as exc:
        raise CaseError("%s: not a case file (%s: %s)" % (
            path.name, type(exc).__name__, exc)) from exc


def _parse(path):
    intro, key, before, after = [], [], {}, {}
    part, fenced = intro, False
    for line in path.read_text(encoding="utf-8").splitlines():
        section = None if fenced else SECTION.fullmatch(line)
        if section:
            part = key
            if section[2]:
                part = before.setdefault(section[2], [])
            elif section[3]:
                part = after.setdefault(section[3], [])
        elif line.startswith("~~~"):
            fenced = not fenced
        elif fenced or part is intro:
            part.append(line)
    if (fenced or not after or not intro[0].startswith("# ")
            or not intro[2].startswith("Shape: ")):
        raise CaseError("%s: not a case file" % path.name)
    return {
        "name": path.stem,
        "title": intro[0][2:],
        "shape": intro[2][len("Shape: "):],
        "description": "\n".join(intro[3:]).strip(),
        "before": before,
        "after": after,
        "findings": [_finding(path, after, item)
                     for item in json.loads("\n".join(key))],
    }


def _finding(path, after, item):
    """A key entry with the line number of its quoted code."""
    lines = [number for number, line in enumerate(after[item["file"]], 1)
             if line.strip() == item["quote"]]
    if len(lines) != 1:
        raise CaseError("%s: the quote is on %d lines of %s" % (
            path.name, len(lines), item["file"]))
    return {"sev": item["sev"], "file": item["file"], "line": lines[0],
            "body": item["body"]}


def _data(text):
    raw = text.encode("utf-8")
    return b"data %d\n%s\n" % (len(raw), raw)


def _commit(branch, message, files):
    """The next commit of a branch, for ``git fast-import``."""
    out = [b"commit refs/heads/%s\n" % branch.encode(),
           b"committer %s\n" % WHO.encode(), _data(message)]
    for name, lines in sorted(files.items()):
        out.append(b"M 100644 inline %s\n" % name.encode())
        out.append(_data("\n".join(lines) + "\n"))
    return b"".join(out)


def _git(repo, *args, data=None):
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], input=data,
                              capture_output=True)
    except OSError as exc:
        raise CaseError("git could not be started: %s" % exc)
    if done.returncode:
        raise CaseError("git %s failed: %s" % (
            args[0], done.stderr.decode("utf-8", "replace").strip()))
    return done.stdout.decode("utf-8")


def build(out, folder=CASES):
    """Write ``repo``, ``key.json`` and ``context.json`` into ``out``."""
    out = Path(out)
    if out.exists() and not (out.is_dir() and not any(out.iterdir())):
        raise CaseError("%s is not an empty folder" % out)
    cases = [read_case(path) for path in sorted(Path(folder).glob("*.md"))]
    repo = out / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "core.autocrlf", "false")
    stream = [_commit("main", "Start", {"README.md": [
        "Every other branch of this repository is one small change."]})]
    for case in cases:
        stream.append(_commit(case["name"], "Start", case["before"]))
        stream.append(_commit(case["name"], case["title"], case["after"]))
    _git(repo, "fast-import", "--quiet", data=b"".join(stream))
    _git(repo, "reset", "-q", "--hard")
    commits = {}
    for line in _git(repo, "for-each-ref", "refs/heads", "--format="
                     "%(refname:short) %(parent) %(objectname)").splitlines():
        name, *found = line.split()
        commits[name] = found
    key, context = {}, {}
    for case in cases:
        base, head = commits[case["name"]]
        key[case["name"]] = {"base": base, "head": head,
                             "findings": case["findings"]}
        context[case["name"]] = {"title": case["title"],
                                 "description": case["description"]}
    for name, content in (("key.json", key), ("context.json", context)):
        (out / name).write_text(json.dumps(content, indent=2) + "\n",
                                encoding="utf-8")
    return cases


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", help="a new or empty folder")
    args = parser.parse_args(argv)
    try:
        cases = build(args.out)
    except CaseError as exc:
        print("build.py: %s" % exc, file=sys.stderr)
        return 2
    print("%d changes in %s. Next:" % (len(cases), Path(args.out) / "repo"))
    print("  cd %s" % (Path(args.out) / "repo"))
    print("  rh init --no-engine")
    print("  rh canary")
    print("  rh eval ../key.json --context ../context.json "
          "--no-memory --repeat 1")
    return 0


if __name__ == "__main__":
    sys.exit(main())
