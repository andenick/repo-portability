---
name: repo-portability
description: Check a git repository (working tree or bare mirror) for private file paths and private names, score its setup out of ten, propose fixes as a dry-run patch, and scaffold portable path handling. Use when asked whether a repo is safe to publish, to find drive letters, home folders, workspace paths or private terms in tracked files or in history, to score or improve a repo's clone-to-first-run setup, to scan a whole folder of repos, or to add a paths module, .env.example, setup check, pre-commit hook or CI path check. Implements the Portable Paths Standard; the scripts use only the Python standard library.
---

# repo-portability

Finds private paths and private names in a repository, scores how easy the repository is to set
up on someone else's machine, writes a dry-run patch for the mechanical fixes, and ships the
templates that make a new repository portable from the first commit. It reads and reports. It
never edits a repository, never pushes and never prints the private text it matches.

Run `python "${CLAUDE_SKILL_DIR}/scripts/scan_paths.py" --where` to print where the Portable Paths
Standard lives and where the default private-name list is read from. The standard is the
authority for the classes, severities, resolution contract, setup contract and pass line; this
skill implements it and restates none of it ([references/STANDARD_SUMMARY.md](references/STANDARD_SUMMARY.md)).

## What it checks

| Check | Script | What it reads |
|---|---|---|
| Six path classes: private-absolute, workspace-internal, private-name, third-party-default, placeholder, generated-state | `scan_paths.py` | tracked files at HEAD, or every blob reachable from every ref |
| Ten-item setup scorecard and the pass line | `setup_surface.py` | the HEAD tree only |
| Mechanical fixes as a patch | `suggest_fixes.py` | the working tree, optionally the scan's findings |
| Scaffolding | `templates/` | copied by hand into a repository |

Severity depends on visibility: a public repository FAILs where a private one only WARNs. Placeholders
and a vendor install path used only as a fallback after an environment lookup are ALLOWED. A vendor
path with no lookup in the same file is reported as private-absolute WARN.

## Commands

Run from anywhere. Use forward slashes. Set `PYTHONIOENCODING=utf-8` on Windows.

```
python -X utf8 "${CLAUDE_SKILL_DIR}/scripts/scan_paths.py" --head <repo> [--visibility public|private]
python -X utf8 "${CLAUDE_SKILL_DIR}/scripts/scan_paths.py" --head <repo> --history <repo> --json-out findings.jsonl
python -X utf8 "${CLAUDE_SKILL_DIR}/scripts/scan_paths.py" --fleet <dir> --history --visibility-map vis.json --json-out f.jsonl --csv-out f.csv [--resume]
python -X utf8 "${CLAUDE_SKILL_DIR}/scripts/setup_surface.py" <repo> --visibility public --head-fail-map f.csv --csv-out s.csv
python -X utf8 "${CLAUDE_SKILL_DIR}/scripts/setup_surface.py" --fleet <dir> --visibility-map vis.json --head-fail-map f.csv --csv-out s.csv
python -X utf8 "${CLAUDE_SKILL_DIR}/scripts/suggest_fixes.py" <repo> --patch-out <outside-the-repo>/fix.patch [--findings findings.jsonl]
```

Notes on `scan_paths.py`:

- `<repo>` may be a working tree or a bare mirror (`*.git`). HEAD scanning reads git objects, not the working files, so uncommitted edits are not seen.
- `--history` opens each reachable blob once, skips blobs over `--max-bytes` (default 2,000,000) and binary blobs, and reports the skipped counts. Findings already present at HEAD are not repeated; each history finding says whether the same path and class is still at HEAD (`at_head`).
- `--visibility-map` is a JSON object of repository name (directory name without `.git`) to `public` or `private`. A repository missing from the map gets `--visibility` (default `public`).
- `--resume` skips repositories already in `--csv-out`. JSON lines are written one finding at a time, so an interrupted fleet run keeps what it found.
- `--emit-allowed` also writes ALLOWED findings (placeholders, vendor fallbacks) to `--json-out`; they are always counted.
- Exit 1 when any FAIL is found at HEAD. History-only FAILs change the exit code only when `--history` is used without `--head`.

## Reading the results

Every finding carries `repo`, `ref` (`HEAD` or `history`), `path`, `line`, `class`, `severity`, `rule`,
`excerpt_hash` (16 hex of the matched text), and, for classes other than private-name, a short excerpt
with the user-name part replaced by `<user>`. Private-name hits carry the hash only. A `route` names the
fix: `untrack-generated`, `relative-at-generation`, `paths-module`, `doc-placeholder`,
`third-party-fallback-ok`, `private-name-rewrite`. Rewriting history is never a route; it is an owner decision.

The stdout report lists counts by class and severity, the first findings (`--show N`), and a
`coverage:` block. Read the coverage block before trusting a PASS: it states the suffixes opened, the
size cap, the vendored folders (`node_modules`, `vendor`, `site_libs`, `third_party`, `.venv`,
`dist`, `build`: path classes skipped, private names still read, since 2026-12-19), whether the private-name class was active, and what is not scanned (commit messages,
tag text, ref names, binary files). A PASS is a pass over the files that were opened.
A repository's own name, and each 4+-letter word of it, is not treated as a private name inside that
repository; the coverage line says how many list patterns were set aside for that reason.

