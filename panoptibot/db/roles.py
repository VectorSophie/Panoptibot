from __future__ import annotations

import psycopg
from psycopg import sql

ML_ROLE = "panoptibot_ml"
ML_READABLE = ("v_messages", "v_reactions", "v_members", "v_channels", "heartbeat")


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


ANALYSIS_ROLE = "panoptibot_analysis"
ANALYSIS_READABLE = ("v_messages", "v_reactions", "v_members", "v_channels")


async def ensure_analysis_role(
    conn: psycopg.AsyncConnection, password: str, *, role: str = ANALYSIS_ROLE
) -> None:
    """Create or refresh the role the GPU-host pipeline writes with (spec 2, section 4.2): it reads the filtered
    views and writes analysis tables, proposes corrections (op, args and audit_id only, so status stays
    'proposed' and origin 'audit'), and never sees the vector purge queue or any other public table.
    Grants are recomputed from the catalog on every call, so tables added by later migrations are covered."""
    ident = await _ensure_login_with_views(conn, role, password, ANALYSIS_READABLE)
    tables = [
        name
        for (name,) in await (
            await conn.execute(
                "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'analysis' AND c.relkind = 'r' ORDER BY 1"
            )
        ).fetchall()
    ]
    writable = [t for t in tables if t not in ("corrections", "vector_purge")]
    qualified = lambda names: sql.SQL(", ").join(sql.Identifier("analysis", t) for t in names)  # noqa: E731
    for statement in (
        "GRANT USAGE ON SCHEMA analysis TO {role}",
        "REVOKE ALL ON ALL TABLES IN SCHEMA analysis FROM {role}",
        "REVOKE ALL ON ALL SEQUENCES IN SCHEMA analysis FROM {role}",
        "REVOKE ALL ON ALL FUNCTIONS IN SCHEMA analysis FROM {role}",
        "GRANT SELECT, INSERT, UPDATE, DELETE ON {writable} TO {role}",
        "GRANT SELECT, INSERT (op, args, audit_id) ON analysis.corrections TO {role}",
        "GRANT SELECT ON analysis.reply_links, analysis.thread_starts TO {role}",
        "GRANT USAGE ON ALL SEQUENCES IN SCHEMA analysis TO {role}",
        "GRANT EXECUTE ON FUNCTION analysis.lock_sources(bigint[]) TO {role}",
        "GRANT EXECUTE ON FUNCTION analysis.apply_correction(bigint), analysis.reapply_corrections() TO {role}",
        "GRANT EXECUTE ON FUNCTION analysis.obsolete_proposals(bigint[]) TO {role}",
    ):
        await conn.execute(sql.SQL(statement).format(role=ident, writable=qualified(writable)))
