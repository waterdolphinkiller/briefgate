"""Local Evidence SQLite Database (Section 10 Data Model)."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .interfaces import StorageBackend


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'Owner',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS organizations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memberships (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    organization_id TEXT NOT NULL,
    role TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    organization_id TEXT,
    client_name TEXT NOT NULL,
    name TEXT NOT NULL,
    deadline TEXT,
    status TEXT NOT NULL DEFAULT 'Active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS brief_documents (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    uploaded_at TEXT NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(id)
);

CREATE TABLE IF NOT EXISTS brief_versions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    document_id TEXT,
    version_number INTEGER NOT NULL,
    raw_text TEXT,
    summary_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(id)
);

CREATE TABLE IF NOT EXISTS requirements (
    id TEXT PRIMARY KEY,
    brief_version_id TEXT NOT NULL,
    requirement_id TEXT NOT NULL,
    parsed_rule TEXT NOT NULL,
    rule_key TEXT NOT NULL,
    expected_value_json TEXT NOT NULL,
    requirement_type TEXT NOT NULL,
    confidence REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'Draft',
    scope_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (brief_version_id) REFERENCES brief_versions(id)
);

CREATE TABLE IF NOT EXISTS requirement_sources (
    id TEXT PRIMARY KEY,
    requirement_pk TEXT NOT NULL,
    source_file TEXT NOT NULL,
    page INTEGER DEFAULT 1,
    paragraph INTEGER DEFAULT 1,
    excerpt TEXT,
    FOREIGN KEY (requirement_pk) REFERENCES requirements(id)
);

CREATE TABLE IF NOT EXISTS manifests (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(id)
);

CREATE TABLE IF NOT EXISTS manifest_versions (
    id TEXT PRIMARY KEY,
    manifest_id TEXT NOT NULL,
    brief_version_id TEXT,
    version_number INTEGER NOT NULL,
    manifest_yaml TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (manifest_id) REFERENCES manifests(id)
);

CREATE TABLE IF NOT EXISTS deliverable_slots (
    id TEXT PRIMARY KEY,
    manifest_version_id TEXT NOT NULL,
    slot_key TEXT NOT NULL,
    slot_type TEXT NOT NULL,
    dimensions_json TEXT,
    requirements_json TEXT,
    required INTEGER NOT NULL DEFAULT 1,
    expected_count INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (manifest_version_id) REFERENCES manifest_versions(id)
);

CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    perceptual_hash TEXT,
    media_type TEXT NOT NULL,
    category TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    metadata_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(id)
);

CREATE TABLE IF NOT EXISTS asset_slot_matches (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    slot_key TEXT NOT NULL,
    confidence REAL NOT NULL,
    reasons_json TEXT,
    needs_confirmation INTEGER NOT NULL DEFAULT 0,
    confirmed_by TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (asset_id) REFERENCES assets(id)
);

CREATE TABLE IF NOT EXISTS asset_versions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    slot_key TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    version_number INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'Draft',
    parent_version_id TEXT,
    diff_summary_json TEXT,
    locked_at TEXT,
    locked_by TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (asset_id) REFERENCES assets(id)
);

CREATE TABLE IF NOT EXISTS rules (
    id TEXT PRIMARY KEY,
    pack_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    placement TEXT,
    official_source_url TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rule_versions (
    id TEXT PRIMARY KEY,
    rule_id TEXT NOT NULL,
    version_tag TEXT NOT NULL,
    effective_date TEXT,
    last_checked_date TEXT,
    spec_json TEXT NOT NULL,
    FOREIGN KEY (rule_id) REFERENCES rules(id)
);

CREATE TABLE IF NOT EXISTS validation_runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    manifest_version_id TEXT,
    engine_version TEXT NOT NULL,
    overall_status TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(id)
);

CREATE TABLE IF NOT EXISTS validation_results (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    layer INTEGER NOT NULL,
    layer_name TEXT NOT NULL,
    status TEXT NOT NULL,
    asset_sha256 TEXT,
    slot_key TEXT,
    expected_json TEXT,
    actual_json TEXT,
    message TEXT NOT NULL,
    requirement_source_json TEXT,
    confidence REAL DEFAULT 1.0,
    requires_human_confirmation INTEGER DEFAULT 0,
    FOREIGN KEY (run_id) REFERENCES validation_runs(id)
);

CREATE TABLE IF NOT EXISTS evidence_items (
    id TEXT PRIMARY KEY,
    validation_result_id TEXT NOT NULL,
    evidence_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (validation_result_id) REFERENCES validation_results(id)
);

CREATE TABLE IF NOT EXISTS human_decisions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    notes TEXT,
    asset_sha256 TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS delivery_receipts (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    delivery_package_id TEXT NOT NULL UNIQUE,
    run_id TEXT,
    brief_version TEXT,
    manifest_sha256 TEXT,
    receipt_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS integrations (
    id TEXT PRIMARY KEY,
    project_id TEXT,
    provider TEXT NOT NULL,
    config_json TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id TEXT PRIMARY KEY,
    project_id TEXT,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT,
    details_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS qc_jobs (
    job_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    phase TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    current_file TEXT DEFAULT '',
    events_json TEXT NOT NULL DEFAULT '[]',
    result_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _uid(prefix: str = "") -> str:
    val = uuid.uuid4().hex[:12]
    return f"{prefix}_{val}" if prefix else val


class EvidenceDB(StorageBackend):
    """Local-first SQLite evidence store for BriefGate."""

    def __init__(self, db_path: str | Path = ".briefgate/evidence.sqlite") -> None:
        self.db_path = Path(db_path)
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def log_audit(
        self,
        actor: str,
        action: str,
        project_id: Optional[str] = None,
        target: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> str:
        log_id = _uid("aud")
        self.conn.execute(
            "INSERT INTO audit_logs (id, project_id, actor, action, target, details_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (log_id, project_id, actor, action, target, json.dumps(details or {}), _now_iso()),
        )
        self.conn.commit()
        return log_id

    def upsert_project(
        self,
        project_id: str,
        client_name: str,
        name: str,
        deadline: Optional[str] = None,
        status: str = "Active",
    ) -> Dict[str, Any]:
        now = _now_iso()
        existing = self.conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)).fetchone()
        if existing:
            self.conn.execute(
                "UPDATE projects SET client_name = ?, name = ?, deadline = ?, status = ?, updated_at = ? WHERE id = ?",
                (client_name, name, deadline, status, now, project_id),
            )
        else:
            self.conn.execute(
                "INSERT INTO projects (id, client_name, name, deadline, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (project_id, client_name, name, deadline, status, now, now),
            )
        self.conn.commit()
        return self.get_project(project_id)  # type: ignore[return-value]

    def get_project(self, project_id: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return dict(row) if row else None

    def list_projects(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()
        return [dict(r) for r in rows]

    def save_brief_version(
        self,
        project_id: str,
        file_name: str,
        file_path: str,
        sha256: str,
        version_number: int,
        raw_text: str,
        requirements: List[Dict[str, Any]],
    ) -> str:
        now = _now_iso()
        doc_id = _uid("bdoc")
        self.conn.execute(
            "INSERT INTO brief_documents (id, project_id, file_name, file_path, sha256, uploaded_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (doc_id, project_id, file_name, file_path, sha256, now),
        )
        bv_id = _uid("bv")
        self.conn.execute(
            "INSERT INTO brief_versions (id, project_id, document_id, version_number, raw_text, summary_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (bv_id, project_id, doc_id, version_number, raw_text, json.dumps({"count": len(requirements)}), now),
        )
        for req in requirements:
            rpk = _uid("req")
            self.conn.execute(
                "INSERT INTO requirements (id, brief_version_id, requirement_id, parsed_rule, rule_key, "
                "expected_value_json, requirement_type, confidence, status, scope_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rpk,
                    bv_id,
                    req["requirement_id"],
                    req["parsed_rule"],
                    req["rule_key"],
                    json.dumps(req["expected_value"]),
                    req["requirement_type"],
                    float(req.get("confidence", 0.85)),
                    req.get("status", "Draft"),
                    json.dumps(req.get("scope", {})),
                    now,
                ),
            )
            self.conn.execute(
                "INSERT INTO requirement_sources (id, requirement_pk, source_file, page, paragraph, excerpt) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    _uid("rsrc"),
                    rpk,
                    req.get("source_file", file_name),
                    int(req.get("page", 1)),
                    int(req.get("paragraph", 1)),
                    req.get("excerpt", ""),
                ),
            )
        self.conn.commit()
        self.log_audit("system", "brief_parsed", project_id=project_id, target=bv_id, details={"requirements": len(requirements)})
        return bv_id

    def update_requirement_status(self, requirement_id: str, status: str, reviewer: str = "Producer") -> bool:
        cur = self.conn.execute(
            "UPDATE requirements SET status = ? WHERE requirement_id = ? OR id = ?",
            (status, requirement_id, requirement_id),
        )
        self.conn.commit()
        if cur.rowcount > 0:
            self.log_audit(reviewer, "requirement_status_updated", target=requirement_id, details={"status": status})
            return True
        return False

    def save_validation_run(
        self,
        project_id: str,
        engine_version: str,
        overall_status: str,
        summary: Dict[str, Any],
        results: List[Dict[str, Any]],
        manifest_version_id: Optional[str] = None,
    ) -> str:
        now = _now_iso()
        run_id = _uid("run")
        self.conn.execute(
            "INSERT INTO validation_runs (id, project_id, manifest_version_id, engine_version, overall_status, "
            "summary_json, started_at, completed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, project_id, manifest_version_id, engine_version, overall_status, json.dumps(summary), now, now),
        )
        for res in results:
            vr_id = _uid("vres")
            self.conn.execute(
                "INSERT INTO validation_results (id, run_id, rule_id, layer, layer_name, status, asset_sha256, "
                "slot_key, expected_json, actual_json, message, requirement_source_json, confidence, "
                "requires_human_confirmation) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    vr_id,
                    run_id,
                    res["rule_id"],
                    int(res["layer"]),
                    res["layer_name"],
                    res["status"],
                    res.get("asset_sha256"),
                    res.get("slot_id"),
                    json.dumps(res.get("expected")),
                    json.dumps(res.get("actual")),
                    res["message"],
                    json.dumps(res.get("requirement_source")),
                    float(res.get("confidence", 1.0)),
                    1 if res.get("requires_human_confirmation") else 0,
                ),
            )
            if res.get("evidence"):
                self.conn.execute(
                    "INSERT INTO evidence_items (id, validation_result_id, evidence_type, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (_uid("ev"), vr_id, "rule_evidence", json.dumps(res["evidence"]), now),
                )
        self.conn.commit()
        self.log_audit("system", "validation_run_completed", project_id=project_id, target=run_id, details=summary)
        return run_id

    def record_human_decision(
        self,
        project_id: str,
        target_type: str,
        target_id: str,
        decision: str,
        reviewer: str,
        notes: str = "",
        asset_sha256: Optional[str] = None,
    ) -> Dict[str, Any]:
        now = _now_iso()
        dec_id = _uid("dec")
        self.conn.execute(
            "INSERT INTO human_decisions (id, project_id, target_type, target_id, decision, reviewer, notes, "
            "asset_sha256, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (dec_id, project_id, target_type, target_id, decision, reviewer, notes, asset_sha256, now),
        )
        self.conn.commit()
        self.log_audit(reviewer, f"human_decision:{decision}", project_id=project_id, target=target_id, details={"notes": notes})
        return {
            "decision_id": dec_id,
            "project_id": project_id,
            "target_type": target_type,
            "target_id": target_id,
            "decision": decision,
            "reviewer": reviewer,
            "notes": notes,
            "asset_sha256": asset_sha256,
            "timestamp": now,
        }

    def list_human_decisions(self, project_id: str) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM human_decisions WHERE project_id = ? ORDER BY created_at DESC",
            (project_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def save_delivery_receipt(
        self,
        project_id: str,
        delivery_package_id: str,
        receipt: Dict[str, Any],
        payload_sha256: str,
        run_id: Optional[str] = None,
        brief_version: Optional[str] = None,
        manifest_sha256: Optional[str] = None,
    ) -> str:
        rec_id = _uid("rcpt")
        self.conn.execute(
            "INSERT INTO delivery_receipts (id, project_id, delivery_package_id, run_id, brief_version, "
            "manifest_sha256, receipt_json, payload_sha256, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rec_id,
                project_id,
                delivery_package_id,
                run_id,
                str(brief_version) if brief_version is not None else None,
                manifest_sha256,
                json.dumps(receipt),
                payload_sha256,
                _now_iso(),
            ),
        )
        self.conn.commit()
        self.log_audit("system", "delivery_receipt_issued", project_id=project_id, target=delivery_package_id)
        return rec_id

    def list_tables(self) -> List[str]:
        rows = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        return [r["name"] for r in rows]

    def list_audit_logs(self, project_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        if project_id:
            rows = self.conn.execute(
                "SELECT * FROM audit_logs WHERE project_id = ? ORDER BY created_at DESC LIMIT ?",
                (project_id, limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_qc_job(
        self,
        job_id: str,
        status: str,
        phase: str,
        done: int = 0,
        total: int = 0,
        current_file: str = "",
        events: Optional[List[Dict[str, Any]]] = None,
        result: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
    ) -> None:
        now = _now_iso()
        existing = self.conn.execute("SELECT job_id FROM qc_jobs WHERE job_id = ?", (job_id,)).fetchone()
        if existing:
            self.conn.execute(
                "UPDATE qc_jobs SET status=?, phase=?, done=?, total=?, current_file=?, events_json=?, result_json=?, error=?, updated_at=? WHERE job_id=?",
                (
                    status,
                    phase,
                    done,
                    total,
                    current_file,
                    json.dumps(events or []),
                    json.dumps(result) if result is not None else None,
                    error,
                    now,
                    job_id,
                ),
            )
        else:
            self.conn.execute(
                "INSERT INTO qc_jobs (job_id, status, phase, done, total, current_file, events_json, result_json, error, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    status,
                    phase,
                    done,
                    total,
                    current_file,
                    json.dumps(events or []),
                    json.dumps(result) if result is not None else None,
                    error,
                    now,
                    now,
                ),
            )
        self.conn.commit()

    def get_qc_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM qc_jobs WHERE job_id = ?", (job_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        return {
            "job_id": d["job_id"],
            "status": d["status"],
            "phase": d["phase"],
            "done": d["done"],
            "total": d["total"],
            "current_file": d["current_file"],
            "events": json.loads(d["events_json"] or "[]"),
            "result": json.loads(d["result_json"]) if d["result_json"] else None,
            "error": d["error"],
            "created_at": d["created_at"],
            "updated_at": d["updated_at"],
        }


def _wrap_db_threadsafe(cls):
    for name, fn in list(cls.__dict__.items()):
        if callable(fn) and not name.startswith("_"):
            def _make(f):
                def _wrapped(self, *args, **kwargs):
                    with self._lock:
                        return f(self, *args, **kwargs)
                return _wrapped
            setattr(cls, name, _make(fn))

_wrap_db_threadsafe(EvidenceDB)
