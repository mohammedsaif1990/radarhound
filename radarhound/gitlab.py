"""GitLab merge requests: ``rh learn --from-gitlab <mr>`` (B2), and the
note that ``rh review --mr N --post`` writes (#10, see ``PostTarget``).

Reads ``projects/<p>/merge_requests/<mr>`` (for ``source_branch``)
and ``.../discussions`` through :class:`GlabClient` (``glab api`` with
retries; tests inject a fake client with canned JSON). Pagination:
``per_page=100&page=N`` until a page has fewer than 100 items.

Review-bot findings are discussions whose first note has
``type == "DiffNote"`` and an author username in ``review_bot_users``.
A thread about one Radarhound finding carries the marker
``<!-- radarhound fp=<16 hex> -->``. The note that ``--post`` writes holds
every finding of a review, so a reply to it names none of them and is left
out. Misses come from one matcher
call on ``verify_engine`` with tools off. Idempotent via
``memory/learned_mrs.json``. Then distill (when ``distill_every`` is
reached).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from . import fsutil

SEVERITIES = ("Critical", "Major", "Minor")
ALL_SEVERITIES = ("Critical", "Major", "Minor", "Trivial", "Nitpick")
SEVERITY_RE = re.compile(r"Critical|Major|Minor|Trivial|Nitpick")
TITLE_RE = re.compile(
    "^\\*\\*([^*\\n]{8,220})\\*\\*[ \\t]*$", re.MULTILINE)
MARKER_RE = re.compile(r"<!--\s*radarhound\s+fp=([0-9a-f]{16})\s*-->")
FIXED_RE = re.compile(r"\bfixed\b", re.IGNORECASE)
#: "not fixed yet", "isn't fixed", "fixed now?", "is this fixed, or what?",
#: "fixed, or not?"; the verb of a question starts its clause, so "we have it
#: fixed, can you look?" says that it is
NOT_FIXED_RE = re.compile(
    r"(?:\b(?:not|never)\b|n['\u2019]t\b)[^.,;\n]*\bfixed\b"
    r"|\bfixed\b[^.,;!\n]*\?"
    r"|(?:^|[-.,;:!?\n(])[ \t]*(?:@[\w-]+[ \t]+)?(?:(?:and|but|so)[ \t]+)?"
    r"(?:is|are|was|were|has|have|do|does|did)\s+"
    r"(?:this|that|it|these|they|you|we|i)\b(?!\s+and\s+fixed\b)"
    r"[^.,;!?\n]*\bfixed\b[^.!\n]*\?"
    r"|\bfixed\b[^.,;!?\n]*,\s*or\b[^.!\n]*\?", re.IGNORECASE)
SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")

LEARNED_FILE = "memory/learned_mrs.json"
#: GitLab's access level of a Reporter. Anyone can comment on a merge
#: request of a public project; who has this role belongs to it.
MEMBER_LEVEL = 20
MATCH_TASK_NAME = "match.md"


def _now():
    return datetime.now(timezone.utc).isoformat()


class GlabError(Exception):
    """A ``glab api`` call failed."""


class GlabClient:
    """Run ``glab api <path>`` (list of args) and parse the JSON.

    Six tries with ``2 s x try`` backoff; a write is sent once.
    """

    def api(self, path, method="GET", fields=None):
        """Call ``path``, with ``fields`` as a JSON body; return the JSON."""
        args = ["glab", "api"] + (
            list(path) if isinstance(path, (list, tuple)) else [path]
        )
        if method != "GET":
            args += ["-X", method]
        stdin = None
        if fields is not None:
            # glab sends --input as it is and names no type for it.
            args += ["-H", "Content-Type: application/json", "--input", "-"]
            stdin = json.dumps(fields)
        last_error = None
        for attempt in range(1, 7):
            try:
                completed = subprocess.run(
                    args,
                    input=stdin,
                    capture_output=True,
                    text=True,
                    encoding="utf-8", errors="replace",
                )
            except FileNotFoundError as exc:
                raise GlabError("glab executable not found: %s" % exc)
            except OSError as exc:
                raise GlabError("glab could not be started: %s" % exc)
            if completed.returncode == 0:
                try:
                    return json.loads(completed.stdout or "null")
                except ValueError as exc:
                    if method != "GET":
                        # The write is done; only its answer is unreadable.
                        return None
                    last_error = "bad JSON: %s" % exc
                break
            last_error = (completed.stderr or "").strip() or (
                "exit %d" % completed.returncode
            )
            if method != "GET":
                # The write may have arrived; a second one could post twice.
                break
            if attempt < 6:
                time.sleep(2 * attempt)
        raise GlabError("glab api failed: %s" % last_error)


def encode_project(project):
    """URL-encode a GitLab project path (``/`` -> ``%2F``)."""
    return str(project).replace("/", "%2F")


def _project_or_exit(cfg):
    project = getattr(cfg, "gitlab_project", "") or ""
    if not project:
        print(
            "radarhound: set gitlab_project in "
            ".radarhound/config.toml",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return project


def _has_commit(root, sha):
    from . import gitutil

    try:
        gitutil.run(["cat-file", "-e", "%s^{commit}" % sha], cwd=str(root))
        return True
    except gitutil.GitError:
        return False


def _fetch_remote(root, project):
    """The remote whose URL names ``project``, else ``origin``.

    A clone's ``origin`` can be another local checkout; GitLab's
    ``refs/merge-requests/N/head`` only exist on the GitLab remote.
    """
    from . import gitutil

    try:
        out = gitutil.run(["remote", "-v"], cwd=str(root))
    except gitutil.GitError:
        return "origin"
    wanted = str(project or "").lower().strip("/")
    for line in out.splitlines():
        parts = line.split()
        # Only fetch URLs: a remote's pushurl can name the project while
        # its url is a mirror without the merge-request refs.
        if len(parts) < 3 or parts[2] != "(fetch)":
            continue
        url = parts[1].lower().replace("\\", "/").rstrip("/")
        if url.endswith(".git"):
            url = url[:-4]
        if wanted and (url.endswith("/" + wanted) or url.endswith(":" + wanted)):
            return parts[0]
    return "origin"


def _safe_ref(name):
    """``name`` when it is a plain branch name, else a placeholder.

    The name comes from the API and is printed in a command to run; a
    name with shell characters is never shown as one.
    """
    name = str(name or "")
    if re.match(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$", name):
        return name
    return "<target branch>"


def ensure_mr_commits(root, project, number, base_sha, head_sha, fetch=True,
                      target_branch=""):
    """Fetch the MR's head (and base) when they are missing locally.

    With ``fetch`` off (``--no-fetch``, ``--dry-run``) nothing is
    fetched and a missing commit exits 2, naming the fetch to run.
    """
    from . import gitutil
    from .github import HOST_FETCH_TIMEOUT_S
    from .review import _quiet_fetch_env

    for sha in (head_sha, base_sha):
        # The ids come from the API; one that is not a commit id (or that
        # starts with "-") never reaches a git command line.
        if not re.match(r"^[0-9a-fA-F]{7,64}$", str(sha or "")):
            print("radarhound: MR !%d names %r as a commit, which is not a "
                  "commit id" % (number, sha), file=sys.stderr)
            raise SystemExit(2)
    wanted = [sha for sha in (head_sha, base_sha) if not _has_commit(root, sha)]
    if not wanted:
        return
    remote = _fetch_remote(root, project)
    refspec = "refs/merge-requests/%d/head" % number
    if not fetch:
        print("radarhound: commit %s of MR !%d is not in the local repo, and "
              "fetching is off (--no-fetch or --dry-run); fetch it with: "
              "git fetch %s %s" % (wanted[0], number, remote, refspec),
              file=sys.stderr)
        raise SystemExit(2)
    try:
        gitutil.run(["fetch", "--quiet", "--no-tags", "--", remote, refspec],
                    cwd=str(root), env=_quiet_fetch_env(root),
                    timeout=HOST_FETCH_TIMEOUT_S)
    except gitutil.GitError as exc:
        print("radarhound: could not fetch MR !%d from %s: %s"
              % (number, remote, gitutil.lost_ref(exc) or exc),
                file=sys.stderr)
        raise SystemExit(2)
    base_error = None
    if not _has_commit(root, base_sha):
        # Not every server serves a commit by id; keep the reason for the
        # message below.
        try:
            gitutil.run(["fetch", "--quiet", "--no-tags", "--", remote,
                         base_sha],
                        cwd=str(root), env=_quiet_fetch_env(root),
                        timeout=HOST_FETCH_TIMEOUT_S)
        except gitutil.GitError as exc:
            # git's own words, not the command line.
            lines = [line.strip() for line in
                     (getattr(exc, "stderr", "") or str(exc)).splitlines()
                     if line.strip()]
            # The first "error:" line names the cause; a later "fatal:"
            # line is often only "the remote end hung up".
            errors = [line for line in lines if line.startswith("error: ")]
            base_error = (errors[0] if errors
                          else (lines[-1] if lines else "fetch failed"))
            for prefix in ("error: ", "fatal: "):
                if base_error.startswith(prefix):
                    base_error = base_error[len(prefix):]
    for sha in wanted:
        if not _has_commit(root, sha):
            if sha == base_sha and base_error:
                print("radarhound: the base commit %s of MR !%d could not be "
                      "fetched from %s (%s); run `git fetch %s %s` (with "
                      "--unshallow in a shallow clone), then the review "
                      "again; if the target branch was rewritten since the "
                      "MR was opened, rebase the MR" % (
                          sha, number, remote, base_error, remote,
                          _safe_ref(target_branch)),
                      file=sys.stderr)
            else:
                print("radarhound: commit %s of MR !%d is not on %s; the "
                      "merge request probably changed (a force-push) while "
                      "it was read. Run the review again."
                      % (sha, number, remote), file=sys.stderr)
            raise SystemExit(2)


def fetch_mr(client, project, mr_number):
    """Fetch ``projects/<p>/merge_requests/<mr>`` (diff_refs fetch).

    Project path is URL-encoded (``/`` -> ``%2F``). Returns the MR
    dict (``{}`` when the API returns a non-dict).
    """
    encoded = encode_project(project)
    data = client.api(
        "projects/%s/merge_requests/%d" % (encoded, mr_number))
    return data if isinstance(data, dict) else {}


def _paged(client, base, max_pages=50):
    """GET ``base`` with ``per_page=100&page=N`` until a short page."""
    items = []
    page = 1
    while True:
        if page > max_pages:
            raise GlabError(
                "pagination exceeded %d pages for %s" % (max_pages, base)
            )
        sep = "&" if "?" in base else "?"
        path = "%s%sper_page=100&page=%d" % (base, sep, page)
        data = client.api(path)
        if isinstance(data, dict):
            return data
        if not isinstance(data, list):
            return items
        items.extend(data)
        if len(data) < 100:
            break
        page += 1
    return items


def _no_quick_actions(text):
    """``text`` with no line that GitLab would run as a quick action.

    GitLab carries out a line of a note that starts with ``/merge``,
    ``/close`` or another command, as the user who posted it. The text of a
    finding comes from an engine that read the change under review. A
    backslash keeps the line as text; a path such as ``/usr/bin`` is no
    command and stays. GitLab drops every carriage return first, so none is
    left in front of a slash.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"(?m)^/(?=[A-Za-z_]+(?![\w/.-]))", r"\\/", text)


