"""Shared MCP rate and concurrency counters for multi-instance hosts.

In-process counters stay available for local runs and tests. When DATABASE_URL
is set, every instance reads and writes the same Postgres tables, so the
published limits apply across the whole deployment.
"""

from __future__ import annotations

import os
import uuid


def database_url() -> str:
    return (os.environ.get("DATABASE_URL") or "").strip()


def shared_limits_required() -> bool:
    """Published hosts must use the shared store. Local runs may stay in process."""
    return bool(database_url()) or bool((os.environ.get("CURSOR_APP_ID") or "").strip())


class SharedLimitError(RuntimeError):
    """The shared counter store could not be used. The message has no connection details."""


class PostgresLimitStore:
    def __init__(self, url: str) -> None:
        self._url = url
        self._pool = None
        self._ready = False

    async def _get_pool(self):
        if self._pool is None:
            from psycopg_pool import AsyncConnectionPool

            self._pool = AsyncConnectionPool(
                conninfo=self._url,
                min_size=1,
                max_size=4,
                open=False,
                kwargs={"autocommit": False},
            )
            await self._pool.open()
        return self._pool

    async def prepare(self) -> None:
        if self._ready:
            return
        pool = await self._get_pool()
        try:
            async with pool.connection() as conn:
                async with conn.transaction():
                    await conn.execute("SELECT pg_advisory_xact_lock(7272741)")
                    for statement in _SCHEMA_STATEMENTS:
                        await conn.execute(statement)
            self._ready = True
        except Exception:
            raise SharedLimitError("Shared rate limit store is unavailable.") from None

    async def allow(self, identity: str, limit: int, window_seconds: float) -> bool:
        await self.prepare()
        pool = await self._get_pool()
        try:
            async with pool.connection() as conn:
                async with conn.transaction():
                    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (identity,))
                    await conn.execute(
                        "DELETE FROM mcp_rate_hits WHERE hit_at < now() - (%s * interval '1 second')",
                        (window_seconds,),
                    )
                    row = await conn.execute(
                        """
                        SELECT count(*) FROM mcp_rate_hits
                        WHERE identity = %s AND hit_at >= now() - (%s * interval '1 second')
                        """,
                        (identity, window_seconds),
                    )
                    count = (await row.fetchone())[0]
                    if count >= limit:
                        return False
                    await conn.execute("INSERT INTO mcp_rate_hits (identity) VALUES (%s)", (identity,))
                    return True
        except SharedLimitError:
            raise
        except Exception:
            raise SharedLimitError("Shared rate limit store is unavailable.") from None

    async def acquire(
        self,
        identity: str,
        global_limit: int,
        per_ip: int,
        lease_seconds: float,
    ) -> tuple[str | None, str | None]:
        await self.prepare()
        pool = await self._get_pool()
        lease_id = str(uuid.uuid4())
        try:
            async with pool.connection() as conn:
                async with conn.transaction():
                    await conn.execute("SELECT pg_advisory_xact_lock(7272742)")
                    await conn.execute("DELETE FROM mcp_concurrency_leases WHERE expires_at < now()")
                    global_row = await conn.execute("SELECT count(*) FROM mcp_concurrency_leases")
                    global_count = (await global_row.fetchone())[0]
                    if global_count >= global_limit:
                        return "global concurrency", None
                    ip_row = await conn.execute(
                        "SELECT count(*) FROM mcp_concurrency_leases WHERE identity = %s",
                        (identity,),
                    )
                    ip_count = (await ip_row.fetchone())[0]
                    if ip_count >= per_ip:
                        return "per-IP concurrency", None
                    await conn.execute(
                        """
                        INSERT INTO mcp_concurrency_leases (id, identity, expires_at)
                        VALUES (%s, %s, now() + (%s * interval '1 second'))
                        """,
                        (lease_id, identity, lease_seconds),
                    )
                    return None, lease_id
        except SharedLimitError:
            raise
        except Exception:
            raise SharedLimitError("Shared rate limit store is unavailable.") from None

    async def release(self, lease_id: str | None) -> None:
        if not lease_id:
            return
        pool = await self._get_pool()
        try:
            async with pool.connection() as conn:
                async with conn.transaction():
                    await conn.execute("DELETE FROM mcp_concurrency_leases WHERE id = %s", (lease_id,))
        except Exception:
            # The lease expires on its own if release cannot reach the store.
            return

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
            self._ready = False


_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS mcp_rate_hits (
        id bigserial PRIMARY KEY,
        identity text NOT NULL,
        hit_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX IF NOT EXISTS mcp_rate_hits_identity_hit_at ON mcp_rate_hits (identity, hit_at)",
    """
    CREATE TABLE IF NOT EXISTS mcp_concurrency_leases (
        id uuid PRIMARY KEY,
        identity text NOT NULL,
        expires_at timestamptz NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS mcp_concurrency_leases_expires_at ON mcp_concurrency_leases (expires_at)",
    "CREATE INDEX IF NOT EXISTS mcp_concurrency_leases_identity ON mcp_concurrency_leases (identity)",
)

_STORE: PostgresLimitStore | None = None


def get_shared_store() -> PostgresLimitStore | None:
    global _STORE
    url = database_url()
    if not url:
        return None
    if _STORE is None or _STORE._url != url:
        _STORE = PostgresLimitStore(url)
    return _STORE
