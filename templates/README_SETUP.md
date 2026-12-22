## Setup

Everything below runs from `<repo>`, the folder you cloned.

1. Install the dependencies (one command for the language you use):
   - Python: `uv sync` (or `pip install -r requirements.txt`)
   - R: `Rscript -e "renv::restore()"`
   - Node: `npm ci`
2. Create your settings file: copy `.env.example` to `.env` and set each variable. `DATA_ROOT` is the
   folder that holds the downloads; `OUTPUT_ROOT` is where results are written. Both may be relative
   to `<repo>`.
3. Download the data into `DATA_ROOT`: list the sources in `data/MANIFEST.csv`
   (`name, url, sha256, bytes, license`) and run the fetch script, for example
   `python scripts/fetch_data.py`.
4. Check the setup: `python scripts/check_setup.py` prints `OK` or `MISSING <name>: <how to fix>`
   for each item and exits 1 if a required one is missing.
5. First run: `python scripts/run_example.py` (replace with the repository's first command).

Paths: code resolves every location in one module (`paths.py`, `R/paths.R` or `paths.mjs`).
Precedence is command-line option, environment variable, `.env`, `portable_paths.toml`, then a default
inside the repository.