def _find_own_note(client, notes_path):
    """The signed-in user's whole-MR Radarhound note, if any.

    A note by anyone else is never edited, and neither is one that only
    quotes the marker.
    """
    from .github import COMMENT_MARKER

    user = client.api("user")
    login = user.get("username") if isinstance(user, dict) else None
    if not login:
        raise GlabError(
            "could not read the signed-in GitLab user (glab auth status)")
    notes = _paged(client, notes_path)
    if not isinstance(notes, list):
        raise GlabError("could not read the notes of the merge request")
    for note in notes:
        if (isinstance(note, dict) and not note.get("system")
                and str(note.get("body") or "").startswith(COMMENT_MARKER)
                and str((note.get("author") or {}).get("username") or "")
                .lower() == str(login).lower()):
            return note
    return None


class PostTarget:
    """Where ``--post`` writes: one GitLab merge request.

    The same rules as on GitHub: one note, edited by the next ``--post``;
    a review of only the newest commits gets a note of its own.
    """

    error = GlabError

    def __init__(self, client, project, number, web_url=""):
        self.client = client
        self.number = number
        self.web_url = str(web_url or "")
        self.notes_path = "projects/%s/merge_requests/%d/notes" % (
            encode_project(project), number)
        self.label = "merge request !%d" % number
        self.key = "%s!%d" % (str(project).lower(), number)

    def _link(self, head_sha):
        """The link builder of the project, None when its address is not
        known. GitLab writes a range as ``#L3-7``."""
        base = re.split(r"/(?:-/)?merge_requests/", self.web_url)[0]
        if not base or base == self.web_url or not head_sha:
            return None

        def link(path, start, end):
            anchor = "#L%s" % start
            if end and end != start:
                anchor += "-%s" % end
            return "%s/-/blob/%s/%s%s" % (base, head_sha, path, anchor)

        return link

    def post(self, payload, head_sha):
        """Post ``payload`` as the review note; (url, updated)."""
        from .github import comment_body, is_partial

        body = _no_quick_actions(comment_body(
            payload, link=self._link(head_sha), host="GitLab"))
        own = (None if is_partial(payload)
               else _find_own_note(self.client, self.notes_path))
        if own and own.get("id"):
            path, method = "%s/%s" % (self.notes_path, own["id"]), "PUT"
        else:
            path, method = self.notes_path, "POST"
        note = self.client.api(path, method=method, fields={"body": body})
        note_id = (note.get("id") if isinstance(note, dict) else None)
        url = ("%s#note_%s" % (self.web_url, note_id)
               if self.web_url and note_id else None)
        return url, method == "PUT"


