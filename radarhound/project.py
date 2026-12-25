"""Project layout: repo root discovery, ``.radarhound`` paths, ``rh init``."""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

from . import gitutil
from .config import DEFAULT_TOML, default_config, render_toml, toml_str


def find_root(cwd=None):
    """Return the enclosing git work-tree root for ``cwd`` (or the cwd)."""
    out = gitutil.run(
        ["rev-parse", "--show-toplevel"], cwd=str(cwd) if cwd is not None else None
    )
    return Path(out.strip())


def rh_dir(root):
    """Return the ``.radarhound`` directory path for a repo root."""
    return Path(root) / ".radarhound"


def _ensure(path, content, created, kept):
    if path.exists():
        kept.append(path)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    created.append(path)


def _has_control_char(text):
    try:
        for char in str(text):
            code = ord(char)
            if code < 0x20 or code == 0x7F:
                return True
    except Exception:
        return False
    return False


def _is_bad_item(text):
    if _has_control_char(text):
        return True
    try:
        str(text).encode("utf-8")
    except Exception:
        return True
    return False


def _toml_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return "%s" % value
    if isinstance(value, list):
        return "[" + ", ".join(toml_str(item) for item in value) + "]"
    return toml_str(value)


def _is_catchall_glob(item):
    try:
        text = str(item)
    except Exception:
        return True
    if text == "":
        return True
    try:
        segments = text.split("/")
    except Exception:
        return True
    for segment in segments:
        if segment == "":
            continue
        for char in segment:
            if char not in "*?.":
                return False
    return True


def _profile_domains(raw):
    """Split profile ``domains`` into (kept, skipped)."""
    if (not isinstance(raw, list)
            or not all(isinstance(item, str) for item in raw)):
        return ([], 0)
    from . import router as router_mod

    kept = []
    seen = set()
    skipped = 0
    for item in raw:
        if len(kept) >= 6:
            skipped += 1
            continue
        parsed = router_mod.parse_domain_item(item)
        if parsed is None:
            skipped += 1
            continue
        key, question = parsed
        if key in router_mod.CLASSIFIER_KEYS:
            skipped += 1
            continue
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        kept.append("%s: %s" % (key, question))
    return (kept, skipped)


def _discover_overrides(scan_result, suggestions, defaults):
    overrides = {}
    from_profile_keys: list = []
    try:
        scan = dict(scan_result or {})
    except Exception:
        scan = {}
    try:
        sugg = dict(suggestions or {})
    except Exception:
        sugg = {}
    try:
        rules = [str(item) for item in (scan.get("rules_sources") or [])]
    except Exception:
        rules = []
    rules = [item for item in rules
             if item not in (".review-rules.yaml", ".review-rules.yml")
             and not _is_bad_item(item)]
    if rules:
        overrides["rules_files"] = rules
    try:
        backlog = [str(item) for item in (scan.get("backlog_sources") or [])]
    except Exception:
        backlog = []
    backlog = [item for item in backlog
               if not _is_bad_item(item)]
    if backlog:
        overrides["backlog_files"] = backlog
    try:
        docs_dirs = [str(item) for item in (scan.get("docs_dirs") or [])]
    except Exception:
        docs_dirs = []
    docs_dirs = [item for item in docs_dirs
                 if not _is_bad_item(item)]
    if docs_dirs:
        try:
            base_docs = list(getattr(defaults, "docs_globs", []))
        except Exception:
            base_docs = []
        globs = list(base_docs)
        for item in docs_dirs:
            for ext in ("md", "rst", "adoc", "txt"):
                pat = "%s/**/*.%s" % (item, ext)
                if pat not in globs:
                    globs.append(pat)
        overrides["docs_globs"] = globs
    spec = None
    spec_from_sugg = False
    if isinstance(sugg, dict) and "spec_globs" in sugg:
        spec_from_sugg = True
        raw_spec = sugg.get("spec_globs")
        if isinstance(raw_spec, list) and all(
                isinstance(item, str) for item in raw_spec):
            spec = list(raw_spec)
        else:
            spec = None
    elif isinstance(scan, dict) and scan.get("spec_files"):
        try:
            spec = [str(item) for item in (scan.get("spec_files") or [])]
        except Exception:
            spec = None
    if spec:
        if spec_from_sugg:
            spec = [item for item in spec
                    if not _is_bad_item(item)
                    and not _is_catchall_glob(item)]
        else:
            spec = [item for item in spec if not _is_bad_item(item)]
    if spec:
        overrides["spec_globs"] = spec
        if spec_from_sugg:
            from_profile_keys.append("spec_globs")
    high_risk = sugg.get("high_risk") if isinstance(sugg, dict) else None
    if (isinstance(high_risk, list) and high_risk
            and all(isinstance(item, str) for item in high_risk)):
        high_risk = [item for item in high_risk
                     if not _is_bad_item(item)
                     and not _is_catchall_glob(item)]
    if (isinstance(high_risk, list) and high_risk
            and all(isinstance(item, str) for item in high_risk)):
        overrides["high_risk"] = list(high_risk)
        from_profile_keys.append("high_risk")
    kept_domains = _profile_domains(sugg.get("domains"))[0]
    if kept_domains:
        overrides["router_b_domains"] = kept_domains
        from_profile_keys.append("router_b_domains")
    host = scan.get("host") if isinstance(scan, dict) else None
    if (isinstance(host, dict) and host.get("kind") == "gitlab"
            and host.get("project")):
        try:
            _proj = str(host.get("project"))
        except Exception:
            _proj = ""
        if _proj and not _is_bad_item(_proj):
            overrides["gitlab_project"] = _proj
    return overrides, from_profile_keys


