"""Opt-in structured DB write trace recorder for TLA+ invariant replay."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path


def record_db_write(
    *,
    golden_path: str,
    action: str,
    doctype: str,
    docname: str,
    state_snapshot: dict[str, object],
) -> None:
    trace_path = os.environ.get("MAILCLIENT_DB_TRACE_FILE")
    if not trace_path:
        return
    path = Path(trace_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": datetime.now(UTC).isoformat(),
        "golden_path": golden_path,
        "action": action,
        "doctype": doctype,
        "docname": docname,
        "state": state_snapshot,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")