The fleet CSV columns are `repo, status, head_fail, head_warn, head_allowed, history_only_fail,
history_only_warn, refs_scanned, files_scanned, blobs_scanned, skipped_large, skipped_binary,
generated_state_files`. The scorecard CSV has `repo, visibility, language`, the ten fields (`1`, `0` or
`n/a`; `n/a` scores its point), `score_0_10` and `pass`.

## Private names

The private-name class reads a denylist file and an allowlist file at run time. The default
locations come from the machine-local config below and are printed by `--where`. Override them with the environment variables
`PORTABLE_PATHS_DENYLIST` and `PORTABLE_PATHS_ALLOWLIST` (the allowlist defaults to `allowlist.txt`
beside the denylist). One Python regular expression per line; blank lines and lines starting with `#`
are ignored. If the denylist file does not exist, the class is skipped and every report says so.
Never copy a denylist line into a repository, a test or this skill.

## Local config

Everything that names one particular machine or workspace stays out of the scripts. It lives in a JSON
file that is never committed: `PORTABLE_PATHS_CONFIG`, else `portable-paths.local.json` in this skill's
folder, else `~/.config/portable-paths/config.json`. Keys: `denylist`, `allowlist` (optional),
`standard`, and `workspace_rules`, a list of `[rule id, regex]` pairs for the workspace-internal class
(folder layout names of your own workspace). Copy
[portable-paths.config.example.json](portable-paths.config.example.json). Without the file the checker
runs the generic path classes only (drive, home, UNC, `file:///` and percent-encoded paths), and the
coverage block says that the workspace-internal and private-name classes were skipped. This is how
the checker runs in CI on a public repository.

## Exemptions

Three tiers, narrowest first:

1. Inline: the comment `portable-paths: allow` on the line exempts that line only.
2. Recorded: a committed `.portable-paths-allow` at the repository root, one `[[allow]]` table per entry with `path` (glob), optional `pattern` (regex searched in the line), optional `class`, and required `reason`, `owner`, `review_by`. Copy [templates/portable-paths-allow.example](templates/portable-paths-allow.example). An entry missing a required field does not apply and is itself a WARN (`EX-INCOMPLETE`). An entry past `review_by` does not apply and is reported `EX-EXPIRED` (FAIL for public).
3. Bypass: none in the scanner. Callers that add one (a hook's skip variable) must record its use.

Exempted matches are counted in the report ("exempted matches N") so the reader can see the gate looked.

Self-exemption: the scanner has exactly one. When the scanned repository is this skill, the lines
between the `SELF-EXEMPTION-BEGIN` and `SELF-EXEMPTION-END` markers in `scan_paths.py` (its pattern
table) and the `tests/fixtures/` folder are not reported. `--no-exemptions`
removes every exemption, including that one, and is the negative-control run.

## Fixing

1. Scan with `--json-out`, read the `route` of each finding.
2. `suggest_fixes.py` writes a dry-run unified diff: `import paths` plus `paths.DATA_ROOT / "..."` for literal drive roots in Python, placeholders for paths in docs, `.gitignore` lines for generated-state files, and the `git rm --cached` commands to print (never run). Workspace-internal and private-name findings are listed as manual items. It refuses a `--patch-out` inside the repository.
3. Apply the patch on a branch in a fresh clone, copy the templates the repository lacks, re-scan, then re-score.

## Templates

Copy what the repository lacks; each file's header says where it goes.

| File | Purpose |
|---|---|
| [templates/paths.py](templates/paths.py) | one path module: CLI > env > `.env` > `portable_paths.toml` > repo-relative default; `require()` fails loudly; doctests |
| [templates/paths.R](templates/paths.R) | the same with `here::here()` and `Sys.getenv`; `paths_self_check()` |
| [templates/paths.mjs](templates/paths.mjs) | the same with `import.meta.dirname` and `process.env`; `selfCheck()` |
| [templates/check_setup.py](templates/check_setup.py) | prints `OK` / `MISSING <name>: <how to fix>` per `.env.example` item; exit 1 when a required one is missing |
| [templates/env.example](templates/env.example) | copy to `.env.example` |
| [templates/README_SETUP.md](templates/README_SETUP.md) | a `## Setup` section from clone to first run |
| [templates/portable-paths-allow.example](templates/portable-paths-allow.example) | recorded exemption format |
| [templates/pre-commit-hook.yaml](templates/pre-commit-hook.yaml) | a `repo: local` hook that runs the scan at HEAD |
| [templates/path-check.yml](templates/path-check.yml) | reusable workflow (`on: workflow_call`); the file shows the ~10-line caller. Pin the full commit SHA; install a workflow only when the owner approves a push. A caller installed before the checker is published keeps `uses:` commented out (a placeholder `uses:` fails every push) |

For a Claude Code plugin or skill, reference bundled files with `${CLAUDE_SKILL_DIR}` or
`${CLAUDE_PLUGIN_ROOT}`, state in `${CLAUDE_PLUGIN_DATA}`, and ask the user for machine-specific
folders through a `directory` option instead of writing them in.

## Tests

The test suite is kept with the source copy of this skill; it is not part of this repository (see README.md).

## Limits

- Patterns find the shapes they describe: drive paths, `/Users/<name>`, `/home/<name>`, `/mnt/<letter>/`, UNC paths, `file:///`, the workspace rules from the local config and the denylist. A path assembled at run time is not seen.
- Line numbers and excerpts come from the blob text; a file with mixed encodings is read as UTF-8 with replacement.
- History findings are reported under the first path git lists for each blob; a blob shared by two paths is scanned once.
- Nothing here contacts a network or changes visibility, history or remotes.
