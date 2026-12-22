#!/usr/bin/env python3
"""Propose path fixes as a dry-run unified diff.  Never edits the repository.

Usage:
    suggest_fixes.py <repo_dir> --patch-out <patch_file> [--findings scan.jsonl]

Proposals (all marked TODO(portable-paths) so a human confirms each one):
  * .py files: a literal drive-path root, bare or wrapped in Path(...), becomes
    paths.DATA_ROOT / "<last two components>" (paths.OUTPUT_ROOT when the line talks about writing),
    plus an "import paths" line after the imports.  Copy templates/paths.py into the repository first.
  * .md/.txt/.rst files: drive paths and /Users/<name>, /home/<name> paths become placeholders
    (<data-dir>/..., ~/...).
  * .gitignore: one line per generated-state file (run logs, *_STATE.json, MANIFEST*.json, ...).
    Untracking needs `git rm --cached <path>`; the command is printed, never run.
Workspace-internal and private-name findings are listed as manual items (no safe automatic rewrite).

--patch-out must be outside the repository directory: the script refuses to write inside it, and it
opens no repository file for writing.  Apply the patch yourself with `git apply` on a branch.
COVERAGE: only tracked files in the working tree are read; only the shapes above are rewritten.
"""
from __future__ import annotations

import argparse
import ast
import difflib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scan_paths import VENDORED_DIRS, is_generated  # noqa: E402

PY_LITERAL = re.compile(r"""(?:Path\(\s*)?(?P<r>[rR]?)(?P<q>["'])(?P<val>[A-Za-z]:[\\/][^"']*)(?P=q)(?:\s*\))?""")
WRITEY = re.compile(r"(?i)out|write|save|to_csv|to_parquet|dump|export|result|report")
DOC_DRIVE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]{1,2}[A-Za-z0-9_.$@~-][^\s\"'`<>|,;)\]}]*")
DOC_HOME = re.compile(r"(?<![\w.])/(?:Users|home)/(?!someone\b|runner\b|you\b|<)[A-Za-z0-9_.-]+(/[^\s\"'`<>|,;)\]}]*)?")
TODO = "  # TODO(portable-paths): was a literal root; confirm the root and move it to paths.py"


def tracked_files(repo: Path) -> list[str]:
    r = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True)
    if r.returncode != 0:
        raise SystemExit(f"error: {repo.as_posix()} is not a git working tree")
    return [p for p in r.stdout.decode("utf-8", "replace").split("\0") if p]


def tail_of(value: str, keep: int = 2) -> str:
    parts = [p for p in re.split(r"[\\/]+", value)[1:] if p]
    return "/".join(parts[-keep:]) if parts else ""


def fix_py_line(line: str) -> tuple[str, bool]:
    """Rewrite drive-path literals on one line; return (new line, changed)."""
    if "portable-paths: allow" in line:
        return line, False
    root = "OUTPUT_ROOT" if WRITEY.search(line) else "DATA_ROOT"

    def sub(m: re.Match) -> str:
        t = tail_of(m.group("val"))
        return f'paths.{root} / "{t}"' if t else f"paths.{root}"

    new = PY_LITERAL.sub(sub, line.rstrip("\r\n"))
    if new == line.rstrip("\r\n"):
        return line, False
    eol = line[len(line.rstrip("\r\n")):]
    if "#" not in new:
        new += TODO
    return new + eol, True


def import_insert_index(lines: list[str]) -> Optional[int]:
    """0-based index at which to insert the import line, or None when the file cannot be parsed."""
    try:
        tree = ast.parse("".join(lines))
    except SyntaxError:
        return None
    last = 0
    for i, node in enumerate(tree.body):
        if i == 0 and isinstance(node, ast.Expr) and isinstance(getattr(node, "value", None), ast.Constant) \
                and isinstance(node.value.value, str):
            last = node.end_lineno or 0
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            last = node.end_lineno or last
    return last


