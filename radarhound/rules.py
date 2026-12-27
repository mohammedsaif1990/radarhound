"""Project review rules: a rules YAML and guideline files (B8).

``load_rules`` reads the rules YAML's path instructions and guideline
files from a review snapshot; ``rules_for_chunk`` renders the subset that
applies to one chunk. Never raises for I/O or parse problems: each is one
entry in ``Rules.errors`` and that source is skipped.
"""

from __future__ import annotations

import posixpath
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .snapshot import is_network_path


@dataclass
class Rules:
    """Loaded project rules."""

    path_instructions: list = field(default_factory=list)
    guidelines: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    profile: str = ""
    # Rules files that the reviewed change edits.
    edited: list = field(default_factory=list)


class _Parsed(dict):
    """A dict carrying YAML-subset parse errors."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.errors: list = []


def _indent_of(line):
    stripped = line.lstrip(" \t")
    return len(line) - len(stripped)


def _process_scalar(raw):
    s = str(raw).strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"')
                        or (s[0] == "'" and s[-1] == "'")):
        return s[1:-1]
    if s.startswith("#"):
        return ""
    hash_idx = s.find(" #")
    if hash_idx != -1:
        s = s[:hash_idx].rstrip()
    # tab before hash also starts a comment
    tab_idx = s.find("\t#")
    if tab_idx != -1:
        s = s[:tab_idx].rstrip()
    return s


def _is_unsupported_scalar(stripped):
    return bool(stripped) and stripped[0] in "&*!{["


def _parse_rules_yaml(text, errors=None):
    """Parse the small YAML subset used by B8. Returns a dict.

    ``errors`` optionally receives one entry per skipped line (naming the
    1-based line number). The returned dict is a plain ``dict`` subclass
    whose ``.errors`` attribute holds the same entries.
    """
    if errors is None:
        ext_errors: list = []
    else:
        ext_errors = errors
    local_errors: list = []
    lines = str(text or "").splitlines()
    total = len(lines)
    root: dict = {}

    def collect_block(start_idx, key_indent):
        collected = []
        j = start_idx
        while j < total:
            line = lines[j]
            if line.strip() == "":
                collected.append(None)
                j += 1
                continue
            ind = _indent_of(line)
            if ind <= key_indent:
                break
            collected.append((ind, line))
            j += 1
        nonblank = [ind for item in collected
                    if item is not None for ind, _ in [item]]
        if not nonblank:
            return "", j
        common = min(nonblank)
        out = []
        for item in collected:
            if item is None:
                out.append("")
            else:
                _ind, line = item
                out.append(line[common:] if len(line) >= common else "")
        while out and out[-1] == "":
            out.pop()
        if not out:
            return "", j
        return "\n".join(out) + "\n", j

    def parse_map(idx, map_indent, container):
        while idx < total:
            line = lines[idx]
            if line.strip() == "":
                idx += 1
                continue
            stripped_full = line.lstrip(" \t")
            if stripped_full.startswith("#"):
                idx += 1
                continue
            ind = _indent_of(line)
            if ind < map_indent:
                break
            if ind > map_indent:
                local_errors.append(
                    "line %d: unexpected indent, skipped" % (idx + 1))
                idx += 1
                continue
            content = line[ind:].rstrip()
            if content.startswith("-"):
                # A list starts here; end of this map.
                break
            if ":" not in content:
                local_errors.append(
                    "line %d: expected 'key: value', skipped" % (idx + 1))
                idx += 1
                continue
            key_part, _, after = content.partition(":")
            key = key_part.strip()
            if len(key) >= 2 and ((key[0] == '"' and key[-1] == '"')
                                  or (key[0] == "'" and key[-1] == "'")):
                key = key[1:-1]
            raw = after.strip()
            lineno = idx + 1
            if raw == "":
                # Nested block, list, or empty.
                j = idx + 1
                while j < total:
                    nxt = lines[j]
                    if nxt.strip() == "":
                        j += 1
                        continue
                    if nxt.lstrip(" \t").startswith("#"):
                        j += 1
                        continue
                    break
                if j >= total:
                    container[key] = ""
                    idx += 1
                    continue
                nxt = lines[j]
                nxt_ind = _indent_of(nxt)
                nxt_content = nxt[nxt_ind:].rstrip()
                if nxt_content.startswith("-") and nxt_ind > map_indent:
                    items, idx = parse_list(j, nxt_ind)
                    container[key] = items
                    continue
                if nxt_ind > map_indent:
                    sub: dict = {}
                    idx = parse_map(j, nxt_ind, sub)
                    container[key] = sub
                    continue
                container[key] = ""
                idx += 1
                continue
            if raw and raw[0] in "|>":
                text_block, idx = collect_block(idx + 1, ind)
                container[key] = text_block
                continue
            if _is_unsupported_scalar(raw):
                local_errors.append(
                    "line %d: unsupported YAML, skipped" % lineno)
                idx += 1
                continue
            container[key] = _process_scalar(raw)
            idx += 1
        return idx

    def parse_list(idx, list_indent):
        items: list = []
        while idx < total:
            line = lines[idx]
            if line.strip() == "":
                idx += 1
                continue
            if line.lstrip(" \t").startswith("#"):
                idx += 1
                continue
            ind = _indent_of(line)
            if ind < list_indent:
                break
            if ind > list_indent:
                local_errors.append(
                    "line %d: unexpected indent, skipped" % (idx + 1))
                idx += 1
                continue
            content = line[ind:].rstrip()
            if not content.startswith("-"):
                break
            if content == "-":
                dash_content = ""
            elif content.startswith("- ") or content.startswith("-\t"):
                dash_content = content[2:] if content[1] == " " else content[1:].lstrip(" \t")
                # content[2:] works for "- "; for tab form recompute
                if content.startswith("-\t"):
                    dash_content = content[2:].lstrip(" \t")
            else:
                dash_content = content[1:].lstrip(" \t")
            lineno = idx + 1
            if dash_content == "":
                j = idx + 1
                while j < total:
                    nxt = lines[j]
                    if nxt.strip() == "":
                        j += 1
                        continue
                    if nxt.lstrip(" \t").startswith("#"):
                        j += 1
                        continue
                    break
                if j < total and _indent_of(lines[j]) > list_indent:
                    nxt = lines[j]
                    nxt_ind = _indent_of(nxt)
                    nxt_content = nxt[nxt_ind:].rstrip()
                    if nxt_content.startswith("-"):
                        sub_items, idx = parse_list(j, nxt_ind)
                        items.append(sub_items)
                    else:
                        sub = {}
                        idx = parse_map(j, nxt_ind, sub)
                        items.append(sub)
                else:
                    items.append(None)
                    idx += 1
                continue
            if _is_unsupported_scalar(dash_content.strip()):
                local_errors.append(
                    "line %d: unsupported YAML, skipped" % lineno)
                idx += 1
                continue
            if ":" in dash_content:
                key_part, _, after = dash_content.partition(":")
                first_key = key_part.strip()
                if first_key == "":
                    # e.g. "- : value"; treat as scalar
                    items.append(_process_scalar(dash_content))
                    idx += 1
                    continue
                first_raw = after.strip()
                entry: dict = {}
                idx += 1
                if first_raw == "":
                    # value on following lines at +2 or block?
                    j = idx
                    while j < total:
                        nxt = lines[j]
                        if nxt.strip() == "":
                            j += 1
                            continue
                        if nxt.lstrip(" \t").startswith("#"):
                            j += 1
                            continue
                        break
                    if j < total:
                        nxt_ind = _indent_of(lines[j])
                        nxt_content = lines[j][nxt_ind:].rstrip()
                        if (nxt_ind == list_indent + 2
                                and ":" in nxt_content
                                and not nxt_content.startswith("-")):
                            pass  # handled by loop below
                        elif nxt_ind > list_indent and (
                                nxt_content.startswith("|")
                                or nxt_content.startswith(">")):
                            pass
                    entry[first_key] = ""
                elif first_raw and first_raw[0] in "|>":
                    text_block, idx = collect_block(idx, list_indent + 2)
                    # The block belongs to first_key; key indent is item+2
                    # Re-collect relative to the dash line instead when
                    # the header was inline.
                    entry[first_key] = text_block
                    # fall through to consume more keys below
                elif _is_unsupported_scalar(first_raw):
                    local_errors.append(
                        "line %d: unsupported YAML, skipped" % lineno)
                    # skip this pair, keep consuming sibling keys
                else:
                    entry[first_key] = _process_scalar(first_raw)
                # Consume following keys at item indent + 2.
                want = list_indent + 2
                while idx < total:
                    nxt = lines[idx]
                    if nxt.strip() == "":
                        idx += 1
                        continue
                    if nxt.lstrip(" \t").startswith("#"):
                        idx += 1
                        continue
                    nxt_ind = _indent_of(nxt)
                    if nxt_ind < want:
                        break
                    if nxt_ind > want:
                        local_errors.append(
                            "line %d: unexpected indent, skipped"
                            % (idx + 1))
                        idx += 1
                        continue
                    nxt_content = nxt[nxt_ind:].rstrip()
                    if nxt_content.startswith("-"):
                        break
                    if ":" not in nxt_content:
                        local_errors.append(
                            "line %d: expected 'key: value', skipped"
                            % (idx + 1))
                        idx += 1
                        continue
                    kpart, _, aval = nxt_content.partition(":")
                    kname = kpart.strip()
                    if len(kname) >= 2 and (
                            (kname[0] == '"' and kname[-1] == '"')
                            or (kname[0] == "'" and kname[-1] == "'")):
                        kname = kname[1:-1]
                    rval = aval.strip()
                    if rval == "":
                        entry[kname] = ""
                        idx += 1
                        continue
                    if rval and rval[0] in "|>":
                        text_block, idx = collect_block(idx + 1, nxt_ind)
                        entry[kname] = text_block
                        continue
                    if _is_unsupported_scalar(rval):
                        local_errors.append(
                            "line %d: unsupported YAML, skipped" % (idx + 1))
                        idx += 1
                        continue
                    entry[kname] = _process_scalar(rval)
                    idx += 1
                items.append(entry)
                continue
            items.append(_process_scalar(dash_content))
            idx += 1
        return items, idx

    try:
        parse_map(0, 0, root)
    except Exception as exc:
        local_errors.append("line 1: parse failed (%s)" % exc)
    result = _Parsed(root)
    result.errors = list(local_errors)
    try:
        ext_errors.extend(local_errors)
    except Exception:
        pass
    return result


def _enabled_flag(value):
    if isinstance(value, bool):
        return value
    if value is None:
        return True
    text = str(value).strip().lower()
    if text in ("false", "no", "0", "off", "n"):
        return False
    return True


PROFILE_PATH = ".radarhound/project.md"
CONFIG_PATH = ".radarhound/config.toml"
#: The settings that say which rules a review has.
RULE_SETTINGS = ("project_rules", "project_profile", "rules_files",
                 "rules_yaml", "rules_yaml_file")


def settings_at(base_dir, cfg, base, head=None):
    """``(cfg, changed)``. When git has the config file, the settings that
    choose the rules are those of the ``base`` commit, so the reviewed
    change cannot switch its rules off. With ``head``, ``changed`` is True
    when ``head`` holds other rule settings than ``base``; without it, when
    ``cfg`` has other values than ``base``. A config file that git does not
    have is the user's own and counts as it is. Never raises."""
    if not base:
        return cfg, False
    try:
        from . import config as config_mod

        tree = _tree(base_dir, base)
        held = [name for name in tree if name.lower() == CONFIG_PATH]
        # Also a committed link named .radarhound, which hides the file.
        if not held and not config_mod._came_with_repository(Path(base_dir)):
            return cfg, False
        then = _config_of(base_dir, tree)[0]
        used, changed = _with_rule_settings(cfg, then)
        if head:
            after = _config_of(base_dir, _tree(base_dir, head))[0]
            changed = _rule_values(then) != _rule_values(after)
        return used, changed
    except Exception:
        # No answer about the base commit. A config that came with the
        # repository then decides nothing about the rules: load_rules runs
        # with the defaults and says what it could not read.
        try:
            from . import config as config_mod

            if config_mod._came_with_repository(Path(base_dir)):
                return _with_rule_settings(cfg, {})[0], False
        except Exception:
            pass
        return cfg, False


