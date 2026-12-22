#!/usr/bin/env python3
"""Portable Paths checker: find private paths in a git repository (HEAD, history or a whole fleet).

Usage (single repository, working tree or bare mirror):
    scan_paths.py --head <repo> [--visibility public|private] [--json-out F] [--csv-out F]
    scan_paths.py --history <repo> ...        (every blob reachable from every ref)
    scan_paths.py --head <repo> --history <repo>
Usage (fleet, every git repo or bare mirror directly under a folder):
    scan_paths.py --fleet <dir> [--history] --visibility-map map.json --json-out F --csv-out F [--resume]
    scan_paths.py --where                     (print the standard and the default denylist location)

Six classes (Portable Paths Standard section 1): private-absolute, workspace-internal,
private-name, third-party-default, placeholder, generated-state.  Severity: public repository
FAIL, private repository WARN; third-party-default and placeholder are ALLOWED.  A
third-party-default without an environment lookup in the same file is private-absolute WARN.

Private-name terms are read at run time from the denylist file (never copied here):
    the default locations come from the machine-local config (see LOCAL_CONFIG_NAME below);
    env PORTABLE_PATHS_DENYLIST / PORTABLE_PATHS_ALLOWLIST override them.
    The allowlist defaults to allowlist.txt beside the denylist.  If no denylist file exists the
    private-name class is skipped and every report says so.  Matched private-name text is never
    stored or printed; only a 16-hex hash of it.

Exemptions (GATE_DESIGN rule a): committed .portable-paths-allow (TOML, [[allow]] with path,
pattern, reason, owner, review_by) and the inline comment "portable-paths: allow" on a line.
An entry missing reason/owner/review_by does not apply and is itself a WARN finding; an entry
past review_by does not apply and fails (FAIL public, WARN private).  --no-exemptions disables
every exemption, including the self-exemption, for negative-control runs.

COVERAGE (GATE_DESIGN rule c), also printed in every report: only the text suffixes in
TEXT_SUFFIXES and names in TEXT_NAMES are opened; files above --max-bytes, binary blobs
(NUL in the first 8 KiB), symlinks and submodules are skipped and counted.  Files in vendored folders
are opened for the private-name class only (path classes stay skipped there) and counted.
History mode opens each reachable blob once, under the first path git reports for it.  Not
scanned at all: commit messages, tag text, ref names, binary files, and any path written in a
form no pattern describes.  A PASS is a pass over the files that were opened.

Exit 1 when any FAIL is found (history-only FAILs count only when --head is not also given,
because history-only findings never block the pass line), else 0.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import datetime as _dt
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

# ----------------------------------------------------------------------------------------
# Constants (scanned like any other code).  Locations that name the private workspace live
# in the SELF-EXEMPTION block further down.
# ----------------------------------------------------------------------------------------
PA, WI, PN, TP, PH, GS = ("private-absolute", "workspace-internal", "private-name",
                          "third-party-default", "placeholder", "generated-state")
SIX_CLASSES = (PA, WI, PN, TP, PH, GS)
FAIL, WARN, ALLOWED = "FAIL", "WARN", "ALLOWED"
ALLOW_FILE = ".portable-paths-allow"
INLINE_MARK = "portable-paths: allow"
DEFAULT_MAX_BYTES = 2_000_000
EXCERPT_MAX = 120

VENDORED_DIRS = frozenset({"node_modules", "vendor", "site_libs", "third_party", ".venv", "dist", "build"})
TEXT_SUFFIXES = frozenset("""
.py .pyi .r .rmd .qmd .md .markdown .rst .txt .json .jsonl .ndjson .toml .yaml .yml .cfg .ini .conf
.properties .sh .bash .zsh .ps1 .psm1 .bat .cmd .js .mjs .cjs .ts .tsx .jsx .vue .svelte .html .htm
.css .scss .svg .do .ado .mata .ipynb .tex .bib .csv .tsv .env .example .sample .lock .rs .go .sql
.java .kt .c .h .cpp .hpp .cs .rb .php .jl .m .lua .ex .exs .xml .log .gradle .tf .mk .cmake .gitignore
""".split())
# Suffixes never opened (binary formats). A file whose suffix is neither here nor in TEXT_SUFFIXES is
# opened only when its first 8 KB is NUL-free strict UTF-8 ("sniffed"), so unlisted text such as
# .Rproj.user state files, *.backup_<date> copies and *.error logs is not missed.
BINARY_SUFFIXES = frozenset("""
.pdf .png .jpg .jpeg .gif .bmp .tif .tiff .webp .ico .icns .psd .ai .eps .heic .avif .mp3 .mp4 .m4a .wav
.flac .ogg .mov .avi .mkv .webm .zip .gz .tgz .bz2 .xz .7z .rar .zst .tar .jar .war .whl .egg .parquet
.feather .arrow .orc .avro .pkl .pickle .npy .npz .h5 .hdf5 .nc .rds .rdata .rda .dta .sav .sas7bdat
.xls .xlsx .xlsm .doc .docx .ppt .pptx .odt .ods .odp .pyc .pyo .so .dll .exe .dylib .a .o .lib .class
.wasm .pmtiles .mbtiles .sqlite .sqlite3 .db .duckdb .woff .woff2 .ttf .otf .eot .bin .dat .pt .pth
.onnx .safetensors .ckpt .gguf .mo .tflite .glb .gltf .fbx .blend .unitypackage .dmg .iso .msi .apk
""".split())
TEXT_NAMES = frozenset({"dockerfile", "makefile", "justfile", "procfile", "readme", "license", "description",
                        "namespace", ".gitignore", ".gitattributes", ".env", ".editorconfig", ".rprofile",
                        ".dockerignore", ".gitmodules", "requirements.txt", "cname"})
GENERATED_GLOBS = ("*_state*.json", "*.log", "build_state*", "manifest*.json", "*_ledger*.csv")
# Notebooks are generated-state only when they carry stored outputs.
ENV_LOOKUP = re.compile(r"os\.environ|os\.getenv|Sys\.getenv|process\.env|shutil\.which|Sys\.which|\bgetenv\(")
CODE_SUFFIXES = frozenset(".py .r .js .mjs .cjs .ts .tsx .jsx .sh .bash .ps1 .bat .cmd .do .ado .jl .rb .go .rs .java".split())
DOC_SUFFIXES = frozenset(".md .markdown .rst .txt .qmd .rmd .tex".split())

SUFFIXES_NOTE = ", ".join(sorted(TEXT_SUFFIXES))

# ----------------------------------------------------------------------------------------
# Machine-local settings.  The denylist location, the standard's location and the rules that
# describe one particular workspace layout ("workspace rules", class workspace-internal) are not
# part of this file: they are read from a JSON file that is never committed:
#   env PORTABLE_PATHS_CONFIG, else portable-paths.local.json in the folder above scripts/,
#   else ~/.config/portable-paths/config.json.
# Keys: "denylist", "allowlist" (optional), "standard", "workspace_rules": [[rule id, regex], ...].
# Without the file the checker runs the generic path classes only, and every report says so.
# ----------------------------------------------------------------------------------------
LOCAL_CONFIG_NAME = "portable-paths.local.json"


def _local_config_path() -> Optional[Path]:
    env = os.environ.get("PORTABLE_PATHS_CONFIG")
    if env:
        return Path(env) if Path(env).is_file() else None
    for cand in (Path(__file__).resolve().parent.parent / LOCAL_CONFIG_NAME,
                 Path.home() / ".config" / "portable-paths" / "config.json"):
        if cand.is_file():
            return cand
    return None


LOCAL_CONFIG_PATH = _local_config_path()
LOCAL_CONFIG: dict = json.loads(LOCAL_CONFIG_PATH.read_text(encoding="utf-8")) if LOCAL_CONFIG_PATH else {}
DEFAULT_DENYLIST: Optional[Path] = Path(LOCAL_CONFIG["denylist"]) if LOCAL_CONFIG.get("denylist") else None
DEFAULT_ALLOWLIST: Optional[Path] = Path(LOCAL_CONFIG["allowlist"]) if LOCAL_CONFIG.get("allowlist") else None
STANDARD_PATH: Optional[Path] = Path(LOCAL_CONFIG["standard"]) if LOCAL_CONFIG.get("standard") else None
WORKSPACE_RULES: list = [(rid, rx) for rid, rx in LOCAL_CONFIG.get("workspace_rules", [])]

# ----------------------------------------------------------------------------------------
# SELF-EXEMPTION-BEGIN
# SELF-EXEMPTION: the single self-exemption of this gate (GATE_DESIGN rule b).  Everything
# between the BEGIN and END marker lines is this scanner's own pattern table.  It necessarily contains the strings it forbids.  When the scanned
# repository IS this skill, these lines (and the tests/fixtures/ folder) are not reported.
# Nothing else is exempt; --no-exemptions removes even this.
# ----------------------------------------------------------------------------------------

_TAIL = r"""[^\s"'`<>|,;)\]}]*"""
# (rule id, class, compiled regex).  Priority on overlap: third-party, workspace, absolute.
RULES: list[tuple[str, str, "re.Pattern[str]"]] = [
    ("TP-PROGFILES", TP, re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]{1,2}Program Files(?: \(x86\))?(?:[\\/]" + _TAIL + r")?")),
    ("TP-UNIX", TP, re.compile(r"(?<![\w.])/(?:usr/local/(?:bin|sbin|lib)|opt/homebrew)(?:/" + _TAIL + r")?")),
    *[(rid, WI, re.compile(rx)) for rid, rx in WORKSPACE_RULES],   # from the local config
                            ("PA-DRIVE", PA, re.compile(
        r"(?<![A-Za-z0-9_%])[A-Za-z]:"
        r"(?![\\]{1,2}[ntr](?:[\"'`{}()\\\s,;]|$))"                    # escape sequence: e:\n" , %s:\n , A:\n{A}
        r"[\\/]{1,2}"
        r"(?!(?:path|Path|PATH)(?:[\\/]|\b)|[Yy]our|YOUR|\.\.\.)"        # placeholders: path\to, YourFolder, ...
        r"(?!Users[\\/]{1,2}(?:[`\"'\s)<,;]|$))"                     # bare Users prefix, no name
        r"(?!Users[\\/]{1,2}(?:someone|you|user|username|name|me|example|alice|bob|jdoe|<)\b)"  # fake users
        r"(?=[A-Za-z0-9_.$@~-])" + _TAIL)),
    ("PA-USERS", PA, re.compile(r"(?<![\w.])/Users/(?!(?:you|user|username|name|me|Shared|Public|alice|bob|jdoe|example|someone)\b|[<{$%])[A-Za-z0-9_][^/\s\"'<>`)|]*")),
    ("PA-HOME", PA, re.compile(r"(?<![\w.])/home/(?!(?:someone|runner|user|you|username|name|me|vscode|jovyan|appuser|app|node|nonroot|ubuntu|rstudio|docker|alice|bob|example)\b|[<{$%])[A-Za-z_][A-Za-z0-9_-]*")),
    ("PA-MNT", PA, re.compile(r"(?<![\w.])/mnt/[a-z]/" + _TAIL)),
    ("PA-UNC", PA, re.compile(r"(?<![\w:\\/.])\\\\(?!(?:fileserver|server|host|hostname|example|nas|share)\\)[A-Za-z0-9_.-]+\\[A-Za-z0-9_$.-]{2,}")),
    # Percent-encoded forms (RStudio .Rproj.user state, URLs, saved query strings): C%3A%2F..., %2FUsers%2F<name>
    ("PA-PCT-DRIVE", PA, re.compile(r"(?<![A-Za-z0-9_%])[A-Za-z]%3[Aa](?:%2[Ff]|%5[Cc]){1,2}[A-Za-z0-9_.$@~%-]+")),
    ("PA-PCT-HOME", PA, re.compile(r"%2[Ff](?:Users|home)%2[Ff](?!(?:you|user|username|name|me|someone|runner|Shared|Public)%2)"
                                   r"[A-Za-z0-9_][A-Za-z0-9_.-]*")),
    ("PA-FILEURL", PA, re.compile(r"file:///(?:[A-Za-z]:|Users|home|mnt)" + _TAIL)),
]
PLACEHOLDER_RULES: list[tuple[str, "re.Pattern[str]"]] = [
    ("PH-DOC", re.compile(
        r"<repo>|<data-dir>|<user>|\$HOME\b|(?<![\w.])~/|%USERPROFILE%|\$\{[A-Za-z_][A-Za-z0-9_]*\}"
        r"|/home/(?:someone|runner)\b|/Users/you\b|[A-Za-z]:[\\/]Users[\\/]you\b")),
]
# SELF-EXEMPTION-END

PRIORITY = {TP: 1, WI: 2, PA: 3, PN: 4}


# ----------------------------------------------------------------------------------------
# Data classes
# ----------------------------------------------------------------------------------------
@dataclass
class AllowEntry:
    """One valid, unexpired [[allow]] entry."""
    path: str
    pattern: Optional["re.Pattern[str]"]
    cls: Optional[str]


@dataclass
class Ctx:
    """Everything a scan of one repository needs."""
    repo: str
    visibility: str
    deny: list = field(default_factory=list)          # [(index, compiled)]
    allow_re: list = field(default_factory=list)      # compiled allowlist patterns
    exemptions: bool = True
    entries: list = field(default_factory=list)       # [AllowEntry]
    self_prefix: Optional[str] = None
    own_words: frozenset = frozenset()                # the repository's own name, normalized (never private here)
    max_bytes: int = DEFAULT_MAX_BYTES
    jobs: int = 1


@dataclass
class Stats:
    """Counters that feed the summary row and the coverage statement."""
    files_scanned: int = 0
    blobs_scanned: int = 0
    skipped_large: int = 0
    skipped_binary: int = 0
    skipped_suffix: int = 0
    skipped_other: int = 0
    skipped_vendored: Counter = field(default_factory=Counter)
    vendored_name_files: int = 0
    self_exempt_files: int = 0
    self_exempt_lines: int = 0
    exempted: int = 0
    generated_files: set = field(default_factory=set)
    refs_scanned: int = 0


# ----------------------------------------------------------------------------------------
# Git access (works for working trees and bare mirrors)
# ----------------------------------------------------------------------------------------
class Git:
    """Thin wrapper over the git command line for one repository directory."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo

    def run(self, *args: str, input: Optional[bytes] = None) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(self.repo), *args],
                              capture_output=True, input=input)

    def ok(self, *args: str) -> Optional[bytes]:
        r = self.run(*args)
        return r.stdout if r.returncode == 0 else None


class CatFile:
    """A persistent `git cat-file --batch` process reading blobs by object id."""

    def __init__(self, repo: Path) -> None:
        self.p = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def get(self, sha: str) -> Optional[bytes]:
        assert self.p.stdin is not None and self.p.stdout is not None
        self.p.stdin.write(sha.encode() + b"\n")
        self.p.stdin.flush()
        parts = self.p.stdout.readline().split()
        if len(parts) < 3 or parts[1] == b"missing":
            return None
        data = self.p.stdout.read(int(parts[2]))
        self.p.stdout.read(1)
        return data

    def close(self) -> None:
        try:
            if self.p.stdin:
                self.p.stdin.close()
            self.p.wait(timeout=10)
        except Exception:  # noqa: BLE001 - best effort shutdown
            self.p.kill()


# ----------------------------------------------------------------------------------------
# Private-name lists, exemptions
# ----------------------------------------------------------------------------------------
def _read_patterns(path: Path) -> list[str]:
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            out.append(s)
    return out


_LIT_CACHE: dict[str, Optional[tuple[str, ...]]] = {}
_LOOKAROUND = re.compile(r"\(\?<?[=!](?:[^()\\]|\\.|\([^()]*\))*\)")


def required_literals(pattern: str) -> Optional[tuple[str, ...]]:
    """Case-folded words of which at least one must occur in any text the pattern matches, or None when
    the pattern is not a plain list of words. Used only to skip patterns that cannot match; zero-width
    parts (lookarounds, \\b) are dropped, which keeps the test a necessary condition."""
    if pattern in _LIT_CACHE:
        return _LIT_CACHE[pattern]
    s = pattern[4:] if pattern.startswith("(?i)") else pattern
    s = _LOOKAROUND.sub("", s).replace("\\b", "")
    if s.startswith("(?:") and s.endswith(")"):
        s = s[3:-1]
    elif s.startswith("(") and s.endswith(")") and not s.startswith("(?"):
        s = s[1:-1]
    out: Optional[tuple[str, ...]] = None
    alts = []
    for alt in s.split("|"):
        word, i, ok = [], 0, bool(alt)
        while i < len(alt) and ok:
            ch = alt[i]
            if ch == "\\" and i + 1 < len(alt) and not alt[i + 1].isalnum():
                word.append(alt[i + 1])
                i += 2
                continue
            if ch.isalnum() or ch in " _'&-":
                word.append(ch)
                i += 1
                continue
            ok = False
        if not ok:
            break
        alts.append("".join(word).casefold())
    else:
        out = tuple(alts) if alts and all(alts) else None
    _LIT_CACHE[pattern] = out
    return out


def load_lists() -> tuple[list, list, str, int]:
    """Return (deny, allow_re, note, bad_patterns).  deny is [(index, compiled)]."""
    env_deny = os.environ.get("PORTABLE_PATHS_DENYLIST")
    deny_path = Path(env_deny) if env_deny else DEFAULT_DENYLIST
    ws_note = (f"workspace-internal class: {len(WORKSPACE_RULES)} local rules"
               if WORKSPACE_RULES else "workspace-internal class SKIPPED: no local config") + "; "
    if deny_path is None or not deny_path.is_file():
        where = deny_path.as_posix() if deny_path is not None else "(none configured)"
        return [], [], ws_note + f"private-name class SKIPPED: no denylist file at {where}", 0
    env_allow = os.environ.get("PORTABLE_PATHS_ALLOWLIST")
    allow_path = (Path(env_allow) if env_allow
                  else DEFAULT_ALLOWLIST or deny_path.with_name("allowlist.txt"))
    bad = 0
    deny: list = []
    for i, pat in enumerate(_read_patterns(deny_path)):
        try:
            deny.append((i, re.compile(pat)))
        except re.error:
            bad += 1
    allow_re = []
    if allow_path.is_file():
        for pat in _read_patterns(allow_path):
            try:
                allow_re.append(re.compile(pat))
            except re.error:
                bad += 1
    src = "environment override" if env_deny else "local config"
    return deny, allow_re, ws_note + f"private-name class ACTIVE: {len(deny)} patterns ({src})", bad


def _today() -> _dt.date:
    forced = os.environ.get("PORTABLE_PATHS_TODAY")
    return _dt.date.fromisoformat(forced) if forced else _dt.date.today()


def load_allow_file(raw: Optional[bytes], visibility: str) -> tuple[list[AllowEntry], list[dict]]:
    """Parse .portable-paths-allow.  Return (usable entries, meta findings)."""
    if raw is None:
        return [], []
    meta: list[dict] = []
    sev_expired = FAIL if visibility == "public" else WARN

    def note(rule: str, sev: str, what: str) -> None:
        meta.append({"path": ALLOW_FILE, "line": 0, "class": "exemption", "severity": sev, "rule": rule,
                     "excerpt_hash": hashlib.sha256(what.encode()).hexdigest()[:16], "detail": what})

    try:
        data = tomllib.loads(raw.decode("utf-8", errors="replace"))
    except tomllib.TOMLDecodeError as exc:
        note("EX-PARSE", WARN, f"cannot parse {ALLOW_FILE}: {exc}")
        return [], meta
    entries: list[AllowEntry] = []
    for n, e in enumerate(data.get("allow", []), 1):
        missing = [k for k in ("path", "reason", "owner", "review_by") if not str(e.get(k, "")).strip()]
        if missing:
            note("EX-INCOMPLETE", WARN, f"allow entry {n} is missing {', '.join(missing)}; it does not apply")
            continue
        rb = e["review_by"]
        try:
            due = rb if isinstance(rb, _dt.date) else _dt.date.fromisoformat(str(rb))
        except ValueError:
            note("EX-INCOMPLETE", WARN, f"allow entry {n} has an unreadable review_by; it does not apply")
            continue
        if due < _today():
            note("EX-EXPIRED", sev_expired, f"allow entry {n} expired on {due.isoformat()}; it does not apply")
            continue
        pat = None
        if str(e.get("pattern", "")).strip():
            try:
                pat = re.compile(e["pattern"])
            except re.error:
                note("EX-INCOMPLETE", WARN, f"allow entry {n} has an invalid pattern; it does not apply")
                continue
        entries.append(AllowEntry(str(e["path"]), pat, e.get("class")))
    return entries, meta


# ----------------------------------------------------------------------------------------
# Scanning one text
# ----------------------------------------------------------------------------------------
def redact(text: str) -> str:
    """Replace the user-name segment of home-style paths with <user>."""
    return re.sub(r"(?i)([\\/](?:Users|home)[\\/])[^/\\\s]+", r"\1<user>", text)


def is_generated(path: str, text: str) -> bool:
    base = path.rsplit("/", 1)[-1].lower()
    if any(fnmatch.fnmatchcase(base, g) for g in GENERATED_GLOBS):
        return True
    return base.endswith(".ipynb") and '"output_type"' in text


def _route(cls: str, path: str, rule: str) -> Optional[str]:
    if cls == GS:
        return "untrack-generated"
    if cls == TP:
        return "third-party-fallback-ok"
    if cls == PN:
        return "private-name-rewrite"
    if cls == PH:
        return None
    suffix = "." + path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
    if suffix in CODE_SUFFIXES:
        return "paths-module"
    if suffix in DOC_SUFFIXES:
        return "doc-placeholder"
    return "relative-at-generation"


def severity_for(cls: str, visibility: str) -> str:
    if cls in (TP, PH):
        return ALLOWED
    return FAIL if visibility == "public" else WARN


def _self_exempt_lines(text: str) -> list[tuple[int, int]]:
    ranges, start = [], None
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if s == "# SELF-EXEMPTION-BEGIN":
            start = n
        elif s == "# SELF-EXEMPTION-END" and start is not None:
            ranges.append((start, n))
            start = None
    return ranges


def _disjoint_accept(cands: list[tuple], key_pri: bool = True) -> list[tuple]:
    """Accept candidates (start, end, pri, rule, cls) that do not overlap a better one."""
    cands = sorted(cands, key=lambda c: (c[2], c[0], -(c[1] - c[0])))
    starts: list[int] = []
    ends: list[int] = []
    out: list[tuple] = []
    for c in cands:
        i = bisect.bisect_left(starts, c[1])  # last accepted with start < c.end is i-1
        if i > 0 and ends[i - 1] > c[0]:
            continue
        j = bisect.bisect_left(starts, c[0])
        starts.insert(j, c[0])
        ends.insert(j, c[1])
        out.append(c)
    return out


def scan_text(text: str, path: str, ctx: Ctx, stats: Stats) -> list[dict]:
    """Return finding dicts (without ref) for one file's text."""
    cands: list[tuple] = []
    for rid, cls, rx in RULES:
        for m in rx.finditer(text):
            cands.append((m.start(), m.end(), PRIORITY[cls], rid, cls))
    pn_cands = []
    folded = text.casefold() if ctx.deny else ""
    for idx, rx in ctx.deny:
        lits = required_literals(rx.pattern)
        if lits is not None and not any(w in folded for w in lits):
            continue
        for m in rx.finditer(text):
            if m.end() > m.start() and _norm(m.group(0)) not in ctx.own_words:
                pn_cands.append((m.start(), m.end(), PRIORITY[PN], f"PN-{idx}", PN))
    if pn_cands and ctx.allow_re:
        spans = [(m.start(), m.end()) for rx in ctx.allow_re for m in rx.finditer(text)]
        pn_cands = [c for c in pn_cands if not any(s <= c[0] and e >= c[1] for s, e in spans)]
    cands.extend(pn_cands)
    if not cands and not any(rx.search(text) for _, rx in PLACEHOLDER_RULES):
        return []
    accepted = _disjoint_accept(cands)
    ph: list[tuple] = []
    for rid, rx in PLACEHOLDER_RULES:
        for m in rx.finditer(text):
            ph.append((m.start(), m.end(), 0, rid, PH))
    ph = _disjoint_accept(ph)
    ph_starts = [p[0] for p in ph]
    kept = []
    for c in accepted:  # a private match that begins inside a placeholder is that placeholder
        i = bisect.bisect_right(ph_starts, c[0])
        if i > 0 and ph[i - 1][1] > c[0]:
            continue
        kept.append(c)
    kept_iv = sorted((c[0], c[1]) for c in kept)
    kstarts = [k[0] for k in kept_iv]
    for p in ph:
        i = bisect.bisect_left(kstarts, p[1])
        if i > 0 and kept_iv[i - 1][1] > p[0]:
            continue
        kept.append(p)
    kept.sort()

    self_ranges: list[tuple[int, int]] = []
    if ctx.exemptions and ctx.self_prefix is not None and path == ctx.self_prefix + "scripts/scan_paths.py":
        self_ranges = _self_exempt_lines(text)
    has_env = bool(ENV_LOOKUP.search(text))
    base = path.rsplit("/", 1)[-1].lower()
    in_image = base in ("dockerfile", "containerfile") or base.endswith(".dockerfile")  # paths inside the image
    generated = is_generated(path, text)
    out: list[dict] = []
    nl = [i for i, ch in enumerate(text) if ch == "\n"] if kept else []  # line lookup by bisect, not recount
    for start, end, _pri, rid, cls in kept:
        line = bisect.bisect_left(nl, start) + 1
        if any(a <= line <= b for a, b in self_ranges):
            stats.self_exempt_lines += 1
            continue
        ls = text.rfind("\n", 0, start) + 1
        le = text.find("\n", start)
        line_text = text[ls:le if le != -1 else len(text)]
        if cls == TP and line_text.startswith("#!"):
            continue
        matched = text[start:end][:160]
        if ctx.exemptions and cls != PH:
            if INLINE_MARK in line_text or (
                    # an exemption's own path and pattern lines name the file and the public term it exempts
                    # (RPP-10 pilots, RPP-11 backlog); reason and owner text gets no such pass
                    path == ALLOW_FILE and cls == PN and line_text.lstrip().startswith(("pattern", "path"))) or any(
                    (fnmatch.fnmatchcase(path, e.path)) and (e.cls in (None, cls))
                    and (e.pattern is None or e.pattern.search(line_text)) for e in ctx.entries):
                stats.exempted += 1
                continue
        final_cls, final_rid = cls, rid
        if cls == TP:
            if has_env or in_image:
                sev = ALLOWED
            else:
                final_cls, final_rid, sev = PA, "TP-NOFALLBACK", WARN
        elif cls in (PA, WI, PN) and generated:
            final_cls, sev = GS, severity_for(GS, ctx.visibility)
            stats.generated_files.add(path)
        else:
            sev = severity_for(cls, ctx.visibility)
        rec = {"repo": ctx.repo, "path": path, "line": line, "class": final_cls, "severity": sev,
               "rule": final_rid, "excerpt_hash": hashlib.sha256(matched.encode("utf-8", "replace")).hexdigest()[:16]}
        if cls != PN:
            rec["excerpt"] = redact(matched)[:EXCERPT_MAX]
        route = _route(final_cls, path, final_rid)
        if route and sev != ALLOWED:
            rec["route"] = route
        out.append(rec)
    return out


# ----------------------------------------------------------------------------------------
# Repository traversal
# ----------------------------------------------------------------------------------------
def is_repo_dir(d: Path) -> bool:
    return (d / ".git").exists() or ((d / "HEAD").is_file() and (d / "objects").is_dir())


def _norm(s: str) -> str:
    """Case-folded letters and digits only: 'Foo-Bar' and 'foobar' compare equal."""
    return re.sub(r"[^0-9a-z]+", "", s.casefold())


def own_name_words(name: str) -> frozenset:
    """A repository's own name is public inside that repository (Standard §1 private-name): its full name and
    each word of 4+ letters (split on - _ . and space), normalized."""
    words = {name} | {w for w in re.split(r"[-_. ]+", name) if len(w) >= 4}
    return frozenset(_norm(w) for w in words if _norm(w))


def drop_self_name(deny: list, name: str) -> tuple[list, int]:
    """Count the deny patterns that match the repository's own name. The patterns stay in force: a match is
    skipped only when the matched text itself is one of the own-name words (scan_text), so a pattern that also
    lists other names still finds them (fixed RPP-11: dropping the whole pattern hid the other names)."""
    words = own_name_words(name)
    hit = sum(1 for _i, rx in deny if any(rx.search(w) for w in words))
    return deny, hit


def repo_name(d: Path) -> str:
    n = d.name
    return n[:-4] if n.endswith(".git") else n


def skip_reason(path: str) -> Optional[str]:
    """None when the path should be opened; else 'vendored:<dir>' or 'suffix'."""
    parts = path.split("/")
    for p in parts[:-1]:
        if p in VENDORED_DIRS:
            return "vendored:" + p
    base = parts[-1].lower()
    if base in TEXT_NAMES:
        return None
    dot = base.rfind(".")
    if dot != -1 and base[dot:] in TEXT_SUFFIXES:
        return None
    if dot != -1 and base[dot:] in BINARY_SUFFIXES:
        return "suffix"
    return "sniff"


def sniff_text(data: bytes) -> bool:
    """True when the first 8 KB has no NUL byte and is valid UTF-8 (a cut final character is allowed)."""
    head = data[:8192]
    if b"\0" in head:
        return False
    try:
        head.decode("utf-8")
    except UnicodeDecodeError as exc:
        return len(head) == 8192 and exc.start >= 8188
    return True


def decode(data: bytes) -> Optional[str]:
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def list_head(g: Git) -> Optional[list[tuple[str, str, str, int]]]:
    """[(mode, type, sha, size, path)] for HEAD, or None when HEAD does not resolve."""
    raw = g.ok("ls-tree", "-r", "-z", "--long", "HEAD")
    if raw is None:
        return None
    rows = []
    for rec in raw.split(b"\0"):
        if not rec:
            continue
        meta, _, p = rec.decode("utf-8", "replace").partition("\t")
        mode, typ, sha, size = meta.split()
        rows.append((mode, typ, sha, int(size) if size.isdigit() else 0, p))
    return rows


def find_self_prefix(rows: list, cat: CatFile) -> Optional[str]:
    """Return the folder prefix of this skill inside the repo when the repo IS the skill, else None."""
    for mode, typ, sha, _size, p in rows:
        if p == "SKILL.md" or p.endswith("/repo-portability/SKILL.md"):
            data = cat.get(sha) or b""
            if re.search(rb"(?m)^name:\s*repo-portability\s*$", data):
                return p[: -len("SKILL.md")]
    return None


BATCH_CHARS = 400_000_000  # large enough that several big files reach the workers together
_WORKER_CTX: Optional[Ctx] = None
_POOLS: dict = {}


def _worker_init(ctx: Ctx) -> None:
    global _WORKER_CTX
    _WORKER_CTX = ctx


def _worker_scan(item: tuple[str, str]) -> tuple[list[dict], int, int, set]:
    text, path = item
    st = Stats()
    found = scan_text(text, path, _WORKER_CTX, st)
    return found, st.exempted, st.self_exempt_lines, st.generated_files


def scan_batch(items: list[tuple[str, str]], ctx: Ctx, stats: Stats) -> list[list[dict]]:
    """scan_text over (text, path) pairs, in order; with ctx.jobs > 1 the work is spread over worker
    processes and the results are merged back in the original order."""
    if not items:
        return []
    if ctx.jobs <= 1 or len(items) < 8:
        return [scan_text(text, path, ctx, stats) for text, path in items]
    from concurrent.futures import ProcessPoolExecutor
    if _POOLS.get("ctx") is not ctx:  # one pool per repository scan; ctx is fixed before the first batch
        if _POOLS.get("pool") is not None:
            _POOLS["pool"].shutdown()
        _POOLS["ctx"] = ctx
        _POOLS["pool"] = ProcessPoolExecutor(max_workers=ctx.jobs, initializer=_worker_init, initargs=(ctx,))
    pool = _POOLS["pool"]
    out = []
    for found, exempted, self_lines, generated in pool.map(_worker_scan, items, chunksize=4):
        stats.exempted += exempted
        stats.self_exempt_lines += self_lines
        stats.generated_files |= generated
        out.append(found)
    return out


def scan_head(g: Git, ctx: Ctx, stats: Stats, emit: Callable[[dict], None], visibility: str) -> Optional[list[dict]]:
    rows = list_head(g)
    if rows is None:
        return None
    cat = CatFile(g.repo)
    findings: list[dict] = []
    pending: list[tuple[str, str]] = []
    pending_bytes = 0
    vend_paths: set = set()

    def flush() -> None:
        nonlocal pending_bytes
        for found in scan_batch(pending, ctx, stats):
            for f in found:
                if f["path"] in vend_paths and f["class"] != PN:
                    continue
                f["ref"] = "HEAD"
                findings.append(f)
                emit(f)
        pending.clear()
        pending_bytes = 0

    try:
        if ctx.exemptions:
            ctx.self_prefix = find_self_prefix(rows, cat)
            raw = None
            for mode, typ, sha, _s, p in rows:
                if p == ALLOW_FILE:
                    raw = cat.get(sha)
            ctx.entries, meta = load_allow_file(raw, visibility)
            for m in meta:
                m.update({"repo": ctx.repo, "ref": "HEAD"})
                findings.append(m)
                emit(m)
        for mode, typ, sha, size, p in rows:
            if typ != "blob" or mode == "120000":
                stats.skipped_other += 1
                continue
            reason = skip_reason(p)
            sniff = reason == "sniff"
            if sniff:
                reason = None
            vendored = bool(reason) and reason != "suffix"
            if reason:
                if reason == "suffix":
                    stats.skipped_suffix += 1
                    continue
                stats.skipped_vendored[reason.split(":", 1)[1]] += 1
                if not ctx.deny:
                    continue
            if ctx.exemptions and ctx.self_prefix is not None and p.startswith(ctx.self_prefix + "tests/fixtures/"):
                stats.self_exempt_files += 1
                continue
            if size > ctx.max_bytes:
                stats.skipped_large += 1
                continue
            data = cat.get(sha)
            text = decode(data) if data is not None and (not sniff or sniff_text(data)) else None
            if text is None:
                stats.skipped_binary += 1
                continue
            if vendored:
                vend_paths.add(p)
                stats.vendored_name_files += 1
            stats.files_scanned += 1
            pending.append((text, p))
            pending_bytes += len(text)
            if pending_bytes >= BATCH_CHARS:
                flush()
        flush()
    finally:
        cat.close()
    return findings


def scan_history(g: Git, ctx: Ctx, stats: Stats, emit: Callable[[dict], None],
                 head_findings: list[dict]) -> list[dict]:
    refs = g.ok("for-each-ref", "--format=%(refname)") or b""
    stats.refs_scanned = len([r for r in refs.splitlines() if r.strip()])
    listing = g.ok("rev-list", "--all", "--objects") or b""
    objs: dict[str, str] = {}
    for line in listing.decode("utf-8", "replace").splitlines():
        sha, _, p = line.partition(" ")
        if p and sha not in objs:
            objs[sha] = p
    if not objs:
        return []
    chk = g.run("cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)",
                input=("\n".join(objs) + "\n").encode())
    head_keys = {(f["path"], f["class"], f.get("excerpt_hash")) for f in head_findings}
    head_pc = {(f["path"], f["class"]) for f in head_findings}
    seen: set = set()
    cat = CatFile(g.repo)
    out: list[dict] = []
    pending: list[tuple[str, str]] = []
    pending_bytes = 0
    vend_paths: set = set()

    def flush() -> None:
        nonlocal pending_bytes
        for found in scan_batch(pending, ctx, stats):
            for f in found:
                if f["path"] in vend_paths and f["class"] != PN:
                    continue
                key = (f["path"], f["class"], f.get("excerpt_hash"))
                if key in head_keys or key in seen:
                    continue
                seen.add(key)
                f["ref"] = "history"
                f["at_head"] = (f["path"], f["class"]) in head_pc
                out.append(f)
                emit(f)
        pending.clear()
        pending_bytes = 0

    try:
        for line in chk.stdout.decode("utf-8", "replace").splitlines():
            parts = line.split()
            if len(parts) != 3 or parts[1] != "blob":
                continue
            sha, _t, size = parts[0], parts[1], int(parts[2])
            p = objs[sha]
            reason = skip_reason(p)
            sniff = reason == "sniff"
            if sniff:
                reason = None
            vendored = bool(reason) and reason != "suffix"
            if reason:
                if reason == "suffix":
                    stats.skipped_suffix += 1
                    continue
                stats.skipped_vendored[reason.split(":", 1)[1]] += 1
                if not ctx.deny:
                    continue
            if ctx.exemptions and ctx.self_prefix is not None and p.startswith(ctx.self_prefix + "tests/fixtures/"):
                stats.self_exempt_files += 1
                continue
            if size > ctx.max_bytes:
                stats.skipped_large += 1
                continue
            data = cat.get(sha)
            text = decode(data) if data is not None and (not sniff or sniff_text(data)) else None
            if text is None:
                stats.skipped_binary += 1
                continue
            if vendored:
                vend_paths.add(p)
                stats.vendored_name_files += 1
            stats.blobs_scanned += 1
            pending.append((text, p))
            pending_bytes += len(text)
            if pending_bytes >= BATCH_CHARS:
                flush()
        flush()
    finally:
        cat.close()
    return out


# ----------------------------------------------------------------------------------------
# One repository, end to end
# ----------------------------------------------------------------------------------------
CSV_COLUMNS = ["repo", "status", "head_fail", "head_warn", "head_allowed", "history_only_fail",
               "history_only_warn", "refs_scanned", "files_scanned", "blobs_scanned", "skipped_large",
               "skipped_binary", "generated_state_files"]


def scan_repo(repo: Path, name: str, visibility: str, do_history: bool, args: argparse.Namespace,
              emit_json: Callable[[dict], None]) -> tuple[dict, list[dict], Stats]:
    """Scan one repository; return (csv row, findings, stats)."""
    deny, allow_re, note, bad = load_lists()
    deny, dropped = drop_self_name(deny, name)
    if dropped:
        note += f"; {dropped} pattern(s) match the repository's own name: applied except to that name"
    ctx = Ctx(repo=name, visibility=visibility, deny=deny, allow_re=allow_re, own_words=own_name_words(name),
              exemptions=not args.no_exemptions, max_bytes=args.max_bytes,
              jobs=max(1, getattr(args, "jobs", 1) or 1))
    stats = Stats()
    g = Git(repo)
    row = {c: 0 for c in CSV_COLUMNS}
    row.update(repo=name, status="ok")

    def emit(f: dict) -> None:
        if f["severity"] == ALLOWED and not args.emit_allowed:
            return
        emit_json(f)

    head = scan_head(g, ctx, stats, emit, visibility)
    if head is None:
        row["status"] = "empty: HEAD does not resolve"
        return row, [], stats
    hist: list[dict] = []
    if do_history:
        hist = scan_history(g, ctx, stats, emit, head)
    if not do_history:
        stats.refs_scanned = 1
    row["head_fail"] = sum(f["severity"] == FAIL for f in head)
    row["head_warn"] = sum(f["severity"] == WARN for f in head)
    row["head_allowed"] = sum(f["severity"] == ALLOWED for f in head) + stats.exempted
    row["history_only_fail"] = sum(f["severity"] == FAIL and not f["at_head"] for f in hist)
    row["history_only_warn"] = sum(f["severity"] == WARN and not f["at_head"] for f in hist)
    row.update(refs_scanned=stats.refs_scanned, files_scanned=stats.files_scanned, blobs_scanned=stats.blobs_scanned,
               skipped_large=stats.skipped_large, skipped_binary=stats.skipped_binary,
               generated_state_files=len(stats.generated_files))
    row["_note"] = note
    row["_bad_patterns"] = bad
    return row, head + hist, stats


def coverage_lines(args: argparse.Namespace, note: str, bad: int, stats: Stats) -> list[str]:
    vend = ", ".join(f"{k}={v}" for k, v in sorted(stats.skipped_vendored.items())) or "none met"
    lines = [
        f"coverage: {len(TEXT_SUFFIXES)} text suffixes + {len(TEXT_NAMES)} file names are opened "
        f"(suffixes: {SUFFIXES_NOTE}); any other suffix except {len(BINARY_SUFFIXES)} binary formats is opened when "
        f"its first 8 KB is NUL-free UTF-8",
        f"coverage: size cap {args.max_bytes} bytes (skipped large {stats.skipped_large}); binary skipped "
        f"{stats.skipped_binary}; binary-format suffixes skipped {stats.skipped_suffix}; symlinks/submodules {stats.skipped_other}",
        f"coverage: vendored folders ({', '.join(sorted(VENDORED_DIRS))}) skip the path classes; files there: {vend}; "
        f"opened for private names: {stats.vendored_name_files}",
        f"coverage: {note}" + (f"; {bad} invalid list patterns ignored" if bad else ""),
        f"coverage: exemptions {'OFF (negative control)' if args.no_exemptions else 'on'}; "
        f"exempted matches {stats.exempted}; self-exempt files {stats.self_exempt_files}, lines {stats.self_exempt_lines}",
        "coverage: not scanned: commit messages, tag text, ref names, binary files",
    ]
    return lines


# ----------------------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Portable Paths checker (see module docstring).")
    ap.add_argument("--head", nargs="?", const=True, metavar="REPO", help="scan tracked files at HEAD")
    ap.add_argument("--history", nargs="?", const=True, metavar="REPO", help="scan every blob reachable from every ref")
    ap.add_argument("--fleet", metavar="DIR", help="scan every repo or bare mirror directly under DIR")
    ap.add_argument("--visibility", choices=["public", "private"], default="public")
    ap.add_argument("--visibility-map", metavar="JSON", help="fleet: name -> public/private")
    ap.add_argument("--json-out", metavar="FILE", help="one JSON line per finding")
    ap.add_argument("--csv-out", metavar="FILE", help="one summary row per repository")
    ap.add_argument("--resume", action="store_true", help="fleet: skip repos already in --csv-out")
    ap.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    ap.add_argument("--jobs", type=int, default=1,
                    help="worker processes for the text checks (output order and content do not change)")
    ap.add_argument("--no-exemptions", action="store_true", help="ignore every exemption (negative control)")
    ap.add_argument("--emit-allowed", action="store_true", help="also write ALLOWED findings to --json-out")
    ap.add_argument("--show", type=int, default=25, help="findings to print per repository (default 25)")
    ap.add_argument("--where", action="store_true", help="print the standard and default denylist locations")
    return ap


def _print_report(row: dict, findings: list[dict], stats: Stats, args: argparse.Namespace,
                  visibility: str, modes: str) -> None:
    print(f"repo-portability scan: {row['repo']}  visibility={visibility}  modes={modes}")
    by = Counter((f["class"], f["severity"]) for f in findings)
    for (cls, sev), n in sorted(by.items()):
        print(f"  {sev:<7} {cls:<20} {n}")
    shown = [f for f in findings if f["severity"] != ALLOWED][: args.show]
    for f in shown:
        print(f"  {f['severity']} {f['ref']}:{f['path']}:{f['line']} [{f['class']}] {f['rule']}")
    if len([f for f in findings if f["severity"] != ALLOWED]) > len(shown):
        print(f"  ... {len([f for f in findings if f['severity'] != ALLOWED]) - len(shown)} more (see --json-out)")
    for ln in coverage_lines(args, row.get("_note", ""), row.get("_bad_patterns", 0), stats):
        print(ln)
    print("SUMMARY " + " ".join(f"{k}={row[k]}" for k in CSV_COLUMNS))


def _exit_code(rows: list[dict], with_head: bool) -> int:
    for r in rows:
        if r["head_fail"] > 0 or (not with_head and r["history_only_fail"] > 0):
            return 1
    return 0


def main(argv: Optional[Iterable[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.where:
        show = lambda p: p.as_posix() if p is not None else "(none)"
        print(f"local config: {show(LOCAL_CONFIG_PATH)} (override with PORTABLE_PATHS_CONFIG)")
        print(f"standard: {show(STANDARD_PATH)}")
        print(f"default denylist: {show(DEFAULT_DENYLIST)} "
              "(override with PORTABLE_PATHS_DENYLIST / PORTABLE_PATHS_ALLOWLIST)")
        print(f"workspace rules: {len(WORKSPACE_RULES)}")
        print(f"skill folder: {Path(__file__).resolve().parent.parent.as_posix()}")
        return 0

    json_fh = None
    seen_repos: set[str] = set()
    if args.csv_out and args.resume and Path(args.csv_out).is_file():
        with open(args.csv_out, newline="", encoding="utf-8") as fh:
            seen_repos = {r["repo"] for r in csv.DictReader(fh)}
    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        json_fh = open(args.json_out, "a" if args.resume else "w", encoding="utf-8")

    def emit_json(f: dict) -> None:
        if json_fh:
            json_fh.write(json.dumps(f, sort_keys=True) + "\n")
            json_fh.flush()

    if args.csv_out and not args.resume and Path(args.csv_out).is_file():
        Path(args.csv_out).unlink()

    def write_row(row: dict) -> None:
        if not args.csv_out:
            return
        Path(args.csv_out).parent.mkdir(parents=True, exist_ok=True)
        fresh = not Path(args.csv_out).is_file()
        with open(args.csv_out, "a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=CSV_COLUMNS, extrasaction="ignore")
            if fresh:
                w.writeheader()
            w.writerow(row)

    try:
        if args.fleet:
            vmap = json.loads(Path(args.visibility_map).read_text(encoding="utf-8")) if args.visibility_map else {}
            root = Path(args.fleet)
            repos = sorted(d for d in root.iterdir() if d.is_dir() and is_repo_dir(d))
            rows = []
            for d in repos:
                name = repo_name(d)
                if name in seen_repos:
                    continue
                vis = vmap.get(name, args.visibility)
                try:
                    row, findings, stats = scan_repo(d, name, vis, bool(args.history), args, emit_json)
                except Exception as exc:  # noqa: BLE001 - one bad repo must not stop the fleet
                    row = {c: 0 for c in CSV_COLUMNS}
                    row.update(repo=name, status=f"error: {type(exc).__name__}: {exc}"[:200].replace(",", ";"))
                    import traceback
                    traceback.print_exc(file=sys.stderr)
                    findings, stats = [], Stats()
                write_row(row)
                rows.append(row)
                print(f"{name}: status={row['status']} head_fail={row['head_fail']} head_warn={row['head_warn']} "
                      f"history_only_fail={row['history_only_fail']}")
            print(f"fleet: {len(rows)} repositories scanned, {len(seen_repos)} skipped by --resume; "
                  f"visibility default {args.visibility} for repos missing from the map")
            note = load_lists()
            print(f"coverage: private-name: {note[2]}; suffix/size/vendored coverage as in single mode "
                  f"(size cap {args.max_bytes}, vendored {', '.join(sorted(VENDORED_DIRS))})")
            return _exit_code(rows, True)

        target = args.head if isinstance(args.head, str) else None
        h2 = args.history if isinstance(args.history, str) else None
        if target and h2 and Path(target).resolve() != Path(h2).resolve():
            print("error: --head and --history name different repositories", file=sys.stderr)
            return 2
        repo = target or h2
        if not repo or not (args.head or args.history):
            print("error: give --head <repo>, --history <repo> or --fleet <dir>", file=sys.stderr)
            return 2
        repo_path = Path(repo)
        if not is_repo_dir(repo_path):
            print(f"error: {repo_path.as_posix()} is not a git repository", file=sys.stderr)
            return 2
        name = repo_name(repo_path.resolve())
        row, findings, stats = scan_repo(repo_path, name, args.visibility, bool(args.history), args, emit_json)
        shown = findings if args.head else [f for f in findings if f["ref"] == "history"]
        modes = "+".join(m for m, on in (("head", args.head), ("history", args.history)) if on)
        _print_report(row, shown, stats, args, args.visibility, modes)
        write_row(row)
        return _exit_code([row], bool(args.head))
    finally:
        if json_fh:
            json_fh.close()


if __name__ == "__main__":
    sys.exit(main())
