"""The one place that resolves every file location (Portable Paths Standard, section 2).

Copy to ``paths.py`` (or ``<package>/paths.py``) and set ``REPO_DEPTH``.  No other file holds a root path.

Precedence, highest first: command-line value, environment variable, ``.env`` in the repository
root (the real environment wins), the committed ``portable_paths.toml`` (``[paths]`` table), then a
neutral default inside the repository.  Config and default values are relative to the repository
root.  The repository root comes from this file's location, never from the working directory.

>>> import os
>>> os.environ["DEMO_ROOT"] = "/from/env"
>>> resolve("DEMO_ROOT", "data").as_posix()
'/from/env'
>>> resolve("DEMO_ROOT", "data", cli="/from/cli").as_posix()
'/from/cli'
>>> del os.environ["DEMO_ROOT"]
>>> resolve("DEMO_ROOT", "data") == REPO_ROOT / "data"
True
>>> parse_env_text("A=1\\n# note\\nexport B='two'\\n")
{'A': '1', 'B': 'two'}
>>> try:
...     require("DEMO_MISSING_ROOT")
... except MissingPathError as exc:
...     print("DEMO_MISSING_ROOT" in str(exc), ".env.example" in str(exc))
True True
"""
from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Mapping, Optional

# 0 when this file sits in the repository root, 1 for <package>/paths.py, and so on.
REPO_DEPTH = 0
REPO_ROOT = Path(__file__).resolve().parents[REPO_DEPTH]


class MissingPathError(RuntimeError):
    """A required root is not set or does not exist."""


def parse_env_text(text: str) -> dict[str, str]:
    """Parse simple KEY=VALUE lines (``export`` prefix, quotes and # comment lines allowed)."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        key, _, value = s.partition("=")
        key = re.sub(r"^export\s+", "", key.strip())
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        out[key] = value
    return out


def _dotenv() -> Mapping[str, str]:
    p = REPO_ROOT / ".env"
    return parse_env_text(p.read_text(encoding="utf-8")) if p.is_file() else {}


def _config() -> Mapping[str, str]:
    p = REPO_ROOT / "portable_paths.toml"
    if not p.is_file():
        return {}
    return {k: str(v) for k, v in tomllib.loads(p.read_text(encoding="utf-8")).get("paths", {}).items()}


def _anchor(value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else REPO_ROOT / path


def resolve(name: str, default: Optional[str] = None, cli: Optional[str] = None) -> Optional[Path]:
    """Return the location for ``name`` following the precedence above, or None when nothing is set."""
    if cli:
        return Path(cli).expanduser()
    if os.environ.get(name):
        return Path(os.environ[name]).expanduser()
    dotenv = _dotenv()
    if dotenv.get(name):
        return _anchor(dotenv[name])
    cfg = _config()
    if cfg.get(name):
        return _anchor(cfg[name])
    return _anchor(default) if default else None


def require(name: str, default: Optional[str] = None, cli: Optional[str] = None, must_exist: bool = True) -> Path:
    """Like ``resolve`` but fail loudly: name the variable to set and point to ``.env.example``."""
    path = resolve(name, default, cli)
    if path is None or (must_exist and not path.exists()):
        where = f" ({path})" if path is not None else ""
        raise MissingPathError(
            f"{name} is not set or does not exist{where}. Set the environment variable {name} "
            f"(see .env.example in the repository root), or pass it on the command line.")
    return path


# Roots used by the code; add one line per root.  DATA_ROOT is read, OUTPUT_ROOT is written.
DATA_ROOT = resolve("DATA_ROOT", "data")
OUTPUT_ROOT = resolve("OUTPUT_ROOT", "outputs")

if __name__ == "__main__":
    print(f"REPO_ROOT   {REPO_ROOT}")
    print(f"DATA_ROOT   {DATA_ROOT}")
    print(f"OUTPUT_ROOT {OUTPUT_ROOT}")
