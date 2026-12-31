"""GitHub pull requests: ``rh review --pr N`` and ``--post``.

Reads the pull request through :class:`GhClient` (``gh api`` with
retries; tests inject a fake client). The review range is the merge base
of the PR's base and head commits up to the head, the same range GitHub
shows in "Files changed". A head commit that is not in the local clone is
fetched from ``origin`` as ``pull/<n>/head``.

``--post`` writes one comment on the pull request. A later ``--post`` on
the same PR edits that comment instead of adding another; the comment is
found by its marker.

A review of only the newest commits (``--scope latest``) never touches
that comment: its findings may still apply. It adds a comment of its own
when it has something to say, and posts nothing otherwise.

``rh learn --from-github N`` reads the review comments of the bots in
``review_bot_users``, the replies to them, and the answers to Radarhound's
own comment. What it learns goes into later prompts, so only replies by
people of the repository count.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import urllib.parse

COMMENT_MARKER = "<!-- radarhound review -->"
# A different text on purpose: neither marker is part of the other.
LATEST_MARKER = "<!-- radarhound latest push -->"
_MAX_COMMENT_CHARS = 60000  # GitHub's limit is 65536
# Where the host makes no mention: a fenced block, a code span on one line,
# an address. The last branch is the mention itself.
_MENTION_RE = re.compile(
    r"^ {0,3}(?P<fence>`{3,}(?=[^`\n]*$)|~{3,})"
    r".*?(?:\n {0,3}(?P=fence)[`~]*[ \t\r]*$|\Z)"
    r"|(?<![\\`])(?P<tick>`+)(?!`)[^\n]*?(?<!`)(?P=tick)(?!`)"
    r"|https?://[^\s()<>]+"
    r"|(?P<at>(?<!\w)@)(?=\w)", re.MULTILINE | re.DOTALL)
# Anyone can comment on a public pull request; these belong to the repository.
_INSIDERS = ("OWNER", "MEMBER", "COLLABORATOR")


class GhError(Exception):
    """A ``gh api`` call failed."""


class GhClient:
    """Run ``gh api`` and parse the JSON. Three tries with backoff."""

    def api(self, path, method="GET", fields=None):
        args = ["gh", "api", path]
        if method != "GET":
            args[2:2] = ["-X", method]
        stdin = None
        if fields is not None:
            args += ["--input", "-"]
            stdin = json.dumps(fields)
        last_error = None
        for attempt in range(1, 4):
            try:
                completed = subprocess.run(
                    args, input=stdin, capture_output=True, text=True,
                    encoding="utf-8", errors="replace")
            except FileNotFoundError as exc:
                raise GhError(
                    "gh is not installed (https://cli.github.com): %s" % exc)
            except OSError as exc:
                raise GhError("gh could not be started: %s" % exc)
            if completed.returncode == 0:
                try:
                    return json.loads(completed.stdout or "null")
                except ValueError as exc:
                    if method != "GET":
                        # The write is done; only its answer is unreadable.
                        return None
                    raise GhError("bad JSON from gh api %s: %s" % (path, exc))
            last_error = (completed.stderr or "").strip() or (
                "exit %d" % completed.returncode)
            if method != "GET" or "404" in last_error or "401" in last_error:
                break
            if attempt < 3:
                time.sleep(2 * attempt)
        raise GhError("gh api %s failed: %s" % (path, last_error))


def repo_or_exit(root, cfg):
    """``owner/name``: config ``github_repo``, else the origin remote."""
    configured = (getattr(cfg, "github_repo", "") or "").strip()
    if configured:
        return configured
    from . import discover

    host = discover._scan_host(root, [])
    if host.get("kind") == "github" and host.get("project"):
        return host["project"]
    print(
        "radarhound: origin is not a GitHub repository; set github_repo "
        "(owner/name) in .radarhound/config.toml",
        file=sys.stderr,
    )
    raise SystemExit(2)


def fetch_pr(client, repo, number):
    data = client.api("repos/%s/pulls/%d" % (repo, number))
    return data if isinstance(data, dict) else {}


def _has_commit(root, sha):
    from . import gitutil

    try:
        gitutil.run(["cat-file", "-e", "%s^{commit}" % sha], cwd=str(root))
        return True
    except gitutil.GitError:
        return False


def _fetch_source(root, repo):
    """``origin`` when it is ``repo``, else the repo's GitHub URL.

    With ``github_repo`` naming the upstream and ``origin`` a fork, the
    fork has no ``pull/N/head`` refs for upstream pull requests.
    """
    from . import discover

    host = discover._scan_host(root, [])
    if (host.get("kind") == "github"
            and str(host.get("project") or "").lower() == repo.lower()):
        return "origin"
    return "https://github.com/%s.git" % repo


# Seconds a pull request fetch may take: no prompt can stop it (#195).
HOST_FETCH_TIMEOUT_S = 600


def ensure_commits(root, number, base_sha, head_sha, repo=None, fetch=True):
    """Fetch the PR's head (and base) when they are missing locally.

    With ``fetch`` off (``--no-fetch``, ``--dry-run``) nothing is fetched
    and a missing commit exits 2.
    """
    from . import gitutil
    from .review import _quiet_fetch_env

    for sha in (head_sha, base_sha):
        # The ids come from the API; one that is not a commit id (or that
        # starts with "-") never reaches a git command line (#195).
        if not re.match(r"^[0-9a-fA-F]{7,64}$", str(sha or "")):
            print("radarhound: pull request #%d names %r as a commit, which "
                  "is not a commit id" % (number, sha), file=sys.stderr)
            raise SystemExit(2)
    wanted = [sha for sha in (head_sha, base_sha) if not _has_commit(root, sha)]
    if not wanted:
        return
    if not fetch:
        print("radarhound: commit %s of pull request #%d is not in the local "
              "repo, and fetching is off (--no-fetch or --dry-run); fetch it "
              "with: git fetch origin pull/%d/head" % (wanted[0], number, number),
              file=sys.stderr)
        raise SystemExit(2)
    source = _fetch_source(root, repo) if repo else "origin"
    refspecs = ["pull/%d/head" % number] + [
        sha for sha in wanted if sha == base_sha]
    try:
        gitutil.run(["fetch", "--quiet", "--no-tags", "--", source] + refspecs,
                    cwd=str(root), env=_quiet_fetch_env(root),
                    timeout=HOST_FETCH_TIMEOUT_S)
    except gitutil.GitError as exc:
        print("radarhound: could not fetch pull request #%d from %s: %s"
              % (number, source, gitutil.lost_ref(exc) or exc),
                file=sys.stderr)
        raise SystemExit(2)
    for sha in wanted:
        if not _has_commit(root, sha):
            print("radarhound: commit %s of pull request #%d is not on %s; the "
                  "pull request probably changed (a force-push) while it was "
                  "read. Run the review again." % (sha, number, source),
                  file=sys.stderr)
            raise SystemExit(2)


def state_key(repo, number):
    """The state.json key of a pull request: never a plain branch name.

    A fork's head branch is often ``main`` or ``patch-1``; keyed by that,
    a PR review and a local review of ``main`` would share one entry.
    """
    return "github:%s#%d" % (repo.lower(), number)


def resolve_pr(root, client, repo, number, fetch=True):
    """Return (merge-base sha, head sha, state key, title, body)."""
    from . import gitutil

    data = fetch_pr(client, repo, number)
    head = data.get("head") or {}
    base = data.get("base") or {}
    head_sha = head.get("sha") or ""
    base_tip = base.get("sha") or ""
    if not head_sha or not base_tip:
        print("radarhound: pull request #%d not found in %s" % (number, repo),
              file=sys.stderr)
        raise SystemExit(2)
    ensure_commits(root, number, base_tip, head_sha, repo=repo, fetch=fetch)
    try:
        merge_base = gitutil.run(["merge-base", base_tip, head_sha],
                                 cwd=str(root)).strip()
    except gitutil.GitError as exc:
        # Only a full clone says "false"; --unshallow fails there.
        full = gitutil.run(["rev-parse", "--is-shallow-repository"],
                           cwd=str(root)).strip() == "false"
        hint = ("The clone is not shallow, so the two may share no history: "
                "check the base branch of the pull request" if full else
                "A shallow clone may not reach it: run git fetch --unshallow, "
                "then the review again")
        print("radarhound: git found no merge base for pull request #%d (base "
              "%s, head %s). %s. (%s)"
              % (number, base_tip[:7], head_sha[:7], hint, exc),
              file=sys.stderr)
        raise SystemExit(2)
    return (merge_base, head_sha, state_key(repo, number),
            data.get("title") or "", data.get("body") or "")


def _location(finding):
    path = finding.get("file", "")
    start = finding.get("line_start")
    end = finding.get("line_end")
    if start and end and end != start:
        return "%s:%s-%s" % (path, start, end)
    if start:
        return "%s:%s" % (path, start)
    return path


def _short_range(rng):
    """``<sha>..<sha>`` with each full commit id cut to 7 characters."""
    parts = str(rng or "").split("..")
    if len(parts) == 2 and all(
            len(part) == 40 and all(c in "0123456789abcdef" for c in part)
            for part in parts):
        return "%s..%s" % (parts[0][:7], parts[1][:7])
    return str(rng or "")


def is_partial(payload):
    """True when the review looked only at the commits since the last one."""
    return (payload.get("scope_choice") == "latest"
            and bool(payload.get("incremental")))


def _shown_heads(payload):
    """Group heads that the change introduced (what a comment lists)."""
    from . import output as output_mod

    heads = [f for f in (payload.get("findings") or [])
             if isinstance(f, dict)
             and ("group" not in f or f.get("group_head"))]
    return heads, [f for f in heads if not output_mod._head_is_preexisting(f)]


def has_news(payload):
    """True when a review of the latest push has something to post:
    a finding, or a warning that it could not finish."""
    if (payload.get("status") or "reviewed") not in ("reviewed", "skipped"):
        return True
    return bool(_shown_heads(payload)[1])


def _blob_link(repo, head_sha):
    """The link builder of a GitHub repository, None without both names."""
    if not repo or not head_sha:
        return None

    def link(path, start, end):
        anchor = "#L%s" % start
        if end and end != start:
            anchor += "-L%s" % end
        return "https://github.com/%s/blob/%s/%s%s" % (
            repo, head_sha, path, anchor)

    return link


def comment_body(payload, repo=None, head_sha=None, link=None,
                 host="GitHub"):
    """The PR comment: a summary line, then one block per finding.

    ``link(path, start, end)`` gives the web address of a finding's lines;
    without it the lines link to ``repo`` on GitHub.

    One block per group head, most severe first. Findings that were there
    before the change are counted in one line and not listed: the comment
    is about what the pull request introduced.
    """
    from . import output as output_mod
    from .engines import mask_private

    heads, findings = _shown_heads(payload)
    older = len(heads) - len(findings)
    partial = is_partial(payload)
    order = ["Critical", "Major", "Minor", "Trivial", "Nitpick"]

    def _severity(finding):
        return output_mod._shown_severity(finding) or "Minor"

    findings.sort(key=lambda f: order.index(_severity(f))
                  if _severity(f) in order else len(order))
    link = link or _blob_link(repo, head_sha)
    status = payload.get("status") or "reviewed"
    if partial:
        lines = [LATEST_MARKER, "## Radarhound review of the latest push", ""]
    else:
        lines = [COMMENT_MARKER, "## Radarhound review", ""]
    rng = _short_range(payload.get("range"))
    if status == "skipped":
        reason = str((payload.get("decision") or {}).get("reason") or "")
        if reason.startswith("skipped: "):
            reason = reason[len("skipped: "):]
        # The first clause says why; the rest is per-file detail that
        # belongs in the report.
        reason = reason.split(";")[0].strip()
        lines.append("Nothing to review in `%s`%s" % (
            rng, ": %s." % reason if reason else "."))
    elif not findings:
        lines.append("No findings in `%s`." % rng)
    else:
        counts = {}
        for finding in findings:
            sev = _severity(finding)
            counts[sev] = counts.get(sev, 0) + 1
        summary = ", ".join(
            "%d %s" % (counts[sev], sev)
            for sev in order + sorted(set(counts) - set(order))
            if sev in counts)
        unsure = sum(map(output_mod._is_unsure, findings))
        if unsure:
            summary += " (%d unsure)" % unsure
        lines.append("%d finding%s in `%s`: %s." % (
            len(findings), "" if len(findings) == 1 else "s", rng, summary))
    if older and status != "skipped":
        lines.append("")
        lines.append("%d problem%s that %s there before this change %s not "
                     "listed here; see the full report." % (
                         older, "" if older == 1 else "s",
                         "was" if older == 1 else "were",
                         "is" if older == 1 else "are"))
    if partial:
        lines.append("")
        lines.append("Only the commits since the last review were checked "
                     "(`--scope latest`). Findings in earlier comments are "
                     "not repeated here.")
        # #187: files changed only by merging the base into the branch
        # were left out; the PR reader is told which.
        note = str(payload.get("scope_note") or "")
        if "merging the base" in note:
            lines.append("")
            lines.append(note[:1].upper() + note[1:] + ".")
    elif payload.get("scope_note"):
        lines.append("")
        lines.append("`--scope latest` was asked for, but the whole range "
                     "was checked (%s)." % str(
                         payload.get("scope_note")).split(", so ")[0])
    if status not in ("reviewed", "skipped"):
        # The report's own first line says what was not checked and why
        # (a failed ask step, a spent budget, a computer that slept).
        try:
            why = output_mod.incomplete_warning(payload) or ""
        except Exception:
            why = ""
        prefix = "> INCOMPLETE REVIEW: "
        if why.startswith(prefix):
            why = why[len(prefix):]
        lines.append("")
        lines.append("**This review is incomplete; some code was not "
                     "checked.**" + (" " + why if why else ""))
    # A step that ran on another engine than the config names, as in the
    # report header; skipped reviews too, since a classifier picks those.
    engine_notes = [str(note) for note in payload.get("engine_notes") or []
                    if note]
    if engine_notes:
        lines.append("")
        for note in engine_notes:
            lines.append("- Engine note: %s" % note)
    rules_line = output_mod._rules_changed_line(payload.get("rules_changed"))
    if rules_line:
        lines += ["", rules_line + "."]
    # #25: nobody else sees what the reviewer was told.
    stated = output_mod.statement_lines(payload)
    if stated:
        lines += ["", "Left out because of a statement by the person who "
                      "started this review:", ""]
        lines += [mask_private(line) for line in stated[:20]]
        if len(stated) > 20:
            lines.append("- %d more, in the full report" % (len(stated) - 20))
    blocks = []
    for finding in findings:
        location = _location(finding)
        if link and finding.get("file") and finding.get("line_start"):
            path = urllib.parse.quote(str(finding["file"]), errors="replace")
            location = "[%s](%s)" % (output_mod._code(location), link(
                path, finding.get("line_start"), finding.get("line_end")))
        elif location:
            location = output_mod._code(location)
        else:
            # #171 review: no empty code span for a finding with no file.
            location = "(no file location)"
        similar = len(finding.get("also") or [])
        notes = ("" if output_mod._is_code_finding(finding)
                 else output_mod._label_notes(finding))
        unsure = output_mod._is_unsure(finding)
        if unsure:
            notes += " (unsure)"
        block = ["", "### %s: %s%s" % (_severity(finding),
                                        mask_private(finding.get("title", "")),
                                        notes),
                 location + output_mod.line_mark(finding)
                 + (" (+%d similar)" % similar if similar else ""),
                 "", mask_private(finding.get("body", "")).strip()]
        if finding.get("trigger"):
            block += ["", "**Trigger:** %s" % mask_private(
                finding["trigger"]).strip()]
        if unsure:
            block += ["", "**Not confirmed:** %s" % (
                output_mod._one_line(
                    mask_private(finding.get("unsure_why") or ""))
                or "it needs a human look")]
        from . import output as output_mod

        bad_cites = output_mod.bad_cites_line(finding)
        if bad_cites:
            block += ["", "**%s**" % bad_cites]
        moved = output_mod.relocated_cites_line(finding)
        if moved:
            block += ["", "_%s_" % moved]
        same_at = output_mod.same_at_line(finding)
        if same_at:
            block += ["", same_at]
        other_age = output_mod.other_age_line(finding)
        if other_age:
            block += ["", other_age]
        unread = output_mod.source_unread_line(finding)
        if unread:
            block += ["", "_%s_" % unread]
        cited = output_mod.cited_ids_line(payload, finding)
        if cited:
            block += ["", "_%s_" % cited]
        block.append("<!-- radarhound fp=%s -->" % finding.get("fp", ""))
        blocks.append("\n".join(block))
    # The empty line matters: text directly above "---" becomes a heading.
    footer = "\n".join(["", "", "---",
                        "<sub>[Radarhound](https://github.com/mohammedsaif1990/radarhound) "
                        "review %s</sub>" % payload.get("id", "")]) + "\n"
    cut_note = ("\n\n*%d more finding%s did not fit in a %s comment; the "
                "full report is %s.md on the reviewer's machine.*")
    body = "\n".join(lines)
    reserve = len(footer) + len(cut_note) + 40
    for index, block in enumerate(blocks):
        # Whole findings only: a cut never lands inside one.
        if len(body) + 1 + len(block) > _MAX_COMMENT_CHARS - reserve:
            left = len(blocks) - index
            body += cut_note % (left, "" if left == 1 else "s", host,
                                payload.get("id", ""))
            break
        body += "\n" + block
    return _no_mentions(body) + footer


def _no_mentions(text):
    """``text`` in which an ``@word`` notifies nobody (#388).

    A finding may name a decorator, a package scope or a person; posted as
    it is, each becomes a mention. An invisible space after the ``@`` keeps
    the words and stops that. Code and addresses stay as they are.
    """
    return _MENTION_RE.sub(
        lambda found: "@\u200b" if found.group("at") else found.group(0),
        text)


def _viewer(client):
    """The login ``gh`` is signed in as."""
    try:
        data = client.api("user")
    except GhError:
        # The token of a workflow job may not read /user.
        data = client.api("graphql", method="POST",
                          fields={"query": "{viewer{login}}"})
        data = ((data or {}).get("data") or {}).get("viewer")
    login = (data or {}).get("login") if isinstance(data, dict) else None
    if not login:
        raise GhError("could not read the signed-in GitHub user (gh auth status)")
    return login


def _find_own_comment(client, repo, number):
    """The signed-in user's whole-PR Radarhound comment, if any.

    A comment by anyone else is never edited, even when it carries the
    marker (someone may have quoted it).
    """
    login = _viewer(client).lower()
    page = 1
    while page <= 20:
        items = client.api("repos/%s/issues/%d/comments?per_page=100&page=%d"
                           % (repo, number, page))
        if not isinstance(items, list):
            return None
        for item in items:
            if (isinstance(item, dict)
                    and COMMENT_MARKER in str(item.get("body") or "")
                    and str((item.get("user") or {}).get("login") or "").lower()
                    == login):
                return item
        if len(items) < 100:
            return None
        page += 1
    return None


def post_review(client, repo, number, body, partial=False):
    """Create or update the Radarhound comment. Returns (url, updated).

    The whole-PR comment is edited in place. A review of the latest push
    (``partial``) always gets a new comment of its own. It cannot be
    posted twice: once it is saved, a second run finds no newer commits.
    """
    existing = None if partial else _find_own_comment(client, repo, number)
    if existing and existing.get("id"):
        data = client.api("repos/%s/issues/comments/%s" % (repo, existing["id"]),
                          method="PATCH", fields={"body": body})
        return (data or {}).get("html_url") or existing.get("html_url"), True
    data = client.api("repos/%s/issues/%d/comments" % (repo, number),
                      method="POST", fields={"body": body})
    return (data or {}).get("html_url"), False


class PostTarget:
    """Where ``--post`` writes: one GitHub pull request."""

    error = GhError

    def __init__(self, client, repo, number):
        self.client = client
        self.repo = repo
        self.number = number
        self.label = "pull request #%d" % number
        # Lower case, as state_key: the configured and the origin spelling
        # of the repo may differ in case.
        self.key = "%s#%d" % (str(repo).lower(), number)

    def post(self, payload, head_sha):
        """Post ``payload`` as the review comment; (url, updated)."""
        return post_review(
            self.client, self.repo, self.number,
            comment_body(payload, self.repo, head_sha),
            partial=is_partial(payload))


def _all_comments(client, path):
    """Every comment of a list, oldest first."""
    items = []
    for page in range(1, 51):
        data = client.api("%s?per_page=100&page=%d" % (path, page))
        if not isinstance(data, list):
            raise GhError("gh api %s gave no list" % path)
        items += [item for item in data if isinstance(item, dict)]
        if len(data) < 100:
            return items
    raise GhError("gh api %s has more than 50 pages" % path)


def _login(comment):
    return str((comment.get("user") or {}).get("login") or "")


def _bot_name(login, users):
    """The entry of ``review_bot_users`` that ``login`` is, or None.

    GitHub ends the login of an app in ``[bot]``; the setting may leave
    that out."""
    login = login.lower()
    for user in users:
        if login in (str(user).lower(), str(user).lower() + "[bot]"):
            return user
    return None


def _bot_threads(comments, users):
    """(threads that a review bot started, number of comments left out).

    A thread has the shape of a GitLab discussion, for
    ``gitlab.learn_from_threads``. Anybody can register a login without
    the ending ``[bot]``, so such a bot must belong to the repository.
    """
    threads = {}
    left_out = 0
    for item in comments:
        login = _login(item)
        bot = _bot_name(login, users)
        app = bot is not None and login.lower().endswith("[bot]")
        start = item.get("in_reply_to_id")
        if start not in threads and (start is not None or bot is None):
            continue
        if not app and item.get("author_association") not in _INSIDERS:
            left_out += 1
            continue
        threads.setdefault(start or item.get("id"), []).append({
            "id": item.get("id"),
            "type": "DiffNote",
            "author": {"username": bot or login},
            "body": str(item.get("body") or "").replace("\r\n", "\n"),
            "position": {
                "new_path": item.get("path"),
                "new_line": item.get("line") or item.get("original_line")},
        })
    return [{"notes": notes} for notes in threads.values()], left_out


def _plain(text):
    """The words of ``text`` only: quoting changes the markup."""
    return " %s " % " ".join(re.findall(r"\w+", str(text or "").lower()))


#: A line that opens or closes a code block. "```x```" is code in a line.
_FENCE_RE = re.compile(r"\s*(`{3,}|~{3,})([^`]*)$")


def _answers(body):
    """(quoted lines, the text below them) for every quote of a comment."""
    pairs = []
    quote, text = [], []
    code = ""
    for line in body.splitlines() + [None]:
        fence = _FENCE_RE.match(line or "")
        if fence and not code:
            code = fence.group(1)
        elif fence and fence.group(1).startswith(code) and (
                not fence.group(2).strip()):
            code = ""
        if line is None or not code and line.lstrip().startswith(">"):
            answer = "\n".join(text).strip()
            if answer:
                pairs.append((quote, answer))
                quote = []
            text = []
            quote.append(line or "")
        elif quote:
            text.append(line)
    return pairs


def _posted_threads(comments, reviews):
    """(threads on the findings of the posted review, comments left out).

    The conversation of a pull request has no threads. A comment answers a
    finding when it quotes the finding's title and has text below the quote.
    The titles come from the reports of this pull request, because the next
    ``--post`` edits the comment. A quote that names two findings is left
    alone.
    """
    titles = {}
    for payload in sorted(reviews, key=lambda item: str(item.get("id"))):
        here = {}
        for finding in _shown_heads(payload)[1]:
            title = _plain(finding.get("title"))
            here[title] = None if title in here else finding.get("fp")
        titles.update(here)
    titles.pop(_plain(""), None)
    threads = []
    left_out = 0
    posted = False
    for item in comments:
        body = str(item.get("body") or "").replace("\r\n", "\n")
        if body.startswith((COMMENT_MARKER, LATEST_MARKER)):
            posted = True
            continue
        if not posted:
            continue
        for quote, answer in _answers(body):
            named = set()
            for line in quote:
                found = [t for t in titles if t in _plain(line)]
                if found:
                    # One title may be part of a longer one.
                    named.add(titles[max(found, key=len)])
            if len(named) != 1 or None in named:
                continue
            if item.get("author_association") not in _INSIDERS:
                left_out += 1
                continue
            threads.append({"notes": [
                {"id": None, "body": "<!-- radarhound fp=%s -->" % named.pop()},
                {"id": item.get("id"), "body": answer,
                 "author": {"username": _login(item)}}]})
    return threads, left_out


def learn_from_github(root, number, cfg=None, client=None, memory_dir=None):
    """Learn from one pull request; returns the summary dict of
    ``gitlab.learn_from_threads``. ``client`` is a ``GhClient``."""
    from . import config as config_mod
    from . import gitlab as gitlab_mod

    if cfg is None:
        cfg = config_mod.load(root)
    if client is None:
        client = GhClient()
    repo = repo_or_exit(root, cfg)
    data = fetch_pr(client, repo, number)
    head = data.get("head") or {}
    base = data.get("base") or {}
    reviews = gitlab_mod.rh_reviews_for_branch(root, state_key(repo, number))
    if head.get("repo") and (head["repo"].get("full_name")
                             == (base.get("repo") or {}).get("full_name")):
        # Not for a fork: its branch is often called main, as is ours.
        reviews += gitlab_mod.rh_reviews_for_branch(root, head.get("ref"))
    users = getattr(cfg, "review_bot_users", []) or []
    if not users:
        print("radarhound: review_bot_users is empty in "
              ".radarhound/config.toml, so no review bot is read")
    threads, left_out = _bot_threads(_all_comments(
        client, "repos/%s/pulls/%d/comments" % (repo, number)), users)
    answers, more = _posted_threads(_all_comments(
        client, "repos/%s/issues/%d/comments" % (repo, number)), reviews)
    left_out += more
    if left_out:
        print("radarhound: %d comment%s left out: not by an owner, member "
              "or collaborator of %s"
              % (left_out, "" if left_out == 1 else "s", repo))
    return gitlab_mod.learn_from_threads(
        root, cfg, threads + answers, "#%d" % number,
        "%s#%d" % (repo.lower(), number), reviews,
        "pull request #%d" % number, head.get("sha") or "", memory_dir)


__all__ = [
    "COMMENT_MARKER",
    "LATEST_MARKER",
    "GhClient",
    "GhError",
    "PostTarget",
    "comment_body",
    "ensure_commits",
    "fetch_pr",
    "has_news",
    "is_partial",
    "learn_from_github",
    "post_review",
    "repo_or_exit",
    "resolve_pr",
    "state_key",
]
