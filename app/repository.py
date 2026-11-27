from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator

import aiosqlite

from .tz_utils import TimeProvider, format_dt


class OyasumiRepository:
    def __init__(
        self,
        db_path: Path,
        init_sql_path: Path,
        time_provider: TimeProvider,
    ):
        self.db_path = Path(db_path)
        self.init_sql_path = Path(init_sql_path)
        self.time_provider = time_provider

    async def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        sql = self.init_sql_path.read_text(encoding="utf-8")
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute("PRAGMA journal_mode=WAL;")
            await conn.execute("PRAGMA foreign_keys=ON;")
            await conn.executescript(sql)
            await conn.commit()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA foreign_keys=ON;")
            try:
                yield conn
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise

    @asynccontextmanager
    async def _conn(
        self, conn: aiosqlite.Connection | None = None
    ) -> AsyncIterator[aiosqlite.Connection]:
        if conn is not None:
            yield conn
            return
        async with aiosqlite.connect(self.db_path) as new_conn:
            new_conn.row_factory = aiosqlite.Row
            await new_conn.execute("PRAGMA foreign_keys=ON;")
            yield new_conn

    async def abandon_timeout_open_sessions(
        self,
        user_id: str,
        threshold_dt: datetime,
        conn: aiosqlite.Connection | None = None,
    ) -> int:
        now_str = self.time_provider.now_str()
        threshold_str = format_dt(threshold_dt)
        async with self._conn(conn) as db:
            cursor = await db.execute(
                """
                UPDATE sleep_session
                SET status = 'abandoned', updated_at = ?
                WHERE user_id = ?
                  AND status = 'open'
                  AND sleep_time IS NOT NULL
                  AND sleep_time < ?
                """,
                (now_str, user_id, threshold_str),
            )
            if conn is None:
                await db.commit()
            return cursor.rowcount

    async def get_latest_open_session(
        self,
        user_id: str,
        conn: aiosqlite.Connection | None = None,
    ) -> dict[str, Any] | None:
        async with self._conn(conn) as db:
            cursor = await db.execute(
                """
                SELECT *
                FROM sleep_session
                WHERE user_id = ? AND status = 'open'
                ORDER BY sleep_time DESC, id DESC
                LIMIT 1
                """,
                (user_id,),
            )
            row = await cursor.fetchone()
            return dict(row) if row is not None else None

    async def get_open_session_count(
        self,
        user_id: str | None = None,
        conn: aiosqlite.Connection | None = None,
    ) -> int:
        async with self._conn(conn) as db:
            if user_id:
                cursor = await db.execute(
                    "SELECT COUNT(*) AS cnt FROM sleep_session WHERE user_id = ? AND status = 'open'",
                    (user_id,),
                )
            else:
                cursor = await db.execute(
                    "SELECT COUNT(*) AS cnt FROM sleep_session WHERE status = 'open'"
                )
            row = await cursor.fetchone()
            return int(row["cnt"]) if row else 0

    async def create_open_session(
        self,
        user_id: str,
        sleep_time: datetime,
        source: str = "regex",
        conn: aiosqlite.Connection | None = None,
    ) -> int:
        now_str = self.time_provider.now_str()
        async with self._conn(conn) as db:
            cursor = await db.execute(
                """
                INSERT INTO sleep_session (
                    user_id, sleep_time, wake_time, status, source,
                    is_auto_filled, auto_fill_reason, created_at, updated_at
                )
                VALUES (?, ?, NULL, 'open', ?, 0, NULL, ?, ?)
                """,
                (user_id, format_dt(sleep_time), source, now_str, now_str),
            )
            if conn is None:
                await db.commit()
            return int(cursor.lastrowid)

    async def update_open_session_sleep_time(
        self,
        session_id: int,
        sleep_time: datetime,
        conn: aiosqlite.Connection | None = None,
    ) -> None:
        now_str = self.time_provider.now_str()
        async with self._conn(conn) as db:
            await db.execute(
                """
                UPDATE sleep_session
                SET sleep_time = ?, updated_at = ?
                WHERE id = ? AND status = 'open'
                """,
                (format_dt(sleep_time), now_str, session_id),
            )
            if conn is None:
                await db.commit()

    async def close_session(
        self,
        session_id: int,
        wake_time: datetime,
        conn: aiosqlite.Connection | None = None,
    ) -> None:
        now_str = self.time_provider.now_str()
        async with self._conn(conn) as db:
            await db.execute(
                """
                UPDATE sleep_session
                SET wake_time = ?, status = 'closed', updated_at = ?
                WHERE id = ?
                """,
                (format_dt(wake_time), now_str, session_id),
            )
            if conn is None:
                await db.commit()

    async def create_closed_session(
        self,
        user_id: str,
        sleep_time: datetime,
        wake_time: datetime,
        source: str = "auto_fill",
        is_auto_filled: bool = True,
        auto_fill_reason: str | None = None,
        conn: aiosqlite.Connection | None = None,
    ) -> int:
        now_str = self.time_provider.now_str()
        async with self._conn(conn) as db:
            cursor = await db.execute(
                """
                INSERT INTO sleep_session (
                    user_id, sleep_time, wake_time, status, source,
                    is_auto_filled, auto_fill_reason, created_at, updated_at
                )
                VALUES (?, ?, ?, 'closed', ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    format_dt(sleep_time),
                    format_dt(wake_time),
                    source,
                    1 if is_auto_filled else 0,
                    auto_fill_reason,
                    now_str,
                    now_str,
                ),
            )
            if conn is None:
                await db.commit()
            return int(cursor.lastrowid)

    async def insert_event(
        self,
        user_id: str,
        event_type: str,
        event_time: datetime,
        matched_pattern: str | None,
        raw_message: str | None,
        session_id: int | None,
        event_status: str = "processed",
        metadata: dict[str, Any] | None = None,
        conn: aiosqlite.Connection | None = None,
    ) -> int:
        now_str = self.time_provider.now_str()
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        async with self._conn(conn) as db:
            cursor = await db.execute(
                """
                INSERT INTO sleep_event (
                    user_id, event_type, event_time, matched_pattern,
                    raw_message, session_id, event_status, metadata_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    event_type,
                    format_dt(event_time),
                    matched_pattern,
                    raw_message,
                    session_id,
                    event_status,
                    meta_json,
                    now_str,
                ),
            )
            if conn is None:
                await db.commit()
            return int(cursor.lastrowid)

    async def get_session_by_id(
        self,
        session_id: int,
        conn: aiosqlite.Connection | None = None,
    ) -> dict[str, Any] | None:
        async with self._conn(conn) as db:
            cursor = await db.execute(
                "SELECT * FROM sleep_session WHERE id = ?",
                (session_id,),
            )
            row = await cursor.fetchone()
            return dict(row) if row is not None else None

    async def update_session_times(
        self,
        session_id: int,
        sleep_time: datetime | None,
        wake_time: datetime | None,
        status: str,
        conn: aiosqlite.Connection | None = None,
    ) -> None:
        now_str = self.time_provider.now_str()
        async with self._conn(conn) as db:
            await db.execute(
                """
                UPDATE sleep_session
                SET sleep_time = ?,
                    wake_time = ?,
                    status = ?,
                    source = 'manual_edit',
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    format_dt(sleep_time) if sleep_time else None,
                    format_dt(wake_time) if wake_time else None,
                    status,
                    now_str,
                    session_id,
                ),
            )
            if conn is None:
                await db.commit()

    async def delete_session(
        self,
        session_id: int,
        conn: aiosqlite.Connection | None = None,
    ) -> bool:
        async with self._conn(conn) as db:
            cursor = await db.execute(
                "DELETE FROM sleep_session WHERE id = ?",
                (session_id,),
            )
            if conn is None:
                await db.commit()
            return cursor.rowcount > 0

    async def list_sessions(
        self,
        user_id: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        params: list[Any] = []
        where_sql = ""
        if user_id:
            where_sql = "WHERE user_id = ?"
            params.append(user_id)
        params.append(limit)

        async with self._conn() as db:
            cursor = await db.execute(
                f"""
                SELECT
                    id, user_id, sleep_time, wake_time, status, source,
                    is_auto_filled, auto_fill_reason, created_at, updated_at,
                    CASE
                        WHEN sleep_time IS NOT NULL AND wake_time IS NOT NULL
                        THEN CAST(ROUND((julianday(wake_time) - julianday(sleep_time)) * 1440.0) AS INTEGER)
                        ELSE NULL
                    END AS duration_minutes
                FROM sleep_session
                {where_sql}
                ORDER BY COALESCE(sleep_time, wake_time, created_at) DESC, id DESC
                LIMIT ?
                """,
                params,
            )
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]

    async def query_closed_sessions_for_stats(
        self,
        user_id: str | None,
        start_date: str,
        end_date: str,
        day_boundary_hour: int,
        include_auto_fill: bool,
    ) -> list[dict[str, Any]]:
        """Query closed sessions whose logical stat_date falls in [start_date, end_date]."""
        conditions = [
            "status = 'closed'",
            "sleep_time IS NOT NULL",
            "wake_time IS NOT NULL",
            "wake_time > sleep_time",
        ]
        params: list[Any] = [day_boundary_hour]
        if user_id:
            conditions.append("user_id = ?")
            params.append(user_id)
        if not include_auto_fill:
            conditions.append("is_auto_filled = 0")

        params.extend([start_date, end_date])
        where_clause = " AND ".join(conditions)

        async with self._conn() as db:
            cursor = await db.execute(
                f"""
                SELECT * FROM (
                    SELECT
                        id,
                        user_id,
                        sleep_time,
                        wake_time,
                        is_auto_filled,
                        CASE
                            WHEN CAST(strftime('%H', sleep_time) AS INTEGER) < ?
                            THEN date(sleep_time, '-1 day')
                            ELSE date(sleep_time)
                        END AS stat_date,
                        CAST(ROUND((julianday(wake_time) - julianday(sleep_time)) * 1440.0) AS INTEGER) AS duration_minutes
                    FROM sleep_session
                    WHERE {where_clause}
                ) t
                WHERE t.stat_date >= ? AND t.stat_date <= ?
                ORDER BY t.sleep_time ASC, t.id ASC
                """,
                params,
            )
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]

    async def count_orphan_morning_events(
        self,
        user_id: str | None,
        start_date: str,
        end_date: str,
        day_boundary_hour: int,
    ) -> int:
        conditions = ["event_type = 'good_morning'", "event_status = 'orphaned'"]
        params: list[Any] = [day_boundary_hour]
        if user_id:
            conditions.append("user_id = ?")
            params.append(user_id)
        params.extend([start_date, end_date])
        where_clause = " AND ".join(conditions)

        async with self._conn() as db:
            cursor = await db.execute(
                f"""
                SELECT COUNT(*) AS cnt FROM (
                    SELECT
                        CASE
                            WHEN CAST(strftime('%H', event_time) AS INTEGER) < ?
                            THEN date(event_time, '-1 day')
                            ELSE date(event_time)
                        END AS stat_date
                    FROM sleep_event
                    WHERE {where_clause}
                ) t
                WHERE t.stat_date >= ? AND t.stat_date <= ?
                """,
                params,
            )
            row = await cursor.fetchone()
            return int(row["cnt"]) if row else 0
