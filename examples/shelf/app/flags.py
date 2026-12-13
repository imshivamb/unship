"""Feature flags: defaults live in code, rollout values in ``app/flags.json``."""

import json
import os
from pathlib import Path

FLAGS_FILE = Path(__file__).with_name("flags.json")


def load_flags(path: Path | None = None) -> dict[str, bool]:
    """Read flag values from ``SHELF_FLAGS_FILE`` or ``app/flags.json``."""
    path = path or Path(os.environ.get("SHELF_FLAGS_FILE", FLAGS_FILE))
    if not path.exists():
        return {}
    return {name: bool(value) for name, value in json.loads(path.read_text()).items()}


def is_enabled(name: str, default: bool = False) -> bool:
    """Whether flag ``name`` is on; ``default`` applies when config does not set it."""
    return load_flags().get(name, default)
