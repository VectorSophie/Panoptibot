from __future__ import annotations

import psycopg
from psycopg import sql

ML_ROLE = "panoptibot_ml"
ML_READABLE = ("v_messages", "v_reactions", "v_members", "heartbeat")


async def _ensure_login_with_views(
    conn: psycopg.AsyncConnection, name: str, password: str, readable: tuple[str, ...]
) -> sql.Identifier:
    """Create or refresh a login role that can read exactly `readable` in schema public."""
    role = sql.Identifier(name)
    exists = await (
        await conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,))
    ).fetchone()
    if exists is None:
        await conn.execute(sql.SQL("CREATE ROLE {} LOGIN").format(role))
    # Note: ALTER ROLE ... PASSWORD may appear in server statement logs if statement logging is on.
    await conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(role, sql.Literal(password)))
    await conn.execute(
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(conn.info.dbname), role)
    )
    await conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
    await conn.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(role))
    await conn.execute(
        sql.SQL("GRANT SELECT ON {} TO {}").format(
            sql.SQL(", ").join(sql.Identifier(table) for table in readable), role
        )
    )
    return role


async def ensure_ml_role(conn: psycopg.AsyncConnection, password: str, *, role: str = ML_ROLE) -> None:
    """Create or refresh the read-only role the GPU host uses. Views run with owner rights,
    so SELECT on the views does not expose the underlying tables."""
    await _ensure_login_with_views(conn, role, password, ML_READABLE)
