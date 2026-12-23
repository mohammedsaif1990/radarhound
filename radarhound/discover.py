"""Project discovery for ``rh init`` (B9a).

``scan`` lists stack markers, test commands, rule sources, doc dirs,
spec files, CI configs, host and skipped dirs from ``git ls-files``
(never raises; read problems become ``errors`` entries). ``profile``
asks one engine call to describe the project and records suggestions.
"""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path

SCAN_LIST_CAP = 200

SKIP_NAMES = (
    "node_modules",
    "build",
    "dist",
    "out",
    "target",
    "vendor",
    ".gradle",
    ".venv",
    "venv",
    "__pycache__",
    "Pods",
    ".next",
)

DOC_DIR_NAMES = frozenset({
    "docs",
    "doc",
    "documentation",
    "specs",
    "spec",
    "adr",
    "adrs",
    "rfcs",
    "rfc",
    "design",
    "requirements",
})

SPEC_TOKENS = frozenset({
    "spec",
    "specs",
    "requirement",
    "requirements",
    "adr",
    "adrs",
    "rfc",
    "rfcs",
    "design",
})

_RULES_FIXED = (
    ".review-rules.yaml",
    ".review-rules.yml",
    "CLAUDE.md",
    "AGENTS.md",
    "GEMINI.md",
    ".cursorrules",
    ".windsurfrules",
    ".github/copilot-instructions.md",
    "CONTRIBUTING.md",
)

_CI_FIXED = (
    ".gitlab-ci.yml",
    "Jenkinsfile",
    "azure-pipelines.yml",
    ".circleci/config.yml",
    "bitbucket-pipelines.yml",
)

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def _kind_for(basename):
    low = str(basename)
    if low == "package.json":
        return "node"
    if low in ("build.gradle", "build.gradle.kts", "settings.gradle",
               "settings.gradle.kts"):
        return "gradle"
    if low == "pom.xml":
        return "maven"
    if low in ("pyproject.toml", "setup.py", "requirements.txt"):
        return "python"
    if low == "go.mod":
        return "go"
    if low == "Cargo.toml":
        return "rust"
    if low == "composer.json":
        return "php"
    if low == "Gemfile":
        return "ruby"
    lowered = low.lower()
    if lowered.endswith(".csproj") or lowered.endswith(".sln"):
        return "dotnet"
    if low == "Package.swift":
        return "swift"
    if low == "pubspec.yaml":
        return "dart"
    if low == "Makefile":
        return "make"
    return None


def _list_candidates(root, errors):
    from . import gitutil

    try:
        out = gitutil.run(
            ["-c", "core.quotepath=off", "ls-files", "-z",
             "--cached", "--others", "--exclude-standard"],
            cwd=str(root),
        )
    except Exception as exc:
        errors.append("scan: git ls-files failed (%s)" % exc)
        return []
    paths = []
    for chunk in str(out or "").split("\0"):
        if not chunk:
            continue
        text = chunk.replace("\\", "/")
        if text == ".radarhound" or text.startswith(".radarhound/"):
            continue
        paths.append(text)
    return paths


def _compute_skip_dirs(root, candidates):
    found = set()
    for path in candidates:
        for segment in str(path).split("/"):
            if segment in SKIP_NAMES:
                found.add(segment)
    for name in SKIP_NAMES:
        if name in found:
            continue
        try:
            if (Path(root) / name).is_dir():
                found.add(name)
        except Exception:
            continue
    return sorted(found)


def _filter_skipped(candidates, skip_dirs):
    skip = set(skip_dirs or [])
    if not skip:
        return list(candidates)
    kept = []
    for path in candidates:
        segments = str(path).split("/")
        if any(segment in skip for segment in segments):
            continue
        kept.append(path)
    return kept


def _scan_stack(candidates):
    items = []
    for path in candidates:
        basename = str(path).split("/")[-1]
        kind = _kind_for(basename)
        if kind is not None:
            items.append({"marker": str(path), "kind": kind})
    items.sort(key=lambda item: item["marker"])
    return items


