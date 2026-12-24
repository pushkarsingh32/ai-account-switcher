"""Private JSON files: atomic writes (temp file + rename) with 0600 permissions."""

import json
import os
from pathlib import Path


def write_private_json(path: Path, data, indent: int | None = None) -> None:
    """A crash mid-write must not leave a half-written file; others must not read it."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=indent), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def read_json_dict(path: Path) -> dict:
    """The file's JSON object, or {} when missing, unreadable or not an object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