def propose_py(text: str) -> Optional[str]:
    lines = text.splitlines(keepends=True)
    out, changed = [], False
    for ln in lines:
        new, ch = fix_py_line(ln)
        out.append(new)
        changed = changed or ch
    if not changed:
        return None
    if not any(re.match(r"\s*(import paths\b|from paths import)", l) for l in out):
        idx = import_insert_index(out)
        if idx is not None:
            eol = "\r\n" if out and out[0].endswith("\r\n") else "\n"
            out.insert(idx, "import paths  # TODO(portable-paths): copy templates/paths.py into the repository" + eol)
    return "".join(out)


def fix_doc_text(text: str) -> str:
    def drive(m: re.Match) -> str:
        t = tail_of(m.group(0))
        return f"<data-dir>/{t}" if t else "<data-dir>"

    def home(m: re.Match) -> str:
        rest = m.group(1) or ""
        return "~" + rest if rest else "~"

    return DOC_HOME.sub(home, DOC_DRIVE.sub(drive, text))


def make_diff(rel: str, old: str, new: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                        fromfile=f"a/{rel}", tofile=f"b/{rel}"))


def inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description="Dry-run path fixes as a unified diff.")
    ap.add_argument("repo")
    ap.add_argument("--patch-out", required=True)
    ap.add_argument("--findings", help="JSONL written by scan_paths.py --json-out (limits the files proposed)")
    args = ap.parse_args(argv)
    repo = Path(args.repo)
    patch = Path(args.patch_out)
    if inside(patch, repo):
        print("refused: --patch-out is inside the repository; this tool never writes in place. "
              "Choose a path outside the repository directory.", file=sys.stderr)
        return 2
    files = tracked_files(repo)
    wanted: Optional[set[str]] = None
    gen_from_findings: set[str] = set()
    manual: list[str] = []
    if args.findings:
        wanted = set()
        for line in Path(args.findings).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            f = json.loads(line)
            wanted.add(f["path"])
            if f["class"] == "generated-state":
                gen_from_findings.add(f["path"])
            if f["class"] in ("workspace-internal", "private-name"):
                manual.append(f"{f['path']}:{f['line']} [{f['class']}] {f['rule']}")
    chunks: list[str] = []
    gen_paths: set[str] = set(gen_from_findings)
    for rel in files:
        if any(p in VENDORED_DIRS for p in rel.split("/")[:-1]):
            continue
        fp = repo / rel
        if not fp.is_file() or fp.stat().st_size > 2_000_000:
            continue
        try:
            with open(fp, encoding="utf-8", newline="") as fh:
                text = fh.read()
        except (UnicodeDecodeError, OSError):
            continue
        if is_generated(rel, text):
            gen_paths.add(rel)
            continue
        if wanted is not None and rel not in wanted:
            continue
        suffix = fp.suffix.lower()
        new: Optional[str] = None
        if suffix == ".py":
            new = propose_py(text)
        elif suffix in (".md", ".txt", ".rst"):
            cand = fix_doc_text(text)
            new = cand if cand != text else None
        if new is not None:
            chunks.append(make_diff(rel, text, new))
    if gen_paths:
        gi = repo / ".gitignore"
        old = gi.read_text(encoding="utf-8", newline="") if gi.is_file() else ""
        have = {l.strip() for l in old.splitlines()}
        add = [f"/{p}" for p in sorted(gen_paths) if f"/{p}" not in have and p not in have]
        if add:
            base = old if (not old or old.endswith("\n")) else old + "\n"
            new_gi = base + "# generated files (portable-paths): keep out of version control\n" + "\n".join(add) + "\n"
            chunks.append(make_diff(".gitignore", old, new_gi))
    patch.parent.mkdir(parents=True, exist_ok=True)
    patch.write_text("".join(chunks), encoding="utf-8", newline="")
    print(f"wrote {patch.as_posix()}: {len(chunks)} file change(s), dry run; nothing in the repository was edited")
    if gen_paths:
        print("to untrack generated files after applying the patch, run from the repository root:")
        for p in sorted(gen_paths):
            print(f"  git rm --cached -- {p}")
    for m in manual[:50]:
        print(f"manual: {m}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