def _config_of(repo, tree):
    """``(values, problem)`` of the config file that ``tree`` holds.
    ``problem`` says why a held file gives no values."""
    import tomllib

    held = [name for name in tree if name.lower() == CONFIG_PATH]
    if not held:
        return {}, ""
    text = _blob(repo, tree, held[0])
    if text is None:
        return {}, "a link that cannot be followed in the commit"
    try:
        return tomllib.loads(text), ""
    except ValueError as exc:
        return {}, str(exc)


def _rule_values(then):
    """The rule settings that the config values ``then`` give."""
    from . import config as config_mod

    used = _with_rule_settings(config_mod.default_config(), then)[0]
    return [getattr(used, key) for key in RULE_SETTINGS]


def _with_rule_settings(cfg, then):
    """``(copy of cfg, changed)`` with the rule settings of ``then``, the
    defaults where ``then`` has none."""
    import copy

    from . import config as config_mod

    defaults = config_mod.default_config()
    used, changed = copy.copy(cfg), False
    for key in RULE_SETTINGS:
        default = getattr(defaults, key)
        value = then.get(key, default)
        if not isinstance(value, type(default)):
            value = default
        if getattr(cfg, key, default) != value:
            changed = True
            setattr(used, key, value)
    return used, changed


def _tree(repo, commit):
    """``{path: (mode, blob sha)}`` of ``commit``. Raises GitError."""
    from . import gitutil

    out = gitutil.run(
        ["ls-tree", "-r", "-z", "--full-tree", commit], cwd=repo)
    entries = {}
    for piece in out.split("\0"):
        meta, _, path = piece.partition("\t")
        fields = meta.split()
        if path and len(fields) == 3 and fields[1] == "blob":
            entries[path] = (fields[0], fields[2])
    return entries