def _read_text(root, relpath, errors):
    try:
        return (Path(root) / relpath).read_text(
            encoding="utf-8", errors="replace")
    except Exception as exc:
        errors.append("scan: cannot read %s (%s)" % (relpath, exc))
        return None


def _scan_test_commands(root, candidates, errors):
    roots = {str(path) for path in candidates if "/" not in str(path)}
    commands = []
    if "package.json" in roots:
        text = _read_text(root, "package.json", errors)
        if text is not None:
            try:
                data = json.loads(text)
            except ValueError as exc:
                errors.append("scan: package.json unparseable (%s)" % exc)
                data = None
            if isinstance(data, dict):
                try:
                    scripts = data.get("scripts") or {}
                except Exception:
                    scripts = {}
                if isinstance(scripts, dict) and scripts.get("test"):
                    commands.append("npm test")
    if "gradlew" in roots:
        commands.append("./gradlew test")
    if "pyproject.toml" in roots:
        text = _read_text(root, "pyproject.toml", errors)
        if text is not None and ("[tool.pytest" in text or "pytest" in text):
            commands.append("pytest")
    if "go.mod" in roots:
        commands.append("go test ./...")
    if "Cargo.toml" in roots:
        commands.append("cargo test")
    if "Makefile" in roots:
        text = _read_text(root, "Makefile", errors)
        if text is not None and re.search(r"(?m)^\s*test\s*:", text):
            commands.append("make test")
    return sorted(commands)


def _scan_rules_sources(candidates):
    have = set(str(path) for path in candidates)
    found = set()
    for fixed in _RULES_FIXED:
        if fixed in have:
            found.add(fixed)
    for path in candidates:
        text = str(path)
        if text.startswith(".cursor/rules/") and len(text) > len(".cursor/rules/"):
            found.add(text)
            continue
        parts = text.split("/")
        if parts[-1] in ("CLAUDE.md", "AGENTS.md") and (len(parts) - 1) <= 3:
            found.add(text)
    return sorted(found)


def _scan_docs_dirs(candidates):
    matched = set()
    for path in candidates:
        text = str(path)
        lowered = text.lower()
        if not lowered.endswith((".md", ".rst", ".adoc")):
            continue
        parts = text.split("/")[:-1]
        for depth in range(1, len(parts) + 1):
            if depth > 3:
                break
            directory = "/".join(parts[:depth])
            if parts[depth - 1] in DOC_DIR_NAMES:
                matched.add(directory)
    ordered = sorted(matched)
    kept = []
    for directory in ordered:
        inside = False
        for other in kept:
            if directory != other and directory.startswith(other + "/"):
                inside = True
                break
        if not inside:
            kept.append(directory)
    return kept


def _scan_backlog_files(candidates):
    found = []
    for path in candidates:
        basename = str(path).split("/")[-1]
        low = basename.lower()
        if low.startswith("backlog") and low.endswith(".md"):
            found.append(str(path))
    found.sort()
    return found


def _spec_openapi_match(path):
    text = str(path)
    basename = text.split("/")[-1]
    lowered = basename.lower()
    if lowered.startswith("openapi") or lowered.startswith("swagger"):
        ext = lowered.rsplit(".", 1)[-1] if "." in lowered else ""
        if ext in ("yaml", "yml", "json"):
            return True
    if lowered.endswith(".feature"):
        return True
    return False


def _scan_spec_files(candidates, docs_dirs):
    docs = list(docs_dirs or [])
    found = set()

    def _under_docs(text):
        for directory in docs:
            if text == directory or text.startswith(directory + "/"):
                return True
        return False

    for path in candidates:
        text = str(path)
        if _spec_openapi_match(text):
            found.add(text)
            continue
        if not text.lower().endswith(".md"):
            continue
        if not _under_docs(text):
            continue
        tokens = re.split(r"[/\-_.]", text.lower())
        if any(token in SPEC_TOKENS for token in tokens):
            found.add(text)
    return sorted(found)


