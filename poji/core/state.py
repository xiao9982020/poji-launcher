"""Versioned local state and the database shared by the core services."""
from __future__ import annotations

import json
import math
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path


FACT_SCOPES = frozenset({"global", "user", "character", "session", "plugin"})
SIMULATED_SCOPES = frozenset({"story", "blocks"})
VALUE_TYPES = {str: "text", dict: "object", list: "array", int: "integer", float: "number", bool: "boolean"}


@dataclass(frozen=True)
class StateKey:
    scope: str
    owner: str
    key: str

    def __post_init__(self):
        if self.scope not in FACT_SCOPES | SIMULATED_SCOPES:
            raise ValueError("unknown state scope")
        if any(not isinstance(value, str) or not 0 < len(value) <= 128 for value in (self.owner, self.key)):
            raise ValueError("invalid state key")

    @property
    def values(self) -> tuple[str, str, str, str]:
        realm = "simulation" if self.scope in SIMULATED_SCOPES else "fact"
        return realm, self.scope, self.owner, self.key


@dataclass(frozen=True)
class StateValue:
    value: object
    value_type: str
    version: int
    updated_at: float


class StateConflict(ValueError):
    pass


class StateEngine:
    def __init__(self, database: Path):
        self.path = Path(database)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction(write=True) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise ValueError("unsupported Poji state database version")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS core_state (
                    realm TEXT NOT NULL, scope TEXT NOT NULL, owner TEXT NOT NULL, key TEXT NOT NULL,
                    value TEXT NOT NULL, value_type TEXT NOT NULL, version INTEGER NOT NULL, updated_at REAL NOT NULL,
                    PRIMARY KEY (realm, scope, owner, key)
                )
            """)
            if version == 0:
                conn.execute("PRAGMA user_version = 1")

    @contextmanager
    def transaction(self, *, write: bool = False):
        with closing(sqlite3.connect(self.path, timeout=3)) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield conn

    @staticmethod
    def _read(conn, key: StateKey) -> StateValue | None:
        row = conn.execute(
            "SELECT value, value_type, version, updated_at FROM core_state WHERE realm=? AND scope=? AND owner=? AND key=?",
            key.values,
        ).fetchone()
        return StateValue(json.loads(row["value"]), row["value_type"], row["version"], row["updated_at"]) if row else None

    def get(self, key: StateKey) -> StateValue | None:
        with self.transaction() as conn:
            return self._read(conn, key)

    def put(self, key: StateKey, value, *, expected_version: int | None = None) -> StateValue:
        value_type = VALUE_TYPES.get(type(value))
        if value_type is None or (type(value) is float and not math.isfinite(value)):
            raise ValueError("unsupported state value")
        encoded = json.dumps(value, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > 32768:
            raise ValueError("state value exceeds 32768 bytes")
        with self.transaction(write=True) as conn:
            current = self._read(conn, key)
            revision = current.version if current else 0
            if expected_version is not None and revision != expected_version:
                raise StateConflict("state version has changed")
            if current and current.value_type != value_type:
                raise ValueError("state value type cannot change")
            updated = time.time()
            conn.execute("""
                INSERT INTO core_state VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (realm, scope, owner, key) DO UPDATE
                SET value=excluded.value, version=excluded.version, updated_at=excluded.updated_at
            """, (*key.values, encoded, value_type, revision + 1, updated))
        return StateValue(json.loads(encoded), value_type, revision + 1, updated)

    def delete(self, key: StateKey, *, expected_version: int) -> bool:
        with self.transaction(write=True) as conn:
            current = self._read(conn, key)
            if current is None:
                return False
            if current.version != expected_version:
                raise StateConflict("state version has changed")
            return conn.execute(
                "DELETE FROM core_state WHERE realm=? AND scope=? AND owner=? AND key=?", key.values,
            ).rowcount == 1

    def entries(self, scope: str, owner: str, *, prefix: str = "", limit: int = 100) -> list[tuple[str, StateValue]]:
        key = StateKey(scope, owner, prefix or "_")
        with self.transaction() as conn:
            rows = conn.execute("""
                SELECT key, value, value_type, version, updated_at FROM core_state
                WHERE realm=? AND scope=? AND owner=? AND substr(key, 1, length(?))=?
                ORDER BY updated_at DESC LIMIT ?
            """, (*key.values[:3], prefix, prefix, min(200, max(1, limit)))).fetchall()
        return [(row["key"], StateValue(json.loads(row["value"]), row["value_type"], row["version"], row["updated_at"]))
                for row in rows]


class MemoryStore:
    """Scoped text records with an explicit provenance and revision."""

    def __init__(self, state: StateEngine):
        self.state = state

    def write(self, scope: str, owner: str, item: str, content: str, source: str, *,
              expected_version: int = 0) -> StateValue:
        if scope not in {"user", "character", "session"}:
            raise ValueError("invalid memory scope")
        if not isinstance(content, str) or not content.strip() or len(content) > 4000:
            raise ValueError("invalid memory content")
        if not isinstance(source, str) or not source.strip() or len(source) > 128:
            raise ValueError("invalid memory source")
        return self.state.put(StateKey(scope, owner, f"memory:{item}"),
                              {"content": content, "source": source}, expected_version=expected_version)

    def search(self, scope: str, owner: str, query: str = "") -> list[tuple[str, StateValue]]:
        if scope not in {"user", "character", "session"}:
            raise ValueError("invalid memory scope")
        query = query.casefold()
        return [(key.removeprefix("memory:"), value)
                for key, value in self.state.entries(scope, owner, prefix="memory:", limit=200)
                if query in value.value["content"].casefold()]

    def delete(self, scope: str, owner: str, item: str, *, expected_version: int) -> bool:
        if scope not in {"user", "character", "session"}:
            raise ValueError("invalid memory scope")
        return self.state.delete(StateKey(scope, owner, f"memory:{item}"), expected_version=expected_version)