def _blob(repo, tree, path):
    """Text of ``path`` in ``tree``, or None. A symbolic link is followed
    inside the tree only, so it cannot name a file of the computer."""
    from . import gitutil

    for _hop in range(5):
        entry = tree.get(path)
        if entry is None:
            return None
        text = gitutil.run(["cat-file", "blob", entry[1]], cwd=repo)
        if entry[0] != "120000":
            return text
        path = posixpath.normpath(
            posixpath.join(posixpath.dirname(path), text))
    return None


def load_profile(base_dir, cfg, base=None):
    """Read ``.radarhound/project.md`` under ``base_dir`` or "".

    With ``base`` (the commit the reviewed change starts from), a profile
    that git has is read as that commit holds it, so that a change cannot
    give the reviewer its own instructions. A file git does not have is
    the user's own and is read where it is.
    """
    try:
        if not bool(getattr(cfg, "project_profile", True)):
            return ""
    except Exception:
        pass
    try:
        max_chars = int(getattr(cfg, "profile_max_chars", 6000))
    except (TypeError, ValueError):
        max_chars = 6000
    if max_chars <= 0:
        max_chars = 6000
    try:
        path = Path(base_dir) / ".radarhound" / "project.md"
    except Exception:
        return ""
    try:
        committed, text = False, None
        if base:
            from . import gitutil

            try:
                tree = _tree(base_dir, base)
                held = [name for name in tree if name.lower() == PROFILE_PATH]
                listed = gitutil.run(
                    ["ls-files", "-z", "--", ":(icase).radarhound"],
                    cwd=base_dir).split("\0")
                # The file, or a committed link named .radarhound, which
                # hides it.
                committed = bool(
                    {PROFILE_PATH, ".radarhound"}
                    & {name.lower() for name in (*tree, *listed)})
                if held:
                    text = _blob(base_dir, tree, held[0])
            except gitutil.GitError:
                # No repository, so no change that could hold the file.
                here = Path(base_dir).resolve()
                committed = any((folder / ".git").exists()
                                for folder in (here, *here.parents))
                if committed:
                    print("radarhound: warning: git could not say whether "
                          "%s is committed; reviewing without the project "
                          "profile" % PROFILE_PATH, file=sys.stderr)
        if not committed:
            if not path.exists():
                return ""
            text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    if text is None:
        return ""
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    break_pos = cut.rfind("\n")
    if break_pos != -1:
        cut = cut[:break_pos]
    return cut


