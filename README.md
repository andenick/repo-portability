# repo-portability

A checker that finds private file paths in a git repository: drive-letter and home-folder paths,
UNC paths, `file:///` links, percent-encoded paths, and (with a private local config) your own
workspace layout names and a private list of names. It scans tracked files at HEAD, or every blob in
history. It reads and reports; it never edits a repository and never prints the private text it matches.

It is also a Claude Code skill: [SKILL.md](SKILL.md) is the full guide.

## Setup

Python 3.11 or later; the scripts use only the standard library.

```
git clone https://github.com/andenick/repo-portability.git
python repo-portability/scripts/scan_paths.py --head <path-to-repo> --visibility public
```

Optional: copy [portable-paths.config.example.json](portable-paths.config.example.json) to
`portable-paths.local.json` (git-ignored) and point it at your own denylist and workspace rules.

## Use it in GitHub Actions

Add `.github/workflows/path-check.yml` to a repository:

```yaml
name: path-check
on: [push, pull_request]
permissions:
  contents: read
jobs:
  path-check:
    uses: andenick/repo-portability/.github/workflows/path-check.yml@<commit-sha>
    with:
      visibility: public
      history: true
      checker_repository: andenick/repo-portability
      checker_ref: <commit-sha>
```

Pin both `<commit-sha>` values to the same full commit SHA of this repository. In CI the checker runs
the generic path classes only; history findings are reported but only findings at HEAD fail the job.

## Tests

The test suite and its fixtures are kept with the source copy of this skill and are not published
here, because the negative-control fixture carries sample private paths.

## License

MIT, see [LICENSE](LICENSE).
