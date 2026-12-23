"""Cross-file recovery for local dispatch reservations and epic archival.

The caller holds the epic lease. Always acquire the daily lease second.
A runner may only start after the reservation intent is durably removed.
"""
import json
import os
from pathlib import Path
import re
import uuid

from runtime import claims, save, state_dir


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def clear(intent):
    intent.unlink()
    sync_directory(intent.parent)


def begin(root, ledger, pending):
    intent = root / "reservation.json"
    if intent.exists():
        raise ValueError("Interrupted reservation. Run recover first.")
    save(intent, dict(ledger=ledger.name, pending=pending))


def commit(root):
    clear(root / "reservation.json")


NOT_STARTED = dict(status="not_started", stage="reservation",
                   usage=dict(input_tokens=0, output_tokens=0))


def recover(root, state):
    """Only an intact pre-launch journal permits accounting for zero usage."""
    intent = root / "reservation.json"
    if not intent.exists():
        return
    record = json.loads(intent.read_bytes())
    if not re.fullmatch(r"usage-\d{4}-\d{2}-\d{2}\.json", record["ledger"]):
        raise ValueError("Invalid daily ledger in reservation")
    daily_path = state_dir() / record["ledger"]
    pending = {entry["result"] for entry in record["pending"]}
    for result in pending:
        path = Path(result)
        attempt = path.parent
        if (attempt.parent != root or not re.fullmatch(r"[a-z0-9-]+-[0-9a-f]{32}", attempt.name)
                or path.name != "result.json" or attempt.is_symlink()):
            raise ValueError("Unexpected attempt path")
        if attempt.exists() and (any(item != path for item in attempt.iterdir())
                                 or (path.exists() and json.loads(path.read_bytes()) != NOT_STARTED)):
            raise ValueError("Unexpected attempt evidence. Inspect reservation before recovery.")
    recorded = {a["result"] for a in state.get("attempts", [])} & pending
    if recorded and recorded != pending:
        raise ValueError("Incomplete epic reservation")
    with claims("daily-budget"):
        entries = json.loads(daily_path.read_bytes()) if daily_path.exists() else []
        daily = {a["result"] for a in entries} & pending
        if (daily or recorded) and daily != pending:
            raise ValueError("Incomplete daily reservation")
        if recorded:
            # The epic committed these reservations. Keep their attempt and
            # cost charges, and produce explicit evidence no process ran.
            for result in pending:
                directory = Path(result).parent
                directory.mkdir(mode=0o700, exist_ok=True)
                save(Path(result), NOT_STARTED)
        elif daily:
            # No epic commit and no possible launch. Roll back only this batch.
            save(daily_path, [a for a in entries if a["result"] not in pending])
        clear(intent)


def archive(root):
    """Resume a pending rename and path rewrite before reusing an epic ID."""
    journal = root.with_suffix(".archive")
    with claims("daily-budget"):
        if not journal.exists():
            if not (root / "state.json").exists():
                raise ValueError("No epic to archive")
            save(journal, dict(suffix=uuid.uuid4().hex))
        suffix = json.loads(journal.read_bytes())["suffix"]
        if not re.fullmatch("[0-9a-f]{32}", suffix):
            raise ValueError("Invalid archive destination")
        archived = root.with_name(root.name + "-" + suffix)
        if root.exists():
            if archived.exists():
                raise ValueError("Ambiguous archive. Inspect both epic directories.")
            root.rename(archived)
            sync_directory(root.parent)

        def relocate(entries):
            changed = False
            for entry in entries:
                path = Path(entry["result"])
                if path.is_relative_to(root):
                    entry["result"] = str(archived / path.relative_to(root))
                    changed = True
            return changed

        state_path = archived / "state.json"
        state = json.loads(state_path.read_bytes())
        if relocate(state.get("attempts", [])):
            save(state_path, state)
        for ledger in sorted(state_dir().glob("usage-????-??-??.json")):
            entries = json.loads(ledger.read_bytes())
            if relocate(entries):
                save(ledger, entries)
        clear(journal)
        return archived
