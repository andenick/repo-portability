#!/usr/bin/env python3
"""Score the ten setup-surface items of the Portable Paths Standard (section 6) for a repository.

Usage:
    setup_surface.py <repo> [--visibility public|private] [--head-fail-map scan_fleet.csv] [--csv-out F]
    setup_surface.py --fleet <dir> --visibility-map map.json --head-fail-map scan_fleet.csv --csv-out F

Works on a working tree or a bare mirror: only the HEAD tree is read.  Each item is worth one
point; an item that does not apply is written "n/a" and still scores its point.  Columns:
repo, visibility, language, the ten fields, score_0_10, pass.  The script asserts that
score_0_10 equals the sum of the fields.

pass: public = head_fail 0 and score >= 8 and items 1, 3 and 6 earned; private = score >= 6.
head_fail comes from the fleet CSV of scan_paths.py (--head-fail-map); without it head_fail is
assumed 0 and the run says so.

COVERAGE: only files at HEAD are read; code files over 500 KB and vendored folders are
skipped; variable names are found by literal lookups (os.environ, os.getenv, Sys.getenv,
process.env) - a name built at run time is not seen.  Repositories with no code are held to
the README and the hard-coded-root item only; every other item is n/a.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scan_paths import CatFile, Git, is_repo_dir, list_head, repo_name, VENDORED_DIRS  # noqa: E402

FIELDS = ["readme_setup", "install_one_command", "env_example", "paths_module", "env_path_vars",
          "hardcoded_root_defaults", "check_setup", "data_manifest", "ci_path_check", "gitignore_env"]
MAX_CODE_BYTES = 500_000

LANG_SUFFIX = {".py": "python", ".r": "r", ".rmd": "r", ".qmd": "r", ".js": "javascript", ".mjs": "javascript",
               ".cjs": "javascript", ".ts": "javascript", ".tsx": "javascript", ".jsx": "javascript",
               ".rs": "rust", ".go": "go", ".jl": "julia", ".do": "stata", ".ado": "stata",
               ".sh": "shell", ".ps1": "shell", ".bat": "shell"}
DEP_FILES = {
    "python": {"requirements.txt", "pyproject.toml", "environment.yml", "environment.yaml", "pipfile",
               "setup.py", "setup.cfg", "uv.lock", "pixi.toml", "poetry.lock"},
    "r": {"renv.lock", "description"},
    "javascript": {"package.json"},
    "rust": {"cargo.toml"},
    "go": {"go.mod"},
    "julia": {"project.toml"},
}
SYSTEM_VARS = {"HOME", "PATH", "USER", "USERNAME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP",
               "TMPDIR", "CI", "SHELL", "TERM", "LANG", "NODE_ENV", "PWD", "DEBUG", "VIRTUAL_ENV", "PYTHONPATH",
               "PYTHONIOENCODING", "COMSPEC", "OS", "HOSTNAME", "LOGNAME", "EDITOR", "R_HOME", "R_LIBS_USER",
               "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "PROGRAMFILES", "SYSTEMROOT"}
ENV_PATTERNS = [
    re.compile(r"os\.environ(?:\.get)?\s*[\(\[]\s*[\"']([A-Za-z_][A-Za-z0-9_]*)[\"']"),
    re.compile(r"os\.getenv\s*\(\s*[\"']([A-Za-z_][A-Za-z0-9_]*)[\"']"),
    re.compile(r"Sys\.getenv\s*\(\s*[\"']([A-Za-z_][A-Za-z0-9_]*)[\"']"),
    re.compile(r"process\.env\.([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"process\.env\[\s*[\"']([A-Za-z_][A-Za-z0-9_]*)[\"']"),
]
IO_CALL = re.compile(r"\bopen\(|\bPath\(|read_csv|read\.csv|readRDS|read_parquet|to_csv|to_parquet|readFileSync|"
                     r"writeFileSync|\bos\.listdir|\bglob\(|\bread_excel|\bfread\(|\bwrite\.csv|\bsaveRDS")
ABS_LITERAL = re.compile(r"[\"'](?:[A-Za-z]:[\\/]|[\\/]Users[\\/]|[\\/]home[\\/](?!someone|runner|you)|[\\/]mnt[\\/][a-z][\\/])")
ROOTISH = re.compile(r"(?i)ROOT|_DIR|DIR\b|PATH|HOME|DATA|OUT|BASE|environ|getenv")
README_HEADING = re.compile(r"(?im)^#{1,6}\s*(?:\d+[.)]?\s*)?(setup|install|installation|getting started|quick ?start)\b")
README_RST = re.compile(r"(?im)^(setup|install|installation|getting started|quick ?start)\s*\n[=\-~]{3,}\s*$")


def read_tree(repo: Path) -> Optional[dict]:
    """Return {'paths': {path: sha}, 'blobs': {path: bytes}} for HEAD, or None when empty."""
    rows = list_head(Git(repo))
    if rows is None:
        return None
    paths = {p: sha for mode, typ, sha, size, p in rows if typ == "blob" and mode != "120000"}
    sizes = {p: size for mode, typ, sha, size, p in rows if typ == "blob"}
    return {"paths": paths, "sizes": sizes}


def _vendored(path: str) -> bool:
    return any(p in VENDORED_DIRS for p in path.split("/")[:-1])


def score_repo(repo: Path) -> dict:
    """Return the field values and metadata for one repository."""
    tree = read_tree(repo)
    if tree is None:
        raise ValueError("HEAD does not resolve")
    paths: dict = tree["paths"]
    sizes: dict = tree["sizes"]
    live = [p for p in paths if not _vendored(p)]
    lower = {p: p.lower() for p in live}
    base = {p: lower[p].rsplit("/", 1)[-1] for p in live}
    cat = CatFile(repo)
    try:
        def blob(p: str) -> str:
            data = cat.get(paths[p]) or b""
            return data.decode("utf-8", errors="replace")

        langs: Counter = Counter()
        code_files: list[str] = []
        for p in live:
            suf = "." + base[p].rsplit(".", 1)[-1] if "." in base[p] else ""
            lang = LANG_SUFFIX.get(suf)
            if lang:
                langs[lang] += 1
                code_files.append(p)
        no_code = not code_files
        language = langs.most_common(1)[0][0] if langs else "none"
        code_text = {p: blob(p) for p in code_files if sizes.get(p, 0) <= MAX_CODE_BYTES}

        # 1 readme_setup
        readmes = [p for p in live if "/" not in p and base[p].startswith("readme")]
        readme_ok = any(README_HEADING.search(blob(p)) or README_RST.search(blob(p)) for p in readmes)

        env_vars: set[str] = set()
        for text in code_text.values():
            for rx in ENV_PATTERNS:
                env_vars.update(rx.findall(text))
        env_vars -= SYSTEM_VARS
        env_vars = {v for v in env_vars if not v.startswith("GITHUB_")}
        touches_paths = any(IO_CALL.search(t) for t in code_text.values())

        f: dict = {k: "n/a" for k in FIELDS}
        f["readme_setup"] = int(readme_ok)

        if not no_code:
            # 2 install_one_command
            needed = [l for l in langs if l in DEP_FILES]
            if needed:
                have = {base[p] for p in live}

                def has_dep(lang: str) -> bool:
                    if have & DEP_FILES[lang]:
                        return True
                    return lang == "python" and any(b.startswith("requirements") and b.endswith(".txt") for b in have)

                f["install_one_command"] = int(all(has_dep(l) for l in needed))
            # 3 env_example
            example = [p for p in live if base[p] in (".env.example", "env.example", ".env.sample", ".env.template")]
            if env_vars:
                listed: set[str] = set()
                for p in example:
                    listed.update(re.findall(r"(?m)^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", blob(p)))
                f["env_example"] = int(bool(example) and env_vars <= listed)
            else:
                listed = set()
                for p in example:
                    listed.update(re.findall(r"(?m)^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", blob(p)))
            # 4 paths_module / 5 env_path_vars
            if touches_paths or env_vars:
                has_module = any(b in ("paths.py", "paths.r", "paths.mjs", "paths.js", "paths.ts") for b in base.values())
                f["paths_module"] = int(has_module)
                rootish = [v for v in (env_vars | listed) if re.search(r"(_ROOT|_DIR)$", v)]
                f["env_path_vars"] = int(bool(rootish))
            # 7 check_setup
            f["check_setup"] = int(any(b in ("check_setup.py", "check_setup.r", "check_setup.mjs") for b in base.values()))
            # 8 data_manifest
            needs_data = any(re.search(r"DATA|INPUT|RAW|CORPUS", v) for v in (env_vars | listed))
            if needs_data:
                f["data_manifest"] = int(any(
                    b.startswith("manifest") and b.endswith((".csv", ".md")) or lower[p].startswith("data/manifest")
                    for p, b in base.items()))
            # 9 ci_path_check
            wf = [p for p in live if lower[p].startswith(".github/workflows/") and lower[p].endswith((".yml", ".yaml"))]
            f["ci_path_check"] = int(any(re.search(r"scan_paths|path-check|portable-paths|repo-portability", blob(p))
                                         for p in wf))
            # 10 gitignore_env
            gi = [p for p in live if p == ".gitignore"]
            ok = False
            for p in gi:
                for line in blob(p).splitlines():
                    s = line.strip()
                    if s in (".env", "/.env", ".env*", "*.env", ".env.*", "**/.env"):
                        ok = True
            f["gitignore_env"] = int(ok)

        # 6 hardcoded_root_defaults: point when NONE
        bad = False
        for text in code_text.values():
            for line in text.splitlines():
                if ABS_LITERAL.search(line) and ROOTISH.search(line):
                    bad = True
                    break
            if bad:
                break
        f["hardcoded_root_defaults"] = 0 if bad else 1
    finally:
        cat.close()
    return {"fields": f, "language": language}


def row_for(repo: Path, name: str, visibility: str, head_fail: int) -> dict:
    res = score_repo(repo)
    f = res["fields"]
    score = sum(1 for k in FIELDS if f[k] in (1, "n/a"))
    assert score == sum(1 if f[k] == "n/a" else int(f[k]) for k in FIELDS), "score is not the sum of the fields"
    earned = lambda k: f[k] in (1, "n/a")  # noqa: E731
    if visibility == "public":
        ok = head_fail == 0 and score >= 8 and earned("readme_setup") and earned("env_example") \
            and earned("hardcoded_root_defaults")
    else:
        ok = score >= 6
    row = {"repo": name, "visibility": visibility, "language": res["language"]}
    row.update(f)
    row["score_0_10"] = score
    row["pass"] = int(ok)
    return row


COLUMNS = ["repo", "visibility", "language", *FIELDS, "score_0_10", "pass"]


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description="Score the ten setup-surface items (standard section 6).")
    ap.add_argument("repo", nargs="?")
    ap.add_argument("--fleet")
    ap.add_argument("--visibility", choices=["public", "private"], default="public")
    ap.add_argument("--visibility-map")
    ap.add_argument("--head-fail-map", help="CSV written by scan_paths.py --fleet (columns repo, head_fail)")
    ap.add_argument("--csv-out")
    args = ap.parse_args(argv)
    vmap = json.loads(Path(args.visibility_map).read_text(encoding="utf-8")) if args.visibility_map else {}
    fails: dict[str, int] = {}
    if args.head_fail_map:
        with open(args.head_fail_map, newline="", encoding="utf-8") as fh:
            fails = {r["repo"]: int(r.get("head_fail") or 0) for r in csv.DictReader(fh)}
    else:
        print("note: no --head-fail-map; head_fail assumed 0, so pass reflects the score items only")
    if args.fleet:
        targets = sorted(d for d in Path(args.fleet).iterdir() if d.is_dir() and is_repo_dir(d))
    elif args.repo:
        targets = [Path(args.repo)]
    else:
        ap.error("give a repository or --fleet <dir>")
    rows = []
    for d in targets:
        name = repo_name(d.resolve())
        try:
            rows.append(row_for(d, name, vmap.get(name, args.visibility), fails.get(name, 0)))
        except Exception as exc:  # noqa: BLE001 - one bad repo must not stop a fleet
            print(f"{name}: error {type(exc).__name__}: {exc}", file=sys.stderr)
    if args.csv_out:
        Path(args.csv_out).parent.mkdir(parents=True, exist_ok=True)
        with open(args.csv_out, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=COLUMNS)
            w.writeheader()
            w.writerows(rows)
    for r in rows:
        print(f"{r['repo']}: language={r['language']} score={r['score_0_10']}/10 pass={r['pass']} "
              + " ".join(f"{k}={r[k]}" for k in FIELDS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
