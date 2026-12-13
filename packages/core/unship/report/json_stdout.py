"""The ``json`` Reporter: the evidence document on stdout, for pipes."""

import json
import sys
from typing import Any


class JsonReporter:
    """Writes the whole document as JSON to stdout."""

    name = "json"

    def report(self, document: dict[str, Any]) -> str:
        """Print the document; return where it went."""
        sys.stdout.write(json.dumps(document, indent=2, sort_keys=True) + "\n")
        return "printed the evidence document"