def load_rules(repo_dir, cfg, root=None, base=None, head=None):
    """Load project rules from ``repo_dir`` using ``cfg``. Never raises.

    With ``base`` the rules files are read as that commit holds them, not
    from ``repo_dir``: the change under review must not set the rules it
    is reviewed by. With ``head`` too, ``Rules.edited`` names the rules
    files that the change touches.
    """
    try:
        profile = load_profile(root or repo_dir, cfg, base=base)
    except Exception:
        profile = ""
    rules = Rules(path_instructions=[], guidelines=[], errors=[], profile=profile)
    try:
        repo = Path(repo_dir) if repo_dir is not None else Path(".")
    except Exception as exc:
        rules.errors.append("rules: bad repo_dir (%s)" % exc)
        return rules
    try:
        use_yaml = bool(getattr(cfg, "rules_yaml", True))
    except Exception:
        use_yaml = True
    try:
        extra_patterns = list(getattr(cfg, "rules_files", ["CLAUDE.md"]))
    except Exception:
        extra_patterns = ["CLAUDE.md"]
    if extra_patterns is None:
        extra_patterns = []
    norm_extra = []
    try:
        for item in list(extra_patterns):
            norm_extra.append(str(item))
    except Exception:
        norm_extra = []

    tree = None
    if base:
        try:
            tree = _tree(repo, base)
        except Exception as exc:
            rules.errors.append(
                "rules: cannot read the base commit (%s); no rules files "
                "used" % exc)
            return rules
        try:
            problem = _config_of(repo, tree)[1]
        except Exception as exc:
            problem = str(exc)
        if problem:
            rules.errors.append(
                "rules: cannot read %s of the base commit (%s); the default "
                "rule settings are used" % (CONFIG_PATH, problem))

    yaml_patterns: list = []
    yaml_name = None
    try:
        if use_yaml:
            yaml_name = str(getattr(
                cfg, "rules_yaml_file", ".review-rules.yaml")
                or ".review-rules.yaml")
            yaml_path = Path(repo) / yaml_name
            tree_name = posixpath.normpath(yaml_name.replace("\\", "/"))
            # A file outside the repository is not part of the change.
            outside = (Path(yaml_name).is_absolute() or tree_name == ".."
                       or tree_name.startswith(("/", "../")))
            from_base = tree is not None and not outside
            if tree is not None and outside:
                # From the user's checkout, not from beside the snapshot.
                yaml_path = Path(root or repo) / yaml_name
            exists = False
            try:
                if from_base:
                    if tree_name not in tree:
                        # A file system may ignore case; a tree does not.
                        tree_name = next(
                            (name for name in tree
                             if name.lower() == tree_name.lower()), tree_name)
                    exists = tree_name in tree
                elif is_network_path(yaml_name):
                    rules.errors.append(
                        "rules: %s names another machine, not read"
                        % yaml_name)
                else:
                    exists = yaml_path.exists()
            except Exception:
                exists = False
            if exists:
                try:
                    text = (_blob(repo, tree, tree_name) if from_base
                            else yaml_path.read_text(
                                encoding="utf-8", errors="replace"))
                    if text is None:
                        rules.errors.append(
                            "rules: cannot read %s (a link that cannot be "
                            "followed in the commit)" % yaml_name)
                except Exception as exc:
                    rules.errors.append(
                        "rules: cannot read %s (%s)" % (yaml_name, exc))
                    text = None
                if text is not None:
                    parse_errors: list = []
                    try:
                        data = _parse_rules_yaml(text, parse_errors)
                    except Exception as exc:
                        data = {}
                        parse_errors.append(
                            "line 1: parse failed (%s)" % exc)
                    try:
                        rules.errors.extend(list(parse_errors))
                    except Exception:
                        pass
                    if not isinstance(data, dict):
                        data = {}
                    try:
                        reviews = data.get("reviews")
                    except Exception:
                        reviews = None
                    if isinstance(reviews, dict):
                        try:
                            items = reviews.get("path_instructions")
                        except Exception:
                            items = None
                        if isinstance(items, list):
                            for entry in items:
                                try:
                                    if not isinstance(entry, dict):
                                        continue
                                    glob = entry.get("path")
                                    body = entry.get("instructions")
                                    if glob is None or body is None:
                                        continue
                                    rules.path_instructions.append(
                                        (str(glob), str(body)))
                                except Exception as exc:
                                    rules.errors.append(
                                        "rules: bad path_instructions entry (%s)"
                                        % exc)
                    try:
                        kb = data.get("knowledge_base")
                    except Exception:
                        kb = None
                    enabled = True
                    guidelines_cfg = None
                    if isinstance(kb, dict):
                        try:
                            guidelines_cfg = kb.get("code_guidelines")
                        except Exception:
                            guidelines_cfg = None
                        if isinstance(guidelines_cfg, dict):
                            try:
                                enabled = _enabled_flag(
                                    guidelines_cfg.get("enabled", True))
                            except Exception:
                                enabled = True
                    if enabled and isinstance(guidelines_cfg, dict):
                        try:
                            patterns = guidelines_cfg.get("filePatterns")
                        except Exception:
                            patterns = None
                        if isinstance(patterns, list):
                            for pat in patterns:
                                try:
                                    if isinstance(pat, (dict, list)):
                                        continue
                                    yaml_patterns.append(str(pat))
                                except Exception as exc:
                                    rules.errors.append(
                                        "rules: bad filePattern (%s)" % exc)
    except Exception as exc:
        rules.errors.append("rules: load failed (%s)" % exc)

    combined = list(yaml_patterns) + list(norm_extra)
    if tree is not None and head:
        rules.edited = _edited_rules(repo, base, head, cfg, yaml_name,
                                     combined)
    if not combined and not rules.path_instructions:
        return rules
    try:
        from . import config as config_mod
    except Exception:
        config_mod = None
    try:
        from .passes import hunt as hunt_mod
        snapshot_files = (list(tree) if tree is not None
                          else hunt_mod.snapshot_files(str(repo)))
    except Exception as exc:
        rules.errors.append("rules: cannot list snapshot files (%s)" % exc)
        return rules
    seen = set()
    for pattern in combined:
        try:
            pat = str(pattern)
        except Exception:
            continue
        matches = []
        try:
            for candidate in snapshot_files or []:
                try:
                    text_path = str(candidate).replace("\\", "/")
                    if config_mod is not None:
                        hit = config_mod.match_glob(text_path, pat)
                    else:
                        hit = False
                    if hit and text_path not in seen:
                        matches.append(text_path)
                except Exception:
                    continue
        except Exception as exc:
            rules.errors.append("rules: bad pattern %r (%s)" % (pat, exc))
            continue
        try:
            matches.sort()
        except Exception:
            pass
        for relpath in matches:
            if relpath in seen:
                continue
            seen.add(relpath)
            try:
                if tree is not None:
                    body = _blob(repo, tree, relpath)
                    if body is None:
                        rules.errors.append(
                            "rules: cannot read %s (a link that cannot be "
                            "followed in the commit)" % relpath)
                        continue
                else:
                    body = (Path(repo) / relpath).read_text(
                        encoding="utf-8", errors="replace")
            except FileNotFoundError:
                continue
            except OSError as exc:
                rules.errors.append(
                    "rules: cannot read %s (%s)" % (relpath, exc))
                continue
            except Exception as exc:
                rules.errors.append(
                    "rules: cannot read %s (%s)" % (relpath, exc))
                continue
            rules.guidelines.append((relpath, body))
    return rules