def _scan_ci(candidates):
    have = set(str(path) for path in candidates)
    found = set()
    for fixed in _CI_FIXED:
        if fixed in have:
            found.add(fixed)
    for path in candidates:
        text = str(path)
        if text.startswith(".github/workflows/") and len(text) > len(".github/workflows/"):
            found.add(text)
    return sorted(found)


def _scan_host(root, errors):
    from . import gitutil

    try:
        url = gitutil.run(["remote", "get-url", "origin"], cwd=str(root))
    except Exception:
        return {"kind": "", "project": ""}
    url = str(url or "").strip()
    if not url:
        return {"kind": "", "project": ""}
    if url.lower().startswith("file://"):
        return {"kind": "", "project": ""}
    if "://" not in url and ":" not in url:
        return {"kind": "", "project": ""}
    if "://" not in url and "@" not in url and ":" in url:
        if len(url.split(":", 1)[0]) == 1:
            return {"kind": "", "project": ""}
    host = ""
    path = ""
    try:
        if "://" in url:
            after = url.split("://", 1)[1]
            if "/" in after:
                hostport, path = after.split("/", 1)
            else:
                hostport, path = after, ""
            if "@" in hostport:
                hostport = hostport.rsplit("@", 1)[-1]
            if ":" in hostport:
                host = hostport.split(":", 1)[0]
            else:
                host = hostport
        elif "@" in url and ":" in url.rsplit("@", 1)[-1]:
            after_at = url.rsplit("@", 1)[-1]
            host, path = after_at.split(":", 1)
        elif ":" in url:
            head, tail = url.split(":", 1)
            if "/" in head:
                host = ""
                path = url
            else:
                host, path = head, tail
        else:
            host = ""
            path = url
        if "@" in host:
            host = host.rsplit("@", 1)[-1]
        host = str(host or "").strip().strip("/")
        path = str(path or "").strip().strip("/")
        if path.lower().endswith(".git"):
            path = path[:-4]
        project = path.strip().strip("/")
    except Exception as exc:
        errors.append("scan: cannot parse remote url (%s)" % exc)
        project = ""
        host = ""
    if not host:
        return {"kind": "", "project": ""}
    lowered_host = str(host or "").lower()
    if "github" in lowered_host:
        kind = "github"
    elif "gitlab" in lowered_host:
        kind = "gitlab"
    else:
        kind = "other"
    if not project:
        return {"kind": "", "project": ""}
    return {"kind": kind, "project": project}


