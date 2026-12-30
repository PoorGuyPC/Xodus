#!/usr/bin/env python3
"""Scan a staged Xodus image for residual upstream branding.

The Core ISO build keeps its staged live root (work/tmp.*/x86_64/airootfs),
the ISO tree (work/tmp.*/iso) and the profile's boot menus after the image is
written. This scanner walks those trees without following symlinks, checks the
user-facing surfaces listed in qa/residual-branding-rules.json for upstream
branding terms, drops hits that qa/residual-branding-allowlist.json explains,
and writes a JSON and a Markdown report. In enforce mode it exits 1 when a
failing hit is not allow-listed; report mode always exits 0 after a scan.

Only the standard library is used, so the scanner and its unit tests run on
any host with Python 3.9 or newer.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
DEFAULT_RULES = HERE / "residual-branding-rules.json"
DEFAULT_ALLOWLIST = HERE / "residual-branding-allowlist.json"
MODES = {"text", "desktop-entry", "metadata", "qml", "filename"}
KINDS = {"label", "identifier"}
MAX_TEXT_BYTES = 4 * 1024 * 1024
MAX_EXCERPT = 200
VISIBLE_KEY = re.compile(r"^(?:Name|GenericName|Comment|Description|Keywords|X-GNOME-FullName)(?:\[[^\]]+\])?$")
JSON_VISIBLE_KEY = re.compile(r"^(?:Name|Description|Comment|GenericName|Keywords)(?:\[[^\]]+\])?$")
DISPLAY_KEY = re.compile(r"(?i)^[\w.-]*(?:title|text|label|caption|message|description|comment|tooltip|"
                         r"productname|versionedname|entryname|welcome|distributor|pretty_name|"
                         r"friendly_name)(?:\[[^\]]*\])?$")
# INI-style display keys are capitalised (Name=, GenericName=); lowercase "name"
# in JSON or QML usually selects a component by its runtime ID.
INI_DISPLAY_KEY = re.compile(r"^(?:Name|GenericName|X-GNOME-FullName)(?:\[[^\]]*\])?$")
ASSIGNED_KEY = re.compile(r"([A-Za-z0-9_.\-\[\]@]+)[\"']?\s*[=:]\s*[\"']?$")
QML_CALL = re.compile(r"\b(?:qsTr|qsTranslate|i18nc?|i18np|i18ncp|xi18nc?|tr)\s*\(\s*[\"'`]?$")
LOG_CALL = re.compile(r"\b(?:console\.(?:log|debug|info|warn|error|trace)|print)\s*\(")
QML_STRING = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|`(?:[^`\\]|\\.)*`')


class ScanError(Exception):
    """Invalid rules, allowlist or arguments."""


@dataclass(frozen=True)
class Term:
    id: str
    kind: str
    regex: re.Pattern


@dataclass(frozen=True)
class Surface:
    id: str
    root: str
    mode: str
    fail: frozenset
    patterns: tuple
    globs: tuple


@dataclass
class AllowEntry:
    path: re.Pattern
    path_glob: str
    terms: frozenset | None
    surfaces: frozenset | None
    contains: str | None
    reason: str
    used: int = 0


@dataclass
class Hit:
    root: str
    path: str
    surface: str
    term: str
    kind: str
    line: int | None
    excerpt: str
    failing: bool
    allowed_by: str | None = None

    def to_json(self) -> dict:
        data = {"root": self.root, "path": self.path, "surface": self.surface, "term": self.term,
                "kind": self.kind, "line": self.line, "excerpt": self.excerpt}
        if self.allowed_by is not None:
            data["allowed_by"] = self.allowed_by
        return data


@dataclass
class Result:
    roots: dict = field(default_factory=dict)
    missing_roots: list = field(default_factory=list)
    files_examined: int = 0
    skipped: list = field(default_factory=list)
    failing: list = field(default_factory=list)
    allowed: list = field(default_factory=list)
    info: list = field(default_factory=list)


def glob_regex(pattern: str) -> re.Pattern:
    """Translate a path glob with ** into an anchored regex over posix paths."""
    if not pattern or pattern.startswith("/") or ".." in PurePosixPath(pattern).parts:
        raise ScanError("unsafe or empty glob: " + repr(pattern))
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ScanError(f"cannot read {path}: {exc}") from exc


def load_rules(path: Path) -> tuple[list, list]:
    data = load_json(path)
    if data.get("schema") != 1:
        raise ScanError("rules schema must be 1")
    terms, seen = [], set()
    for raw in data.get("terms", []):
        if raw.get("kind") not in KINDS or not raw.get("id") or raw["id"] in seen:
            raise ScanError("invalid or duplicate term: " + repr(raw.get("id")))
        seen.add(raw["id"])
        try:
            terms.append(Term(raw["id"], raw["kind"], re.compile(raw["pattern"])))
        except re.error as exc:
            raise ScanError(f"bad pattern for term {raw['id']}: {exc}") from exc
    surfaces, seen = [], set()
    for raw in data.get("surfaces", []):
        fail = frozenset(raw.get("fail", []))
        if (not raw.get("id") or raw["id"] in seen or raw.get("mode") not in MODES
                or not raw.get("root") or not fail <= KINDS or not raw.get("paths")):
            raise ScanError("invalid or duplicate surface: " + repr(raw.get("id")))
        seen.add(raw["id"])
        surfaces.append(Surface(raw["id"], raw["root"], raw["mode"], fail,
                                tuple(glob_regex(p) for p in raw["paths"]),
                                tuple(tuple(p.split("/")) for p in raw["paths"])))
    if not terms or not surfaces:
        raise ScanError("rules need at least one term and one surface")
    return terms, surfaces


def could_contain(dir_parts: tuple, glob_parts: tuple) -> bool:
    """True if some path below this directory may match the glob (prunes the walk)."""
    for index, segment in enumerate(glob_parts):
        if "**" in segment:
            return True
        if index >= len(dir_parts):
            return True
        if not fnmatch.fnmatchcase(dir_parts[index], segment):
            return False
    return False


def load_allowlist(path: Path, terms: list, surfaces: list) -> list:
    data = load_json(path)
    if data.get("schema") != 1:
        raise ScanError("allowlist schema must be 1")
    term_ids = {t.id for t in terms}
    surface_ids = {s.id for s in surfaces}
    entries = []
    for raw in data.get("entries", []):
        reason = (raw.get("reason") or "").strip()
        if not raw.get("path") or len(reason) < 10:
            raise ScanError("allowlist entry needs a path and a reason: " + repr(raw))
        entry_terms = frozenset(raw["terms"]) if "terms" in raw else None
        entry_surfaces = frozenset(raw["surfaces"]) if "surfaces" in raw else None
        if entry_terms is not None and not entry_terms <= term_ids:
            raise ScanError("allowlist names unknown terms: " + repr(sorted(entry_terms - term_ids)))
        if entry_surfaces is not None and not entry_surfaces <= surface_ids:
            raise ScanError("allowlist names unknown surfaces: " + repr(sorted(entry_surfaces - surface_ids)))
        entries.append(AllowEntry(glob_regex(raw["path"]), raw["path"], entry_terms, entry_surfaces,
                                  raw.get("contains"), reason))
    return entries


def read_text(path: Path) -> str | None:
    """Return decoded text for a small regular non-binary file, else None."""
    with open(path, "rb") as stream:
        data = stream.read(MAX_TEXT_BYTES + 1)
    if len(data) > MAX_TEXT_BYTES or b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace").removeprefix("\ufeff")


def printable(name: str) -> str:
    """File names that are not valid UTF-8 come back from os.walk with lone
    surrogates, which cannot be written to the UTF-8 report or the log. Show
    the undecodable bytes as backslash escapes instead."""
    return name.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


def match_terms(text: str, terms: list) -> list:
    """Return (term, match) pairs; identifier terms only where no label term hit."""
    labels = [(t, m) for t in terms if t.kind == "label" for m in t.regex.finditer(text)]
    covered = [(m.start(), m.end()) for _, m in labels]
    found = list(labels)
    for term in terms:
        if term.kind != "identifier":
            continue
        for m in term.regex.finditer(text):
            if not any(s <= m.start() < e for s, e in covered):
                found.append((term, m))
    return found


def strip_comment(line: str) -> str | None:
    stripped = line.lstrip()
    if not stripped or stripped.startswith(("#", ";", "//")):
        return None
    return line


def is_bare_identifier(prefix: str, segment: str, match: re.Match) -> bool:
    """True when a label-shaped match is the whole value of a non-display key or literal.

    plugin=PearDock, Theme=pearOS or "name":"PearClock" select a component by its
    runtime ID; title-text: "pearOS" or text: "pearOS" is shown to the user.
    """
    token = match.group(0)
    if any(ch.isspace() for ch in token):
        return False
    before = (prefix + segment[:match.start()]).rstrip()
    after = segment[match.end():].lstrip()
    if after and after[0] not in "\"',;}])":
        return False
    if not before:
        # The term is alone on its line (HTML or text body, a list item):
        # nothing marks it as a key's value, so treat it as shown.
        return False
    if before[-1] not in "=:\"'`(":
        return False
    if QML_CALL.search(before):
        return False
    key = ASSIGNED_KEY.search(before)
    if key is None:
        return True
    name = key.group(1)
    return not (DISPLAY_KEY.match(name.rsplit(".", 1)[-1]) or INI_DISPLAY_KEY.match(name))


def text_segments(mode: str, text: str):
    """Yield (line_number, segment, prefix) for what a user can see in this mode.

    prefix is the text before the segment on its line, used to tell a bare
    identifier value from a display string; None means every match is a label
    (desktop-entry and metadata modes only yield display keys).
    """
    if mode == "text":
        for number, line in enumerate(text.splitlines(), 1):
            if strip_comment(line) is not None:
                yield number, line, ""
        return
    if mode == "qml":
        in_block = False
        for number, line in enumerate(text.splitlines(), 1):
            if in_block:
                if "*/" not in line:
                    continue
                line, in_block = line.split("*/", 1)[1], False
            while "/*" in line:
                before, _, after = line.partition("/*")
                if "*/" in after:
                    line = before + after.split("*/", 1)[1]
                else:
                    line, in_block = before, True
            if line.lstrip().startswith("//") or line.lstrip().startswith("import ") or LOG_CALL.search(line):
                continue
            for literal in QML_STRING.finditer(line):
                yield number, literal.group(0)[1:-1], line[:literal.start() + 1]
        return
    if mode == "metadata" and text.lstrip().startswith(("{", "[")):
        try:
            document = json.loads(text)
        except ValueError:
            document = None
        if document is not None:
            for number, value in json_visible(document):
                yield number, value, None
            return
    # desktop-entry, and INI-style metadata (metadata.desktop, *.colors, index.theme)
    section, hidden, pending = None, False, []
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1]
            continue
        if "=" not in stripped:
            continue
        key, value = (part.strip() for part in stripped.split("=", 1))
        if mode == "desktop-entry":
            if section == "Desktop Entry" and key == "Hidden" and value.lower() == "true":
                hidden = True
            if section != "Desktop Entry" and not (section or "").startswith("Desktop Action "):
                continue
        if VISIBLE_KEY.match(key):
            pending.append((number, value, None))
    if not hidden:
        yield from pending


def json_visible(node, key=None):
    if isinstance(node, dict):
        for child_key, value in node.items():
            if child_key in ("Authors", "Translators", "Website", "BugReportUrl", "License", "Copyright", "Id"):
                continue
            yield from json_visible(value, child_key)
    elif isinstance(node, list):
        for value in node:
            yield from json_visible(value, key)
    elif isinstance(node, str) and key is not None and JSON_VISIBLE_KEY.match(key):
        yield None, node


def excerpt(text: str, match: re.Match) -> str:
    start = max(0, match.start() - 60)
    snippet = text[start:start + MAX_EXCERPT].strip()
    return snippet.replace("\t", " ")


class Scanner:
    def __init__(self, terms, surfaces, allowlist):
        self.terms = terms
        self.surfaces = surfaces
        self.allowlist = allowlist

    def allowed(self, hit: Hit) -> AllowEntry | None:
        for entry in self.allowlist:
            if not entry.path.match(hit.path):
                continue
            if entry.terms is not None and hit.term not in entry.terms:
                continue
            if entry.surfaces is not None and hit.surface not in entry.surfaces:
                continue
            if entry.contains is not None and entry.contains not in hit.excerpt:
                continue
            return entry
        return None

    def record(self, result: Result, hit: Hit) -> None:
        if not hit.failing:
            result.info.append(hit)
            return
        entry = self.allowed(hit)
        if entry is None:
            result.failing.append(hit)
        else:
            entry.used += 1
            hit.allowed_by = entry.path_glob + " — " + entry.reason
            result.allowed.append(hit)

    def scan(self, roots: dict) -> Result:
        result = Result()
        for name in sorted({s.root for s in self.surfaces}):
            path = roots.get(name)
            if path is None or not path.is_dir() or path.is_symlink():
                result.missing_roots.append(name)
            else:
                result.roots[name] = str(path)
        for name, base in sorted(result.roots.items()):
            surfaces = [s for s in self.surfaces if s.root == name]
            self.walk(result, name, Path(base), surfaces)
        result.failing.sort(key=lambda h: (h.root, h.path, h.line or 0, h.term))
        result.allowed.sort(key=lambda h: (h.root, h.path, h.line or 0, h.term))
        result.info.sort(key=lambda h: (h.root, h.path, h.line or 0, h.term))
        return result

    def walk(self, result: Result, root_name: str, base: Path, surfaces: list) -> None:
        name_surfaces = [s for s in surfaces if s.mode == "filename"]
        content_surfaces = [s for s in surfaces if s.mode != "filename"]
        reported_name_prefixes: set = set()

        def onerror(exc: OSError) -> None:
            result.skipped.append({"root": root_name, "path": printable(os.path.relpath(exc.filename, base))
                                   if exc.filename else "?", "reason": exc.strerror or str(exc)})

        globs = [g for s in surfaces for g in s.globs]
        for directory, dirnames, filenames in os.walk(base, onerror=onerror, followlinks=False):
            dirnames.sort()
            rel_dir = os.path.relpath(directory, base)
            rel_dir = "" if rel_dir == "." else rel_dir.replace(os.sep, "/")
            for entry_name in dirnames + sorted(filenames):
                rel = f"{rel_dir}/{entry_name}" if rel_dir else entry_name
                self.check_name(result, root_name, rel, name_surfaces, reported_name_prefixes)
            parts = tuple(rel_dir.split("/")) if rel_dir else ()
            dirnames[:] = [d for d in dirnames if any(could_contain(parts + (d,), g) for g in globs)]
            for filename in sorted(filenames):
                rel = f"{rel_dir}/{filename}" if rel_dir else filename
                matching = [s for s in content_surfaces if any(p.match(rel) for p in s.patterns)]
                if matching:
                    self.check_content(result, root_name, base, rel, matching)

    def check_name(self, result, root_name, rel, surfaces, reported) -> None:
        if any(rel == p or rel.startswith(p + "/") for p in reported):
            return  # a parent directory already carries this hit
        name = rel.rsplit("/", 1)[-1]
        for surface in surfaces:
            if not any(p.match(rel) for p in surface.patterns):
                continue
            # Treat separators as spaces so os_pearos.png or pear-plymouth read as words.
            probe = re.sub(r"[-_.]+", " ", name)
            for term, _match in match_terms(probe, self.terms):
                reported.add(rel)
                self.record(result, Hit(root_name, printable(rel), surface.id, term.id, term.kind, None,
                                        printable(name), term.kind in surface.fail))
            return

    def check_content(self, result, root_name, base, rel, surfaces) -> None:
        path = base / rel
        try:
            info = os.lstat(path)
        except OSError as exc:
            result.skipped.append({"root": root_name, "path": printable(rel), "reason": exc.strerror or str(exc)})
            return
        if stat.S_ISLNK(info.st_mode):
            result.skipped.append({"root": root_name, "path": printable(rel), "reason": "symlink not followed"})
            return
        if not stat.S_ISREG(info.st_mode):
            return
        try:
            text = read_text(path)
        except OSError as exc:
            result.skipped.append({"root": root_name, "path": printable(rel), "reason": exc.strerror or str(exc)})
            return
        if text is None:
            result.skipped.append({"root": root_name, "path": printable(rel), "reason": "binary or larger than 4 MiB"})
            return
        result.files_examined += 1
        surface = surfaces[0]  # rules order decides which surface owns a path
        for line, segment, prefix in text_segments(surface.mode, text):
            for term, match in match_terms(segment, self.terms):
                kind = term.kind
                if kind == "label" and prefix is not None and is_bare_identifier(prefix, segment, match):
                    kind = "identifier"
                self.record(result, Hit(root_name, printable(rel), surface.id, term.id, kind, line,
                                        excerpt(segment, match), kind in surface.fail))


def write_reports(result: Result, scanner: Scanner, mode: str, output: Path) -> tuple[Path, Path]:
    output.mkdir(parents=True, exist_ok=True)
    unused = [{"path": e.path_glob, "reason": e.reason} for e in scanner.allowlist if e.used == 0]
    status = "fail" if result.failing and mode == "enforce" else ("hits" if result.failing else "pass")
    report = {
        "schema": 1,
        "mode": mode,
        "status": status,
        "roots": result.roots,
        "missing_roots": result.missing_roots,
        "files_examined": result.files_examined,
        "counts": {"failing": len(result.failing), "allowed": len(result.allowed),
                   "info": len(result.info), "skipped": len(result.skipped),
                   "unused_allowlist_entries": len(unused)},
        "failing": [h.to_json() for h in result.failing],
        "allowed": [h.to_json() for h in result.allowed],
        "info": [h.to_json() for h in result.info],
        "skipped": result.skipped,
        "unused_allowlist_entries": unused,
    }
    json_path = output / "xodus-residual-branding-report.json"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    lines = ["# Xodus residual branding scan", "",
             f"Mode: `{mode}`; status: **{status}**; files examined: {result.files_examined}.", "",
             f"Failing hits: {len(result.failing)}; allow-listed: {len(result.allowed)}; "
             f"informational identifiers: {len(result.info)}; skipped files: {len(result.skipped)}.", ""]
    if result.missing_roots:
        lines += ["Roots not scanned (absent): " + ", ".join(result.missing_roots), ""]
    if result.failing:
        lines += ["## Failing hits", "", "| root | path | line | surface | term | excerpt |", "| --- | --- | --- | --- | --- | --- |"]
        for hit in result.failing:
            cell = hit.excerpt.replace("|", "\\|")
            lines.append(f"| {hit.root} | `{hit.path}` | {hit.line or ''} | {hit.surface} | {hit.term} | {cell} |")
        lines.append("")
    if unused:
        lines += ["## Allowlist entries that matched nothing", ""] + [f"- `{u['path']}` — {u['reason']}" for u in unused] + [""]
    md_path = output / "xodus-residual-branding-report.md"
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return json_path, md_path


def parse_roots(values: list) -> dict:
    roots = {}
    for value in values:
        name, sep, path = value.partition("=")
        if not sep or not re.fullmatch(r"[a-z][a-z0-9-]*", name) or not path or name in roots:
            raise ScanError("--root expects a unique NAME=PATH, got " + repr(value))
        roots[name] = Path(path)
    return roots


def annotate(result: Result, limit: int = 10) -> None:
    """Emit GitHub Actions annotations so hits show without downloading the artifact."""
    for hit in result.failing[:limit]:
        where = f"{hit.root}:/{hit.path}" + (f":{hit.line}" if hit.line else "")
        print(f"::warning title=Residual branding ({hit.term})::{where} [{hit.surface}] {hit.excerpt}"
              .replace("\n", " "))
    if result.failing:
        paths = sorted({f"{h.root}:/{h.path}" for h in result.failing})
        summary = f"{len(result.failing)} hit(s) in {len(paths)} path(s): " + "; ".join(paths)
        print("::notice title=Residual branding summary::" + summary[:3800])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", action="append", default=[], metavar="NAME=PATH",
                        help="tree to scan; names used by the rules are image, iso, profile, artifacts")
    parser.add_argument("--rules", type=Path, default=DEFAULT_RULES)
    parser.add_argument("--allowlist", type=Path, default=DEFAULT_ALLOWLIST)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--mode", choices=("enforce", "report"), default="enforce",
                        help="enforce exits 1 on non-allow-listed hits; report only records them")
    parser.add_argument("--require-root", action="append", default=[], metavar="NAME",
                        help="exit 2 if this root is absent")
    parser.add_argument("--github-annotations", action="store_true")
    args = parser.parse_args(argv)
    try:
        terms, surfaces = load_rules(args.rules)
        allowlist = load_allowlist(args.allowlist, terms, surfaces)
        roots = parse_roots(args.root)
    except ScanError as exc:
        print("residual branding scan: " + str(exc), file=sys.stderr)
        return 2
    scanner = Scanner(terms, surfaces, allowlist)
    try:
        result = scanner.scan(roots)
        json_path, md_path = write_reports(result, scanner, args.mode, args.output_dir)
    except Exception as exc:  # exit 2 means the scan itself broke, in either mode; 1 means hits
        import traceback
        traceback.print_exc()
        print(f"residual branding scan: scan aborted ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 2
    missing_required = sorted(set(args.require_root) & set(result.missing_roots))
    print(f"residual branding scan: {len(result.failing)} failing, {len(result.allowed)} allow-listed, "
          f"{len(result.info)} info, {result.files_examined} files examined; reports {json_path} {md_path}")
    for hit in result.failing:
        print(f"  HIT {hit.root}:/{hit.path}{':' + str(hit.line) if hit.line else ''} "
              f"[{hit.surface}/{hit.term}] {hit.excerpt}")
    if args.github_annotations:
        annotate(result)
    if missing_required:
        print("residual branding scan: required root(s) absent: " + ", ".join(missing_required), file=sys.stderr)
        return 2
    if result.failing and args.mode == "enforce":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
