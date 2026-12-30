"""Is the database already as this version needs it? Then a start leaves the tables alone."""
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
START_LOCK = 0x424F42534348454D  # One start at a time, over everybody's Bob in this database.


async def installed(conn, *files):
    """True when the installer's journal names each of these files, unchanged.

    Running them again changes nothing, but it locks nearly every table. That can deadlock
    with the services of the whole family, because they all work in this database.
    """
    if not await conn.fetchval("SELECT has_table_privilege(to_regclass('bob_runtime_migrations'),'SELECT')"):
        return False
    journal = dict(await conn.fetch('SELECT filename,sha256 FROM bob_runtime_migrations'))
    return all(journal.get(path.relative_to(ROOT).as_posix()) == hashlib.sha256(path.read_bytes()).hexdigest()
               for path in files)