def scan(root):
    """Scan ``root`` for project markers; write ``project.json``."""
    root = Path(root)
    errors: list = []
    try:
        raw = _list_candidates(root, errors)
    except Exception as exc:
        errors.append("scan: failed (%s)" % exc)
        raw = []
    skip_dirs = _compute_skip_dirs(root, raw)
    candidates = _filter_skipped(raw, skip_dirs)
    stack = _scan_stack(candidates)
    test_commands = _scan_test_commands(root, candidates, errors)
    rules_sources = _scan_rules_sources(candidates)
    backlog_sources = _scan_backlog_files(candidates)
    docs_dirs = _scan_docs_dirs(candidates)
    spec_files = _scan_spec_files(candidates, docs_dirs)
    ci = _scan_ci(candidates)
    host = _scan_host(root, errors)
    truncated = {}
    if len(stack) > SCAN_LIST_CAP:
        truncated["stack"] = len(stack)
        stack = stack[:SCAN_LIST_CAP]
    if len(rules_sources) > SCAN_LIST_CAP:
        truncated["rules_sources"] = len(rules_sources)
        rules_sources = rules_sources[:SCAN_LIST_CAP]
    if len(backlog_sources) > 5:
        truncated["backlog_sources"] = len(backlog_sources)
        backlog_sources = backlog_sources[:5]
    if len(docs_dirs) > SCAN_LIST_CAP:
        truncated["docs_dirs"] = len(docs_dirs)
        docs_dirs = docs_dirs[:SCAN_LIST_CAP]
    if len(spec_files) > SCAN_LIST_CAP:
        truncated["spec_files"] = len(spec_files)
        spec_files = spec_files[:SCAN_LIST_CAP]
    if len(ci) > SCAN_LIST_CAP:
        truncated["ci"] = len(ci)
        ci = ci[:SCAN_LIST_CAP]
    if len(skip_dirs) > SCAN_LIST_CAP:
        truncated["skip_dirs"] = len(skip_dirs)
        skip_dirs = skip_dirs[:SCAN_LIST_CAP]
    result = {
        "stack": stack,
        "test_commands": test_commands,
        "rules_sources": rules_sources,
        "backlog_sources": backlog_sources,
        "docs_dirs": docs_dirs,
        "spec_files": spec_files,
        "ci": ci,
        "host": host,
        "skip_dirs": skip_dirs,
        "errors": errors,
        "truncated": truncated,
    }
    try:
        rh_dir = root / ".radarhound"
        rh_dir.mkdir(parents=True, exist_ok=True)
        (rh_dir / "project.json").write_text(
            json.dumps(result, indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    except Exception as exc:
        errors.append("scan: cannot write project.json (%s)" % exc)
    return result


def _split_answer(answer):
    text_full = str(answer or "")
    matches = list(_FENCE_RE.finditer(text_full))
    if not matches:
        return text_full.strip(), None, False
    for match in reversed(matches):
        raw = match.group(1).strip()
        try:
            parsed = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(parsed, dict):
            continue
        text = (text_full[:match.start()] + text_full[match.end():]).strip()
        return text, parsed, True
    return text_full.strip(), None, False


def _mask_home(text):
    """The user's home folder as ``~`` (#146); see engines.mask_home."""
    from .engines import mask_home

    return mask_home(text)


def _mask_profile_tail_line(line):
    try:
        text = _mask_home(str(line or ""))
    except Exception:
        return ""
    text = re.sub(r"(?i)(token|key|secret|password)=([^\s]*)",
                  r"\1=***", text)
    text = re.sub(r"[A-Za-z0-9_\-]{20,}", "***", text)
    return text


def profile(root, scan_result, cfg, engine):
    """Ask ``engine`` to describe the project; write ``project.md``."""
    from . import calllog

    root = Path(root)
    try:
        from . import bundled
        prefix = bundled.text("profile_prefix.md")
    except Exception:
        prefix = ("Describe this project: what it does, its main parts, "
                  "its high-risk domains, invariants with files, specs. "
                  'End with {"high_risk": [], "spec_globs": []}.')
    try:
        scan_json = json.dumps(scan_result or {}, indent=1, sort_keys=True)
    except Exception:
        scan_json = "{}"
    task = prefix.rstrip() + "\n\n## Scan JSON\n\n" + scan_json + "\n"

    def _engine_meta():
        try:
            spec = getattr(engine, "spec", None)
            if isinstance(spec, dict):
                return spec.get("model"), spec.get("effort")
        except Exception:
            pass
        return None, None

    def _record_profile_call(rc, seconds, answer_chars, usage=None,
                             error=None):
        try:
            model, effort = _engine_meta()
            calllog.record(
                root / ".radarhound" / "calls.jsonl",
                engine=getattr(engine, "name", "engine"),
                model=model,
                effort=effort,
                tools="readonly",
                seconds=seconds,
                rc=rc,
                task_chars=len(task),
                answer_chars=answer_chars,
                review_id="init",
                pass_name="profile",
                usage=usage,
                error=error,
            )
        except Exception:
            pass

    from . import engines as engines_mod

    def _failed(reason):
        # #138: the same words as the review and learning calls ("timed
        # out", "exit N: <line>", "could not run: ..."), masked, and the
        # command that checks the engine.
        return ("profile: engine failed (%s); run rh canary %s, then "
                "rh init --refresh" % (_mask_profile_tail_line(reason)[:240],
                                       getattr(engine, "name", "engine")))

    from .snapshot import Snapshot as _ProfileSnapshot, strip_agent_files
    from . import gitutil as _profile_gitutil

    _snap_obj = _ProfileSnapshot(root, head="HEAD")
    try:
        snap = _snap_obj.__enter__()
    except Exception as _snap_exc:
        try:
            _profile_gitutil.run(["rev-parse", "--verify", "HEAD"],
                                 cwd=str(root))
            _verify_ok = True
        except Exception:
            _verify_ok = False
        if not _verify_ok:
            try:
                _profile_gitutil.run(["rev-parse", "--is-inside-work-tree"],
                                     cwd=str(root))
                _inside = True
            except Exception:
                _inside = False
            if not _inside:
                try:
                    _first = str(_snap_exc).splitlines()[0]
                except Exception:
                    _first = str(_snap_exc)
                return "", {}, "profile: skipped (cannot snapshot: %s)" % (
                    _mask_home(_first)[:200],)
            return "", {}, ("profile: skipped (no commit yet; commit once, "
                            "then rh init --refresh)")
        try:
            _first = str(_snap_exc).splitlines()[0]
        except Exception:
            _first = str(_snap_exc)
        return "", {}, "profile: skipped (cannot snapshot: %s)" % (
            _mask_home(_first)[:200],)
    try:
        try:
            strip_agent_files(snap, cfg)
        except (OSError, ValueError) as exc:
            return "", {}, "profile: skipped (agent files: %s)" % (
                _mask_home(str(exc))[:200],)
        try:
            result = engine.run(task, str(snap), "readonly", None, None,
                                "profile.md")
        except Exception as exc:
            reason = engines_mod.raised_reason(exc)
            _record_profile_call(-1, 0.0, 0,
                                 error=_mask_profile_tail_line(reason))
            return "", {}, _failed(reason)
        text_raw = getattr(result, "text", "") or ""
        rc = int(getattr(result, "rc", 0) or 0)
        if rc != 0 or not str(text_raw).strip():
            try:
                seconds = float(getattr(result, "seconds", 0.0) or 0.0)
            except (TypeError, ValueError):
                seconds = 0.0
            reason = (engines_mod.failure_reason(result, rc=rc)
                      or "empty answer")
            _record_profile_call(rc, seconds, len(str(text_raw)),
                                 getattr(result, "usage", None),
                                 error=_mask_profile_tail_line(reason))
            return "", {}, _failed(reason)
        text, parsed, ok = _split_answer(text_raw)
        suggestions: dict = {}
        error = ""
        if not ok or not isinstance(parsed, dict):
            error = "profile: no suggestions in answer"
        else:
            for key in ("high_risk", "spec_globs", "domains"):
                value = parsed.get(key)
                if isinstance(value, list) and all(isinstance(item, str) for item in value):
                    suggestions[key] = list(value)
            if not suggestions:
                error = "profile: no suggestions in answer"
        if not text:
            try:
                seconds = float(getattr(result, "seconds", 0.0) or 0.0)
            except (TypeError, ValueError):
                seconds = 0.0
            _record_profile_call(rc, seconds, len(str(text_raw)),
                                 getattr(result, "usage", None))
            return "", suggestions, "profile: engine answer had no profile text"
        if text:
            try:
                rh_dir = root / ".radarhound"
                rh_dir.mkdir(parents=True, exist_ok=True)
                (rh_dir / "project.md").write_text(
                    "<!-- generated by rh init; edit freely -->\n" + text.rstrip() + "\n",
                    encoding="utf-8",
                )
            except Exception as exc:
                try:
                    seconds = float(getattr(result, "seconds", 0.0) or 0.0)
                except (TypeError, ValueError):
                    seconds = 0.0
                _record_profile_call(rc, seconds, len(str(text_raw)),
                                     getattr(result, "usage", None))
                return "", suggestions, "profile: cannot write project.md (%s)" % (
                    _mask_home(str(exc)),)
        try:
            seconds = float(getattr(result, "seconds", 0.0) or 0.0)
        except (TypeError, ValueError):
            seconds = 0.0
        _record_profile_call(rc, seconds, len(str(text_raw)),
                             getattr(result, "usage", None))
        return text, suggestions, error
    finally:
        try:
            _snap_obj.__exit__(None, None, None)
        except Exception:
            pass