def exclude_file(root):
    """The ``info/exclude`` file of this clone; None when git fails."""
    try:
        git_dir = gitutil.run(["rev-parse", "--git-common-dir"],
                              cwd=root).strip()
    except gitutil.GitError:
        return None
    return Path(root) / git_dir / "info" / "exclude"


def _excluded_by_setup(root):
    """True when the exclude file has the line that ``rh setup`` writes."""
    path = exclude_file(root)
    try:
        lines = path.read_text(encoding="utf-8").splitlines() if path else []
    except (OSError, UnicodeError):
        return False
    return ".radarhound/" in lines


def init(cwd=None, no_engine=False, refresh=False):
    """Create ``.radarhound/`` in the enclosing git repo. Exit code 0.

    Existing files are never overwritten: re-running ``rh init`` keeps
    edited files intact and says so. Discovers the project (stack,
    rules, docs, specs, host) and asks one engine call for a profile.
    ``.gitignore`` stays as it is after ``rh setup``, which keeps the
    folder out of git in the exclude file of the clone.
    """
    import json as _json

    try:
        root = find_root(cwd)
    except gitutil.GitError as exc:
        print("radarhound: not a git repository: %s" % exc, file=sys.stderr)
        return 2
    base = rh_dir(root)
    reviews = base / "reviews"
    memory = base / "memory"
    reviews.mkdir(parents=True, exist_ok=True)
    memory.mkdir(parents=True, exist_ok=True)

    created = []
    kept = []
    _ensure(memory / "lessons.jsonl", "", created, kept)
    _ensure(memory / "feedback.jsonl", "", created, kept)
    _ensure(base / "findings.jsonl", "", created, kept)
    _ensure(base / "state.json", "{}\n", created, kept)

    from . import discover as _discover

    project_json = base / "project.json"
    project_md = base / "project.md"
    refreshed: list = []
    try:
        json_before = project_json.read_bytes() if project_json.exists() else None
    except Exception:
        json_before = None
        json_existed = project_json.exists()
    else:
        json_existed = json_before is not None
    scan_wrote_json = False
    if refresh or not json_existed:
        try:
            scan_result = _discover.scan(root)
            scan_wrote_json = True
        except Exception as exc:
            scan_result = {"errors": ["scan: failed (%s)" % exc]}
            scan_wrote_json = False
        if scan_wrote_json:
            try:
                json_after = (project_json.read_bytes()
                              if project_json.exists() else None)
            except Exception:
                json_after = None
            try:
                _errs = (scan_result.get("errors")
                         if isinstance(scan_result, dict) else None)
            except Exception:
                _errs = None
            _write_failed = any(
                isinstance(item, str)
                and item.startswith("scan: cannot write project.json")
                for item in (_errs or []))
            if _write_failed:
                pass
            elif json_before is None and json_after is not None:
                created.append(project_json)
            elif (json_before is not None and json_after is not None
                    and json_after != json_before):
                refreshed.append(project_json)
            elif json_before is not None and json_after is not None:
                kept.append(project_json)
    else:
        kept.append(project_json)
        try:
            scan_result = _json.loads(
                project_json.read_text(encoding="utf-8"))
        except Exception:
            scan_result = {}
            print("rh init: project.json unreadable; "
                  "run rh init --refresh")
        if not isinstance(scan_result, dict):
            scan_result = {}
    try:
        for _err in ((scan_result.get("errors") or [])
                     if isinstance(scan_result, dict) else []):
            print("rh init: %s" % _err)
    except Exception:
        pass

    from . import config as _config

    config_path = base / "config.toml"
    config_existed = config_path.exists()
    if config_existed:
        try:
            cfg = _config.load(root)
        except SystemExit:
            print("rh init: config.toml invalid (see above); "
                  "using defaults for discovery")
            cfg = default_config()
    else:
        cfg = default_config()

    suggestions: dict = {}
    try:
        md_before = project_md.read_bytes() if project_md.exists() else None
    except Exception:
        md_before = None
    if no_engine:
        profile_status = "profile: skipped (--no-engine)"
        if md_before is not None:
            kept.append(project_md)
    elif not refresh and project_md.exists():
        kept.append(project_md)
        profile_status = "profile: kept %s" % str(
            project_md.relative_to(root))
    else:
        from . import canary as _canary

        try:
            engine_name = getattr(cfg, "verify_engine", "claude") or "claude"
        except Exception:
            engine_name = "claude"
        try:
            entries = _canary.read_canary(root)
        except Exception:
            entries = {}
        try:
            ok, message = _canary.engine_ok(
                entries, engine_name, "profile", True, cfg=cfg)
        except Exception as exc:
            ok, message = False, str(exc)
        if not ok:
            profile_status = (
                "profile: skipped (run rh canary %s, then rh init --refresh)"
                % engine_name)
            if md_before is not None:
                try:
                    md_after = (project_md.read_bytes()
                                if project_md.exists() else None)
                except Exception:
                    md_after = None
                if md_after == md_before and project_md not in kept:
                    kept.append(project_md)
        else:
            from . import engines as _engines

            try:
                engine = _engines.get_engine(engine_name, cfg)
            except Exception as exc:
                engine = None
                profile_status = (
                    "profile: skipped (run rh canary %s, then "
                    "rh init --refresh)" % engine_name)
            if engine is not None:
                _tmp_path = base / "project.md.bak.tmp"
                _bak_path = base / "project.md.bak"
                _sha_path = base / "project.md.sha256"
                _have_tmp = False
                _backup_failed = False
                if md_before:
                    try:
                        _tmp_path.write_bytes(md_before)
                    except Exception as _bak_exc:
                        _backup_failed = True
                        try:
                            _tmp_path.unlink()
                        except Exception:
                            pass
                        profile_status = (
                            "profile: not refreshed (backup failed)")
                        print("rh init: cannot back up project.md (%s); "
                              "profile not refreshed" % _bak_exc)
                        try:
                            _md_kept = (project_md.read_bytes()
                                        if project_md.exists() else None)
                        except Exception:
                            _md_kept = None
                        if (_md_kept is not None
                                and _md_kept == md_before
                                and project_md not in kept):
                            kept.append(project_md)
                    else:
                        _have_tmp = True
                if not _backup_failed:
                    text, suggestions, error = _discover.profile(
                        root, scan_result, cfg, engine)
                    try:
                        if md_before:
                            try:
                                _stored_digest = _sha_path.read_text(
                                    encoding="utf-8").strip()
                            except Exception:
                                _md_before_hand_edited = True
                            else:
                                try:
                                    _cur_digest = hashlib.sha256(
                                        md_before).hexdigest().strip()
                                except Exception:
                                    _md_before_hand_edited = True
                                else:
                                    _md_before_hand_edited = (
                                        _stored_digest != _cur_digest)
                        else:
                            _md_before_hand_edited = False
                    except Exception:
                        _md_before_hand_edited = True
                    if text and project_md.exists():
                        try:
                            _new_bytes = project_md.read_bytes()
                            _sha_path.write_text(
                                hashlib.sha256(
                                    _new_bytes).hexdigest() + "\n",
                                encoding="utf-8")
                        except Exception:
                            pass
                    if error:
                        print("radarhound: %s" % error, file=sys.stderr)
                    try:
                        md_after = (project_md.read_bytes()
                                    if project_md.exists() else None)
                    except Exception:
                        md_after = None
                    if md_before is not None and md_after is not None:
                        if md_after != md_before:
                            refreshed.append(project_md)
                        elif project_md not in kept:
                            kept.append(project_md)
                    elif md_before is None and md_after is not None:
                        created.append(project_md)
                    if text and project_md.exists():
                        profile_status = "profile: wrote %s" % str(
                            project_md.relative_to(root))
                    elif error:
                        profile_status = error
                    else:
                        profile_status = (
                            "profile: skipped (run rh canary %s, then "
                            "rh init --refresh)" % engine_name)
                    if _have_tmp:
                        if not _md_before_hand_edited:
                            try:
                                _tmp_path.unlink()
                            except Exception:
                                pass
                        else:
                            try:
                                md_now = (project_md.read_bytes()
                                          if project_md.exists() else None)
                            except Exception:
                                md_now = None
                            if md_now is not None and md_now != md_before:
                                try:
                                    os.replace(_tmp_path, _bak_path)
                                except Exception as _rep_exc:
                                    print("rh init: previous profile kept in "
                                          ".radarhound/project.md.bak.tmp (%s)"
                                          % _rep_exc)
                                else:
                                    print("rh init: previous profile saved to "
                                          ".radarhound/project.md.bak")
                            else:
                                try:
                                    _tmp_path.unlink()
                                except Exception:
                                    pass
                    if refresh and suggestions:
                        print("rh init: suggestions %s" % _json.dumps(
                            suggestions, sort_keys=True))

    defaults = default_config()
    overrides, from_profile_keys = _discover_overrides(
        scan_result, suggestions, defaults)
    if not config_existed:
        try:
            rendered = render_toml(overrides)
        except Exception as exc:
            rendered = None
            _render_error = exc
        else:
            _render_error = None
        if rendered is not None:
            try:
                import tomllib as _tomllib

                _tomllib.loads(rendered)
            except Exception as exc:
                _render_error = exc
                rendered = None
        if rendered is None:
            print("rh init: discovered config not written (%s); "
                  "defaults written" % _render_error)
            rendered = DEFAULT_TOML
        try:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_text(rendered, encoding="utf-8")
        except (OSError, UnicodeError) as _write_exc:
            try:
                config_path.write_text(DEFAULT_TOML, encoding="utf-8")
            except (OSError, UnicodeError) as _fallback_exc:
                print("rh init: cannot write config.toml (%s)"
                      % _fallback_exc)
                return 1
        created.append(config_path)
        if _render_error is None:
            try:
                for _key in from_profile_keys:
                    if _key in overrides:
                        print("rh init: %s (from profile) = %s"
                              % (_key, _toml_value(overrides[_key])))
            except Exception:
                pass
    elif overrides:
        try:
            import tomllib as _tomllib

            try:
                with open(config_path, "rb") as handle:
                    file_data = _tomllib.load(handle)
            except Exception:
                file_data = {}
            if not isinstance(file_data, dict):
                file_data = {}
            for key, value in overrides.items():
                try:
                    current = file_data.get(
                        key, getattr(cfg, key, getattr(defaults, key, None)))
                except Exception:
                    current = getattr(defaults, key, None)
                if current != value:
                    print("rh init: suggest %s = %s"
                          % (key, _toml_value(value)))
        except Exception:
            pass

    try:
        if isinstance(suggestions, dict) and "domains" in suggestions:
            _skipped = _profile_domains(suggestions.get("domains"))[1]
        else:
            _skipped = 0
    except Exception:
        _skipped = 0
    if _skipped > 0:
        print("rh init: %d suggested domain(s) skipped "
              "(bad format, a default key, a repeat, or over 6)"
              % _skipped)

    gitignore = root / ".gitignore"
    needed = [".radarhound/reviews/", ".radarhound/calls.jsonl"]
    # Only compared, never written back: a name in another encoding is fine.
    held = (gitignore.read_text(encoding="utf-8", errors="replace")
            if gitignore.exists() else "")
    have = set(line.strip() for line in held.splitlines())
    missing = [line for line in needed if line not in have]
    if missing and _excluded_by_setup(root):
        missing = []
    if missing:
        with open(gitignore, "a", encoding="utf-8") as handle:
            if held and not held.endswith("\n"):
                handle.write("\n")
            for line in missing:
                handle.write(line + "\n")

    if created or missing:
        bits = []
        if created:
            bits.append(
                "created %d file(s): %s"
                % (
                    len(created),
                    ", ".join(str(p.relative_to(root)) for p in created),
                )
            )
        if missing:
            bits.append("added to .gitignore: %s" % ", ".join(missing))
        print("radarhound: initialized %s (%s)" % (base, "; ".join(bits)))
    if refreshed:
        print("radarhound: refreshed %s" % (
            ", ".join(str(p.relative_to(root)) for p in refreshed)))
    if not created and not missing and not refreshed:
        print(
            "radarhound: already initialized; existing files left untouched "
            "(%d file(s) kept)" % len(kept)
        )
    try:
        _scan = scan_result if isinstance(scan_result, dict) else {}
        _kinds = sorted({
            str(item.get("kind")) for item in (_scan.get("stack") or [])
            if isinstance(item, dict) and item.get("kind")})
    except Exception:
        _kinds = []
    try:
        _rules = list((_scan.get("rules_sources") or []))
    except Exception:
        _rules = []
    try:
        _backlog = list((_scan.get("backlog_sources") or []))
    except Exception:
        _backlog = []
    try:
        _docs = list((_scan.get("docs_dirs") or []))
    except Exception:
        _docs = []
    try:
        _spec_count = len(_scan.get("spec_files") or [])
    except Exception:
        _spec_count = 0
    try:
        _host = _scan.get("host") or {}
        _host_kind = str(_host.get("kind") or "")
        _host_project = str(_host.get("project") or "")
    except Exception:
        _host_kind = ""
        _host_project = ""
    print("rh init: stack: %s" % (", ".join(_kinds) if _kinds else "none"))
    print("rh init: rules sources: %s" % (
        ", ".join(str(item) for item in _rules) if _rules else "none"))
    print("rh init: backlog files: %s" % (
        ", ".join(str(item) for item in _backlog) if _backlog else "none"))
    print("rh init: docs dirs: %s" % (
        ", ".join(str(item) for item in _docs) if _docs else "none"))
    print("rh init: spec files: %d" % _spec_count)
    try:
        _truncated = _scan.get("truncated")
    except Exception:
        _truncated = None
    if isinstance(_truncated, dict) and _truncated:
        print("rh init: scan lists capped at 200: %s; "
              "config lists hold the first 200 only" % (
            ", ".join("%s (%s)" % (name, _truncated[name])
                      for name in sorted(_truncated))))
    if _host_project:
        print("rh init: host: %s %s" % (_host_kind or "other", _host_project))
    elif _host_kind:
        print("rh init: host: %s" % _host_kind)
    else:
        print("rh init: host: none")
    print("rh init: %s" % profile_status)
    return 0
