from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


@contextmanager
def connect(settings):
    with psycopg.connect(settings.database_url, row_factory=dict_row, connect_timeout=5) as conn:
        yield conn


def audit(conn, claim_id, actor, action, details):
    conn.execute(
        "INSERT INTO audit (claim_id, actor, action, details) VALUES (%s, %s, %s, %s)",
        (claim_id, actor, action, Jsonb(details)),
    )


def migrate(settings):
    with connect(settings) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(10420011)")
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version text PRIMARY KEY)")
        for path in sorted(Path("migrations").glob("*.sql")):
            if not conn.execute("SELECT version FROM schema_migrations WHERE version=%s", (path.name,)).fetchone():
                conn.execute(path.read_text())
                conn.execute("INSERT INTO schema_migrations VALUES (%s)", (path.name,))


if __name__ == "__main__":
    from claimreview.config import Settings

    migrate(Settings())
