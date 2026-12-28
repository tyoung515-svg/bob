"""Copies of lane-owned model preferences for runtime backups.

A copy is for recovery only: an update does not replace the lane's own file. So a file
that is missing, unsafe to open as root or damaged is skipped and recorded, and the
update goes on.
"""
import json
import sqlite3


def backup(folder, lanes):
    destination = folder / 'agent-models'
    destination.mkdir(mode=0o700, exist_ok=True)
    record = {}
    for name, env in lanes:
        source = env.parent / 'agent-models.sqlite3'
        target = destination / (name + '.sqlite3')
        try:
            if not source.exists() and not source.is_symlink():
                continue
            # The lane's own account can write this folder; root follows no link in it.
            if (source.is_symlink() or not source.is_file() or source.stat().st_nlink != 1
                    or target.is_symlink()):
                record[name] = 'skipped: not a plain file'
                continue
            # SQLite's backup API includes committed state and audit records even if
            # a live connection exists; a raw file copy cannot give that guarantee.
            incoming = sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
            try:
                outgoing = sqlite3.connect(target)
                try:
                    incoming.backup(outgoing)
                finally:
                    outgoing.close()
            finally:
                incoming.close()
            record[name] = 'copied'
        except (sqlite3.Error, OSError, ValueError) as exc:
            target.unlink(missing_ok=True)
            record[name] = 'skipped: ' + type(exc).__name__
    (destination / 'index.json').write_text(json.dumps(record, sort_keys=True), encoding='utf-8')
    return record
