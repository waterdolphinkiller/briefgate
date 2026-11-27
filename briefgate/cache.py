"""SQLite WAL Incremental Fingerprint Cache (L1 stat-key + L2 SHA-256 content-key)."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from . import __version__
from .models import AssetCategory, AssetMetadata

CACHE_SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS asset_stat_cache (
    file_path TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    flags_key TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (file_path, flags_key, engine_version)
);

CREATE TABLE IF NOT EXISTS asset_content_cache (
    sha256 TEXT NOT NULL,
    flags_key TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    single_pass_qc_json TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (sha256, flags_key, engine_version)
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _serialize_meta(meta: AssetMetadata) -> str:
    return json.dumps(meta.to_dict(), ensure_ascii=False)


def _deserialize_meta(raw_json: str, file_path: str, file_name: str) -> AssetMetadata:
    d = json.loads(raw_json)
    d["file_path"] = file_path
    d["file_name"] = file_name
    cat_val = d.get("category", "Unknown")
    try:
        d["category"] = AssetCategory(cat_val)
    except ValueError:
        d["category"] = AssetCategory.UNKNOWN
    return AssetMetadata(**d)


class FingerprintCache:
    """Thread-safe two-tier incremental cache for asset inspection & single-pass QC telemetry.

    - L1 hit: `(abs_path, mtime_ns, size)` matches -> zero disk read, zero SHA-256, zero FFmpeg!
    - L2 hit: `sha256` matches (e.g., renamed/copied file) -> skips FFprobe/FFmpeg/OCR!
    """

    def __init__(self, db_path: str | Path = ".briefgate/cache.sqlite") -> None:
        self.db_path = Path(db_path)
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(CACHE_SCHEMA_SQL)
        self.conn.commit()
        self.stats = {"l1_hits": 0, "l2_hits": 0, "misses": 0}

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def get_l1(self, path: Path, flags_key: str) -> Optional[AssetMetadata]:
        st = path.stat()
        abs_path = str(path.resolve())
        with self._lock:
            row = self.conn.execute(
                "SELECT mtime_ns, file_size_bytes, metadata_json FROM asset_stat_cache "
                "WHERE file_path = ? AND flags_key = ? AND engine_version = ?",
                (abs_path, flags_key, __version__),
            ).fetchone()
        if row and row["mtime_ns"] == st.st_mtime_ns and row["file_size_bytes"] == st.st_size:
            self.stats["l1_hits"] += 1
            return _deserialize_meta(row["metadata_json"], str(path), path.name)
        return None

    def get_l2(self, sha256: str, path: Path, flags_key: str) -> Optional[AssetMetadata]:
        with self._lock:
            row = self.conn.execute(
                "SELECT metadata_json FROM asset_content_cache "
                "WHERE sha256 = ? AND flags_key = ? AND engine_version = ?",
                (sha256, flags_key, __version__),
            ).fetchone()
        if row:
            self.stats["l2_hits"] += 1
            return _deserialize_meta(row["metadata_json"], str(path), path.name)
        return None

    def put_asset(self, path: Path, meta: AssetMetadata, flags_key: str) -> None:
        st = path.stat()
        abs_path = str(path.resolve())
        raw_json = _serialize_meta(meta)
        now = _now_iso()
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO asset_stat_cache "
                "(file_path, mtime_ns, file_size_bytes, flags_key, engine_version, sha256, metadata_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (abs_path, st.st_mtime_ns, st.st_size, flags_key, __version__, meta.sha256, raw_json, now),
            )
            self.conn.execute(
                "INSERT OR REPLACE INTO asset_content_cache "
                "(sha256, flags_key, engine_version, metadata_json, single_pass_qc_json, updated_at) "
                "VALUES (?, ?, ?, ?, COALESCE((SELECT single_pass_qc_json FROM asset_content_cache "
                "WHERE sha256=? AND flags_key=? AND engine_version=?), NULL), ?)",
                (meta.sha256, flags_key, __version__, raw_json, meta.sha256, flags_key, __version__, now),
            )
            self.conn.commit()
        self.stats["misses"] += 1

    def get_single_pass_qc(self, sha256: str, flags_key: str = "qc_v2") -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self.conn.execute(
                "SELECT single_pass_qc_json FROM asset_content_cache "
                "WHERE sha256 = ? AND flags_key = ? AND engine_version = ?",
                (sha256, flags_key, __version__),
            ).fetchone()
        if row and row["single_pass_qc_json"]:
            return json.loads(row["single_pass_qc_json"])
        return None

    def put_single_pass_qc(self, sha256: str, qc_payload: Dict[str, Any], flags_key: str = "qc_v2") -> None:
        now = _now_iso()
        with self._lock:
            self.conn.execute(
                "INSERT INTO asset_content_cache (sha256, flags_key, engine_version, metadata_json, single_pass_qc_json, updated_at) "
                "VALUES (?, ?, ?, '{}', ?, ?) "
                "ON CONFLICT(sha256, flags_key, engine_version) DO UPDATE SET single_pass_qc_json = excluded.single_pass_qc_json, updated_at = excluded.updated_at",
                (sha256, flags_key, __version__, json.dumps(qc_payload), now),
            )
            self.conn.commit()