def decline_regex():
    """Compile the shipped DECLINE regex (case-insensitive)."""
    from . import botimport as botimport_mod

    return botimport_mod.decline_pattern()


def parse_bot_note(body, position, decline_re=None):
    """Parse a review-bot first-note body into a finding dict.

    Returns ``None`` when no severity/title can be read. ``body`` is
    the text after the title line up to the first ``<details>`` (first
    1500 chars); ``replies`` are filled in by the caller.
    """
    text = body or ""
    sev_match = SEVERITY_RE.search(text[:400])
    severity = sev_match.group(0) if sev_match else None
    title_match = TITLE_RE.search(text)
    title = title_match.group(1).strip() if title_match else None
    if severity is None or title is None:
        return None
    after = text[title_match.end():]
    after = after.split("<details>")[0].strip()[:1500]
    position = position or {}
    return {
        "severity": severity,
        "title": title,
        "body": after,
        "file": position.get("new_path"),
        "line": position.get("new_line"),
        "replies": [],
    }


def _is_changed_line_note(note):
    body = note.get("body") or ""
    return body.lower().startswith("changed this line")


def discussion_replies(discussion, first_id):
    """Later notes by other authors (changed-line system notes kept)."""
    first_author = None
    notes = discussion.get("notes") or []
    for note in notes:
        if note.get("id") == first_id:
            author = note.get("author") or {}
            first_author = author.get("username")
            break
    replies = []
    for note in notes:
        if note.get("id") == first_id:
            continue
        author = (note.get("author") or {}).get("username")
        if author == first_author:
            continue
        if note.get("system"):
            if _is_changed_line_note(note):
                replies.append(note)
            continue
        replies.append(note)
    return replies