def _edited_rules(repo, base, head, cfg, yaml_name, patterns):
    """The files between ``base`` and ``head`` that set review rules."""
    from . import config as config_mod
    from . import gitutil

    try:
        out = gitutil.run(
            ["diff", "--name-only", "--no-renames", "-z", base, head],
            cwd=repo)
    except gitutil.GitError:
        return []
    own = set()
    if yaml_name:
        own.add(posixpath.normpath(yaml_name.replace("\\", "/")).lower())
    profile = bool(getattr(cfg, "project_profile", True))
    return [path for path in out.split("\0") if path and (
        path.lower() in own
        or (profile and path.lower() == PROFILE_PATH)
        or any(config_mod.match_glob(path, str(pat)) for pat in patterns))]


def rules_for_chunk(rules, chunk_files, max_chars):
    """Render the rules applying to ``chunk_files``. Empty when none."""
    try:
        max_int = int(max_chars)
    except (TypeError, ValueError):
        max_int = 40000
    if max_int <= 0:
        max_int = 40000
    try:
        files = [str(p).replace("\\", "/") for p in (chunk_files or [])]
    except Exception:
        files = []
    try:
        instructions = list(getattr(rules, "path_instructions", []) or [])
    except Exception:
        instructions = []
    try:
        guides = list(getattr(rules, "guidelines", []) or [])
    except Exception:
        guides = []
    try:
        profile = str(getattr(rules, "profile", "") or "")
    except Exception:
        profile = ""
    if not instructions and not guides and not profile:
        return ""
    try:
        from . import config as config_mod
    except Exception:
        config_mod = None
    kept = []
    for entry in instructions:
        try:
            glob, body = entry
        except (TypeError, ValueError):
            continue
        try:
            gtext = str(glob)
        except Exception:
            continue
        hit = False
        for path in files:
            try:
                if config_mod is not None:
                    if config_mod.match_glob(path, gtext):
                        hit = True
                        break
                else:
                    if path == gtext:
                        hit = True
                        break
            except Exception:
                continue
        if hit:
            kept.append((gtext, str(body) if body is not None else ""))
    if not kept and not guides and not profile:
        return ""
    lines = []
    if profile:
        lines.extend(["## Project profile", "", profile.rstrip(), ""])
    if kept or guides:
        lines.extend([
            "## Project review rules",
            "",
            "These are this team's own review rules: the defect classes it finds most often. Check each changed line",
            "against every rule that applies to its file.",
            "",
        ])
    for glob, body in kept:
        lines.append("### Files matching %s" % glob)
        lines.append("")
        lines.append(str(body).rstrip())
        lines.append("")
    for entry in guides:
        try:
            relpath, body = entry
        except (TypeError, ValueError):
            continue
        lines.append("## Project guidelines (%s)" % relpath)
        lines.append("")
        lines.append(str(body).rstrip() if body is not None else "")
        lines.append("")
    text = "\n".join(lines)
    if len(text) <= max_int:
        return text
    cut = text[:max_int]
    break_pos = cut.rfind("\n")
    if break_pos != -1:
        cut = cut[:break_pos]
    cut = cut.rstrip()
    return cut + "\n[rules cut at %d chars]" % max_int
