"""Base schema for disposable Postgres tests, before Store migrations."""
from pathlib import Path


async def install_schema(conn):
    init = (Path(__file__).resolve().parents[2] / "init.sql").read_text(encoding="utf-8")
    # Extensions are database-wide and outlive the disposable schema.
    await conn.execute(init.replace('CREATE EXTENSION IF NOT EXISTS "uuid-ossp";', ""))