def _has_decline(replies, decline_re):
    for note in replies:
        if decline_re.search(note.get("body") or ""):
            return note
    return None


def _branch_matches(branch, source_branch, remotes):
    if not branch or not source_branch:
        return False
    if branch == source_branch:
        return True
    for remote in remotes or []:
        if branch == "%s/%s" % (remote, source_branch):
            return True
    return False


def _is_detached(branch, head_sha=None):
    if not branch:
        return True
    if head_sha and branch == head_sha:
        return True
    return bool(SHA_RE.match(str(branch)))


def _remotes(root):
    from . import gitutil

    try:
        out = gitutil.run(["remote"], cwd=str(root))
    except Exception:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def rh_reviews_for_branch(root, source_branch):
    """Review payloads whose ``branch`` matches the MR source branch."""
    reviews_dir = Path(root) / ".radarhound" / "reviews"
    if not reviews_dir.is_dir():
        return []
    remotes = _remotes(root)
    matched = []
    for path in sorted(reviews_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        branch = payload.get("branch") or ""
        if _is_detached(branch, payload.get("head_sha")):
            continue
        if _branch_matches(branch, source_branch, remotes):
            matched.append(payload)
    return matched


def build_matcher_task(bot_findings, rh_findings):
    """Build the matcher task text (tools off, one call)."""
    lines = ["## Review bot findings", ""]
    for index, finding in enumerate(bot_findings):
        lines.append(json.dumps({
            "index": index,
            "sev": finding.get("severity"),
            "file": finding.get("file"),
            "line": finding.get("line"),
            "title": finding.get("title"),
        }))
    lines.append("")
    lines.append("## Radarhound findings")
    lines.append("")
    for index, finding in enumerate(rh_findings):
        lines.append(json.dumps({
            "index": index,
            "sev": finding.get("severity"),
            "file": finding.get("file"),
            "line": "%s-%s" % (
                finding.get("line_start"), finding.get("line_end")),
            "title": finding.get("title"),
            "body": finding.get("body"),
        }))
    lines.append("")
    lines.append(
        "For each review bot finding give the index of the Radarhound "
        "finding that reports the same defect, or null: one JSON line "
        '{"cr":i,"rh":j|null}.'
    )
    lines.append("")
    return "\n".join(lines)


def parse_matches(text, bot_count, rh_count):
    """Parse matcher output into ``{bot_index: rh_index | None}``."""
    mapping = {}
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("```"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict) or "cr" not in obj or "rh" not in obj:
            continue
        try:
            cr = int(obj["cr"])
        except (TypeError, ValueError, OverflowError):
            continue
        if cr < 0 or cr >= bot_count or cr in mapping:
            continue
        rh = obj["rh"]
        if rh is None:
            mapping[cr] = None
            continue
        try:
            rh_index = int(rh)
        except (TypeError, ValueError, OverflowError):
            continue
        if 0 <= rh_index < rh_count:
            mapping[cr] = rh_index
    return mapping


def _memory_base(root, memory_dir=None):
    """Return the memory directory for ``root`` (global ``--memory-dir``)."""
    if memory_dir is None:
        return Path(root) / ".radarhound" / "memory"
    candidate = Path(memory_dir)
    if candidate.is_absolute():
        return candidate
    return Path(root) / candidate


def learned_path(root, memory_dir=None):
    """Return the ``learned_mrs.json`` path for a repo ``root``."""
    return _memory_base(root, memory_dir) / "learned_mrs.json"


def load_learned(root, memory_dir=None):
    """Load ``learned_mrs.json`` (``{}`` when missing)."""
    path = learned_path(root, memory_dir)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_learned(root, learned, memory_dir=None):
    """Rewrite ``learned_mrs.json`` atomically."""
    path = learned_path(root, memory_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(learned, indent=2) + "\n", encoding="utf-8")
    fsutil.replace_retry(tmp, path)


@contextlib.contextmanager
def _stores_locked(root, memory_dir=None):
    """The memory and the findings stores locked, in the order of
    ``apply_verdict``, so that no verdict arrives between a check and the
    write that follows it (#456)."""
    from . import feedback as feedback_mod
    from . import findings as findings_mod

    store_path = Path(root) / ".radarhound" / "findings.jsonl"
    with feedback_mod.store_lock(root, memory_dir), \
            findings_mod.store_lock(store_path):
        yield


def _accept_finding(root, fp, memory_dir=None):
    """Mark finding ``fp`` accepted and credit its lessons, both or none.
    False when it got a verdict meanwhile, which stays.
    Raises ``KeyError`` when the store does not know it."""
    from . import feedback as feedback_mod
    from . import lessons as lessons_mod

    with _stores_locked(root, memory_dir):
        if _has_verdict(root, fp, memory_dir):
            return False
        lessons_mod.count_with(
            root, {(lesson_id, "accepted"): 1
                   for lesson_id in feedback_mod_load_lessons(root, fp)},
            lambda: feedback_mod.mark_finding(root, fp, "accepted"), memory_dir)
    return True


def _record_bot_paired(root, fp, key, memory_dir=None):
    """Append a ``bot_paired`` history event to finding ``fp`` (B3 stats)."""
    from . import findings as findings_mod
    from . import fsutil

    try:
        store_path = Path(root) / ".radarhound" / "findings.jsonl"
        with findings_mod.store_lock(store_path):
            store = findings_mod.load_store(store_path)
            record = store.get(fp)
            if record is None:
                return
            history = record.get("history")
            if not isinstance(history, list):
                history = []
                record["history"] = history
            history.append({"review": key, "event": "bot_paired"})
            findings_mod.save_store(store_path, store)
    except fsutil.LockTimeout:
        raise
    except Exception:
        pass


def _has_verdict(root, fp, memory_dir=None):
    """True when finding ``fp`` is accepted, fixed or declined already:
    its status in the store, or a feedback item of that kind that nothing
    superseded (#74, #403, #456)."""
    from . import feedback as feedback_mod
    from . import findings as findings_mod

    try:
        store = findings_mod.load_store(
            Path(root) / ".radarhound" / "findings.jsonl")
        if (store.get(fp) or {}).get("status") in (
                "accepted", "fixed", "declined"):
            return True
        return any(
            isinstance(item, dict) and item.get("fp") == fp
            and item.get("kind") in ("accepted", "declined")
            and not item.get("superseded")
            for item in feedback_mod.load_feedback(root, memory_dir))
    except Exception:
        return False


def _member_discussions(client, encoded, cfg, discussions):
    """(discussions without the notes of people outside the project,
    number of notes left out).

    Only a thread that can teach something is looked at: one with a
    finding's marker, or one that a review bot started. In those, a note
    stays only when a member of the project wrote it: a username alone is
    not proof, so a review bot has to be a member too. GitLab's own system
    notes stay: nobody else can write one.
    """
    bots = set(getattr(cfg, "review_bot_users", []) or [])

    def author(note):
        return note.get("author") or {}

    def foreign(note):
        return isinstance(note, dict) and not note.get("system")

    def teaches(notes):
        first = notes[0] if notes else None
        return (isinstance(first, dict)
                and author(first).get("username") in bots) or any(
            MARKER_RE.search(note.get("body") or "")
            for note in notes if isinstance(note, dict))

    picked = [
        isinstance(item, dict) and teaches(item.get("notes") or [])
        for item in discussions]
    ids = sorted({
        author(note).get("id")
        for item, use in zip(discussions, picked) if use
        for note in item.get("notes") or []
        if foreign(note) and isinstance(author(note).get("id"), int)})
    members = set()
    for start in range(0, len(ids), 100):
        query = "&".join(
            "user_ids%%5B%%5D=%d" % one for one in ids[start:start + 100])
        rows = _paged(client, "projects/%s/members/all?%s" % (encoded, query))
        if not isinstance(rows, list):
            raise GlabError("could not read the members of the project")
        members.update(
            row.get("id") for row in rows
            if isinstance(row, dict)
            and (row.get("access_level") or 0) >= MEMBER_LEVEL)
    kept, left_out = [], 0
    for item, use in zip(discussions, picked):
        if use:
            notes = [
                note for note in item.get("notes") or []
                if not foreign(note) or author(note).get("id") in members]
            left_out += len(item.get("notes") or []) - len(notes)
            item = dict(item, notes=notes)
        kept.append(item)
    return kept, left_out


def learn_from_gitlab(root, mr, cfg=None, client=None, memory_dir=None):
    """Learn from one GitLab MR; returns a summary dict.

    ``client`` is a ``GlabClient`` (tests inject a fake with canned
    JSON). Idempotent via ``memory/learned_mrs.json``.
    """
    from . import config as config_mod

    root = Path(root)
    if cfg is None:
        cfg = config_mod.load(root)
    project = _project_or_exit(cfg)
    try:
        mr_number = int(mr)
    except (TypeError, ValueError):
        print("radarhound: bad MR number: %r" % (mr,), file=sys.stderr)
        raise SystemExit(2)
    if client is None:
        client = GlabClient()
    encoded = encode_project(project)
    mr_data = client.api(
        "projects/%s/merge_requests/%d" % (encoded, mr_number))
    if not isinstance(mr_data, dict):
        mr_data = {}
    source_branch = mr_data.get("source_branch") or ""
    discussions = _paged(
        client,
        "projects/%s/merge_requests/%d/discussions" % (encoded, mr_number),
    )
    if not isinstance(discussions, list):
        discussions = []
    mr_diff_refs = mr_data.get("diff_refs") if isinstance(mr_data.get("diff_refs"), dict) else {}
    mr_head_sha = (
        mr_data.get("head_sha") or mr_data.get("sha") or mr_diff_refs.get("head_sha") or ""
    )
    if not isinstance(mr_head_sha, str):
        mr_head_sha = str(mr_head_sha)
    discussions, left_out = _member_discussions(
        client, encoded, cfg, discussions)
    if left_out:
        print("radarhound: %d comment%s left out: not by a member of %s "
              "(Reporter or higher)"
              % (left_out, "" if left_out == 1 else "s", project))
    return learn_from_threads(
        root, cfg, discussions, "!%d" % mr_number,
        "%s!%d" % (project, mr_number),
        rh_reviews_for_branch(root, source_branch) if source_branch else [],
        "branch %r" % source_branch, mr_head_sha, memory_dir)


def _says_fixed(text):
    """True when a reply says that the finding is fixed."""
    return bool(FIXED_RE.search(text)) and not NOT_FIXED_RE.search(text)


#: Seconds a learn run waits for another run of the same request, which
#: may be asking the matcher engine.
LEARN_WAIT_S = 900


def learn_from_threads(root, cfg, discussions, name, key, reviews, where,
                       head_sha="", memory_dir=None):
    """:func:`_learn_from_threads`, one run at a time for one request: two
    at once both took a note as new (#459)."""
    from . import feedback as feedback_mod
    from . import fsutil

    digest = hashlib.sha1(str(key).encode("utf-8")).hexdigest()[:12]
    path = feedback_mod.feedback_path(root, memory_dir).with_name(
        "learn-%s.lock" % digest)
    with fsutil.file_lock(path, LEARN_WAIT_S):
        return _learn_from_threads(
            root, cfg, discussions, name, key, reviews, where, head_sha,
            memory_dir)


def _learn_from_threads(root, cfg, discussions, name, key, reviews, where,
                        head_sha, memory_dir):
    """Learn from the review threads of one merge or pull request.

    ``discussions`` has the shape of GitLab's API; ``github.py`` builds it
    from its own comments. ``name`` is ``!12`` or ``#12``, ``key`` its entry
    in ``learned_mrs.json``, ``reviews`` the Radarhound reviews of it and
    ``where`` the words for the line that says there are none.
    """
    from . import feedback as feedback_mod
    from .github import COMMENT_MARKER, LATEST_MARKER

    root = Path(root)
    decline_re = decline_regex()
    repo_label = getattr(cfg, "repo_label", "app") or "app"
    learned = load_learned(root, memory_dir)
    seen = set(learned.get(key, []))
    unread = 0
    summary = {
        "mr": int(name[1:]), "miss": 0, "bot_accepted": 0, "bot_declined": 0,
        "accepted": 0, "declined": 0,
    }

    def learned_one(note_id):
        # Saved at once: should a later item fail, as on a held lock, the
        # next run does not record this one again. Read again under the
        # lock: a learn run of another merge request writes this file too.
        with feedback_mod.store_lock(root, memory_dir):
            known = load_learned(root, memory_dir)
            known[key] = sorted(set(known.get(key, [])) | {note_id}, key=str)
            save_learned(root, known, memory_dir)

    def imported(note_id, item):
        # One lock for the record and its mark (#459).
        with feedback_mod.store_lock(root, memory_dir):
            feedback_mod.record_imported(root, item, memory_dir=memory_dir)
            learned_one(note_id)

    bot_items = []
    for discussion in discussions:
        if not isinstance(discussion, dict):
            continue
        notes = discussion.get("notes") or []
        if not notes:
            continue
        first = notes[0]
        if not isinstance(first, dict):
            continue
        first_id = first.get("id")
        author = (first.get("author") or {}).get("username")
        users = getattr(cfg, "review_bot_users", []) or []
        body = first.get("body") or ""
        marker_index = None
        marker = None
        for pos, note in enumerate(notes):
            if not isinstance(note, dict):
                continue
            found = MARKER_RE.search(note.get("body") or "")
            if found is not None:
                marker_index = pos
                marker = found
                break
        if marker is not None:
            marker_note = notes[marker_index]
            if str(marker_note.get("body") or "").startswith(
                    (COMMENT_MARKER, LATEST_MARKER)):
                # The note of --post: a reply to it names no finding.
                continue
            fp = marker.group(1)
            marker_author = (
                (marker_note.get("author") or {}).get("username"))
            for note in notes[marker_index + 1:]:
                if not isinstance(note, dict):
                    continue
                note_id = note.get("id")
                if note_id in seen or note_id is None:
                    continue
                note_author = (note.get("author") or {}).get("username")
                if note_author == marker_author and not note.get("system"):
                    continue
                note_body = note.get("body") or ""
                if note.get("system") and not _is_changed_line_note(note):
                    continue
                if decline_re.search(note_body):
                    try:
                        _applied = feedback_mod.apply_verdict(
                            root, fp, "decline", note_body[:300],
                            "%s%s#n%s" % (repo_label, name, note_id),
                            memory_dir=memory_dir,
                        )
                    except KeyError:
                        continue
                    if not (_applied or {}).get("already"):
                        summary["declined"] += 1
                    learned_one(note_id)
                elif _says_fixed(note_body) or (
                        note.get("system")
                        and _is_changed_line_note(note)):
                    try:
                        with _stores_locked(root, memory_dir):
                            # #456: the host's own note is nobody's
                            # verdict, so it never replaces one.
                            if note.get("system") and _has_verdict(
                                    root, fp, memory_dir):
                                _applied = {"already": "verdict"}
                            else:
                                _applied = feedback_mod.apply_verdict(
                                    root, fp, "accept", note_body[:300],
                                    "%s%s#n%s" % (repo_label, name, note_id),
                                    memory_dir=memory_dir,
                                )
                    except KeyError:
                        continue
                    if not (_applied or {}).get("already"):
                        summary["accepted"] += 1
                    learned_one(note_id)
            continue
        if first.get("type") != "DiffNote" or author not in users:
            continue
        parsed = parse_bot_note(
            body, first.get("position") or {}, decline_re)
        if parsed is None:
            unread += 1
            continue
        parsed["note_id"] = first_id
        replies = discussion_replies(discussion, first_id)
        parsed["decline_note"] = _has_decline(replies, decline_re)
        parsed["replies"] = replies
        bot_items.append(parsed)

    material = [
        item for item in bot_items if item.get("severity") in SEVERITIES
    ]
    fresh = [
        item for item in material if item.get("note_id") not in seen
    ]
    rh_findings = []
    for payload in reviews:
        for finding in payload.get("findings") or []:
            if isinstance(finding, dict):
                rh_findings.append(finding)
    matcher_failed = 0
    matcher_error = ""
    mapping = {}
    if fresh and rh_findings:
        from . import canary as canary_mod
        from . import engines as engines_mod

        verify_name = (
            getattr(cfg, "verify_engine", "claude") or "claude")
        entries = canary_mod.read_canary(root)
        engine = engines_mod.get_engine(verify_name, cfg)
        canary_mod.require_engine(entries, verify_name, "matcher", False,
                                  cfg=cfg, engine=engine)
        task = build_matcher_task(fresh, rh_findings)
        workdir = tempfile.mkdtemp(prefix="rh-learn-")
        try:
            try:
                result = engine.run(
                    task, workdir, "none", None, None, MATCH_TASK_NAME)
            except Exception as exc:
                from .engines import EngineResult, raised_reason

                result = EngineResult(
                    text="", seconds=0.0, rc=1,
                    stderr_tail=str(exc)[-2000:])
                result.raised = raised_reason(exc)
            from . import calllog
            from .engines import failure_reason as _fr

            def _failure_reason(res):
                return getattr(res, "raised", None) or _fr(res)

            text = getattr(result, "text", "") or ""
            why = _failure_reason(result)
            if not why:
                mapping = parse_matches(text, len(fresh), len(rh_findings))
            calllog.record(
                root / ".radarhound" / "calls.jsonl",
                engine=getattr(engine, "name", "engine"),
                model=None,
                effort=None,
                tools="none",
                seconds=getattr(result, "seconds", 0.0),
                rc=getattr(result, "rc", 0),
                task_chars=len(task),
                answer_chars=len(text),
                review_id="learn",
                pass_name="match",
                usage=getattr(result, "usage", None),
                parsed=None if why else bool(mapping),
                error=why,
            )
            if len(mapping) < len(fresh):
                matcher_failed = 1
                matcher_error = (why or "no answer for %d of %d comments" % (
                    len(fresh) - len(mapping), len(fresh)))[:200]
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
    # Only a review that ran to its end can have missed something, and one
    # that was skipped looked at nothing.
    complete = any((payload.get("status") or "reviewed") == "reviewed"
                   for payload in reviews)
    if fresh and not complete:
        print(
            "radarhound: no %sRadarhound review for "
            "%s; review bot findings teach but are not misses"
            % ("complete " if reviews else "", where)
        )
    for index, item in enumerate(fresh):
        if rh_findings and index not in mapping:
            continue  # No answer: it stays unread, the next run asks again.
        source = "%s%s#n%s" % (repo_label, name, item.get("note_id"))
        paired = mapping.get(index)
        if paired is not None and 0 <= paired < len(rh_findings):
            rh = rh_findings[paired]
            fp = rh.get("fp")
            if item.get("decline_note") is not None:
                if fp:
                    try:
                        _applied = feedback_mod.apply_verdict(
                            root, fp, "decline",
                            (item["decline_note"].get("body") or "")[:300],
                            source,
                            memory_dir=memory_dir,
                        )
                    except KeyError:
                        pass
                    else:
                        if not (_applied or {}).get("already"):
                            summary["declined"] += 1
                        _record_bot_paired(root, fp, key, memory_dir)
            else:
                if fp and _has_verdict(root, fp, memory_dir):
                    # It has a verdict already (rh feedback, or an earlier
                    # pairing): its lessons were credited then (#74), and
                    # a bot's comment takes back no decline (#403).
                    _record_bot_paired(root, fp, key, memory_dir)
                elif fp:
                    try:
                        accepted = _accept_finding(root, fp, memory_dir)
                    except KeyError:
                        pass
                    else:
                        if accepted:
                            summary["accepted"] += 1
                        _record_bot_paired(root, fp, key, memory_dir)
            learned_one(item.get("note_id"))
            continue
        if item.get("decline_note") is not None:
            imported(item.get("note_id"), {
                "ts": _now(),
                "kind": "bot_declined",
                "fp": None,
                "file": item.get("file"),
                "title": item.get("title"),
                "body": item.get("body") or "",
                "severity": item.get("severity"),
                "reason": (item["decline_note"].get("body") or "")[:300],
                "source": source,
                "lessons": [],
                "distilled": False,
            })
            summary["bot_declined"] += 1
        else:
            from . import doctype as doctype_mod

            prose_reason = ""
            if head_sha and item.get("file"):
                try:
                    prose_info = doctype_mod.doc_prose_info(
                        root, head_sha, item.get("file"), cfg)
                except Exception:
                    prose_info = None
                if prose_info is not None and prose_info[0]:
                    prose_reason = "doc classified prose (score %d)" % (
                        prose_info[1],)
            if prose_reason:
                imported(item.get("note_id"), {
                    "ts": _now(),
                    "kind": "miss",
                    "fp": None,
                    "file": item.get("file"),
                    "title": item.get("title"),
                    "body": item.get("body") or "",
                    "severity": item.get("severity"),
                    "reason": prose_reason,
                    "source": source,
                    "lessons": [],
                    "distilled": False,
                })
                summary["miss"] += 1
                continue
            if not complete:
                imported(item.get("note_id"), {
                    "ts": _now(),
                    "kind": "bot_accepted",
                    "fp": None,
                    "file": item.get("file"),
                    "title": item.get("title"),
                    "body": item.get("body") or "",
                    "severity": item.get("severity"),
                    "reason": "",
                    "source": source,
                    "lessons": [],
                    "distilled": False,
                })
                summary["bot_accepted"] += 1
            else:
                imported(item.get("note_id"), {
                    "ts": _now(),
                    "kind": "miss",
                    "fp": None,
                    "file": item.get("file"),
                    "title": item.get("title"),
                    "body": item.get("body") or "",
                    "severity": item.get("severity"),
                    "reason": "",
                    "source": source,
                    "lessons": [],
                    "distilled": False,
                })
                summary["miss"] += 1
    distill_summary = feedback_mod.maybe_distill(root, cfg, memory_dir)
    distill_failed = 0
    if isinstance(distill_summary, dict):
        try:
            distill_failed = int(distill_summary.get("failed", 0))
        except (TypeError, ValueError):
            distill_failed = 0
    summary["matcher_failed"] = matcher_failed
    summary["matcher_error"] = matcher_error
    summary["distill_failed"] = distill_failed
    summary["distill"] = distill_summary
    if unread:
        print("radarhound: %d review bot comment%s left out: no severity "
              "(%s) and title in bold found in %s"
              % (unread, "" if unread == 1 else "s",
                 ", ".join(ALL_SEVERITIES), "it" if unread == 1 else "them"))
    if matcher_failed or distill_failed:
        print(
            "learned from %s: %d miss, %d bot_accepted, %d bot_declined, "
            "%d accepted, %d declined; matcher failed: %d; distill "
            "failed batches: %d"
            % (name, summary["miss"], summary["bot_accepted"],
               summary["bot_declined"], summary["accepted"],
               summary["declined"], matcher_failed, distill_failed)
        )
        if matcher_failed and matcher_error:
            print("radarhound: the matcher call failed (%s); the next `rh "
                  "learn` reads the comments without an answer again; run "
                  "`rh canary %s` to check its engine; the call is in "
                  ".radarhound/calls.jsonl"
                  % (matcher_error, getattr(engine, "name", "engine")))
    else:
        print(
            "learned from %s: %d miss, %d bot_accepted, %d bot_declined, "
            "%d accepted, %d declined"
            % (name, summary["miss"], summary["bot_accepted"],
               summary["bot_declined"], summary["accepted"],
               summary["declined"])
        )
    return summary


def feedback_mod_load_lessons(root, fp):
    """Lesson ids of finding ``fp`` (helper for agreement credit)."""
    from . import findings as findings_mod

    store = findings_mod.load_store(
        Path(root) / ".radarhound" / "findings.jsonl")
    record = store.get(fp) or {}
    return sorted(set(record.get("lessons") or []))


__all__ = [
    "GlabClient",
    "GlabError",
    "PostTarget",
    "build_matcher_task",
    "decline_regex",
    "discussion_replies",
    "encode_project",
    "fetch_mr",
    "learn_from_gitlab",
    "learned_path",
    "load_learned",
    "parse_bot_note",
    "parse_matches",
    "rh_reviews_for_branch",
    "save_learned",
]
