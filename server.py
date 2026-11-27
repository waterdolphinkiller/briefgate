"""Local-First FastAPI REST API & 6-Screen Studio Dashboard Server (v3.1 Drag-and-Drop, Safe-Zone Preview, Persisted SSE Jobs)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel

from . import __version__
from .asset_intelligence import AssetMatcher, inspect_asset, scan_delivery_folder
from .brief_intelligence import BriefParser
from .cache import FingerprintCache
from .certificate import build_delivery_receipt, export_delivery_package, render_certificate_html
from .client_review import export_client_review_bundle, render_client_review_bundle_html
from .db import EvidenceDB
from .interfaces import EventBus
from .manifest import Manifest, list_rule_packs, validate_manifest_dict
from .qc_engine import QCEngine
from .version_engine import analyze_requirement_change_impact
from .visual_evidence import build_asset_preview_data_uri

REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_HTML = REPO_ROOT / "apps" / "dashboard" / "index.html"

app = FastAPI(
    title="BriefGate Local API v3.1",
    version=__version__,
    description="Local-First Creative Delivery Contract & Verification Platform API (Drag-and-Drop + Persisted SSE Jobs)",
)

QC_JOBS: Dict[str, Dict[str, Any]] = {}
EVENT_BUS = EventBus()


def _get_db() -> EvidenceDB:
    db_path = os.environ.get("BRIEFGATE_DB_PATH", ".briefgate/evidence.sqlite")
    return EvidenceDB(db_path)


def _get_cache() -> FingerprintCache:
    cache_path = os.environ.get("BRIEFGATE_CACHE_PATH", ".briefgate/cache.sqlite")
    return FingerprintCache(cache_path)



def _safe_upload_name(raw_name: Optional[str], fallback: str = "upload.bin") -> str:
    cleaned = (raw_name or "").replace("\\", "/")
    name = Path(cleaned).name.strip()
    if not name or name in (".", "..") or name.startswith("."):
        return fallback
    return name


def _parse_manifest_yaml_or_400(manifest_yaml: str) -> Dict[str, Any]:
    try:
        raw = yaml.safe_load(manifest_yaml)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"YAML parse error: {exc}")
    errors = validate_manifest_dict(raw)
    if errors:
        raise HTTPException(status_code=400, detail={"manifest_errors": errors})
    return raw

def _get_uploads_root() -> Path:
    root = Path(os.environ.get("BRIEFGATE_UPLOADS_DIR", ".briefgate/uploads"))
    root.mkdir(parents=True, exist_ok=True)
    return root


class BriefParseRequest(BaseModel):
    text: str
    source_name: str = "client-brief.txt"
    project_id: Optional[str] = None


class ManifestValidateRequest(BaseModel):
    manifest_yaml: str


class QCRunRequest(BaseModel):
    delivery_dir: str
    manifest_yaml: str
    enable_ocr: bool = False


class ImpactRequest(BaseModel):
    old_manifest_yaml: str
    new_manifest_yaml: str
    delivery_dir: Optional[str] = None


class DecisionRequest(BaseModel):
    project_id: str
    target_type: str = "validation_result"
    target_id: str
    decision: str
    reviewer: str = "Producer"
    notes: str = ""
    asset_sha256: Optional[str] = None


class ExportRequest(BaseModel):
    delivery_dir: str
    manifest_yaml: str
    output_dir: str = "./reports"
    enable_ocr: bool = False


class SafeZonePreviewRequest(BaseModel):
    file_path: str
    slot_id: Optional[str] = None
    manifest_yaml: Optional[str] = None


def _dispatch_qc_job(delivery_dir: str, raw_manifest: Dict[str, Any], enable_ocr: bool = False) -> Dict[str, Any]:
    job_id = f"job_{uuid.uuid4().hex[:10]}"
    init_state = {
        "job_id": job_id,
        "status": "running",
        "phase": "queued",
        "done": 0,
        "total": 0,
        "current_file": "",
        "delivery_dir": delivery_dir,
        "events": [],
        "result": None,
        "error": None,
    }
    QC_JOBS[job_id] = init_state
    db0 = _get_db()
    try:
        db0.upsert_qc_job(job_id, "running", "queued")
    finally:
        db0.close()

    def _worker() -> None:
        m = Manifest(raw_manifest)
        cache = _get_cache()
        dbw = _get_db()
        try:
            def _progress(phase: str, done: int, total: int, fname: str) -> None:
                job = QC_JOBS[job_id]
                job["phase"] = phase
                job["done"] = done
                job["total"] = total
                job["current_file"] = fname
                job["events"].append({"phase": phase, "done": done, "total": total, "file": fname})
                dbw.upsert_qc_job(job_id, "running", phase, done, total, fname, job["events"])

            report = QCEngine(event_bus=EVENT_BUS).run_on_folder(
                delivery_dir, m, enable_ocr=enable_ocr, cache=cache, progress_cb=_progress
            )
            receipt = build_delivery_receipt(m, report)
            payload = {"report": report.to_dict(), "receipt": receipt}
            QC_JOBS[job_id]["status"] = "completed"
            QC_JOBS[job_id]["result"] = payload
            pid = m.project.get("id", "UNKNOWN")
            dbw.upsert_project(pid, m.project.get("client", "Client"), m.project.get("name", "Campaign"), m.project.get("deadline"))
            dbw.save_validation_run(pid, __version__, report.overall_status.value, report.inventory, [r.to_dict() for r in report.results])
            dbw.upsert_qc_job(job_id, "completed", "done", QC_JOBS[job_id]["done"], QC_JOBS[job_id]["total"], "", QC_JOBS[job_id]["events"], result=payload)
        except Exception as exc:
            QC_JOBS[job_id]["status"] = "failed"
            QC_JOBS[job_id]["error"] = str(exc)
            dbw.upsert_qc_job(job_id, "failed", "error", events=QC_JOBS[job_id]["events"], error=str(exc))
        finally:
            cache.close()
            dbw.close()

    threading.Thread(target=_worker, daemon=True).start()
    return {"job_id": job_id, "status": "running", "delivery_dir": delivery_dir, "stream_url": f"/api/qc/jobs/{job_id}/stream"}


@app.get("/", response_class=HTMLResponse)
def serve_dashboard() -> HTMLResponse:
    if not DASHBOARD_HTML.exists():
        return HTMLResponse("<h1>BriefGate Dashboard not found</h1>", status_code=404)
    return HTMLResponse(DASHBOARD_HTML.read_text(encoding="utf-8"))


@app.get("/api/health")
def health() -> Dict[str, Any]:
    return {"status": "ok", "engine": "briefgate-core-v3", "version": __version__, "mode": "local-first"}


@app.get("/api/rule-packs")
def api_rule_packs() -> Dict[str, Any]:
    return {"rule_packs": list_rule_packs()}


@app.get("/api/projects")
def api_list_projects() -> Dict[str, Any]:
    db = _get_db()
    try:
        return {"projects": db.list_projects(), "audit_logs": db.list_audit_logs(limit=25)}
    finally:
        db.close()


@app.post("/api/brief/parse")
def api_parse_brief(req: BriefParseRequest) -> Dict[str, Any]:
    parser = BriefParser()
    parsed = parser.parse_text(req.text, source_name=req.source_name)
    data = parsed.to_dict()
    data["raw_text"] = parsed.raw_text
    data["suggested_manifest_yaml"] = yaml.safe_dump(
        parsed.suggested_manifest, sort_keys=False, allow_unicode=True
    )
    EVENT_BUS.emit("brief.parsed", {"source": req.source_name, "requirements": len(parsed.requirements)})
    if req.project_id:
        db = _get_db()
        try:
            db.upsert_project(
                req.project_id,
                parsed.project_meta.get("client", "Client"),
                parsed.project_meta.get("name", "Campaign"),
                parsed.project_meta.get("deadline"),
            )
            db.save_brief_version(
                req.project_id,
                req.source_name,
                req.source_name,
                parsed.sha256,
                1,
                parsed.raw_text,
                data["requirements"],
            )
        finally:
            db.close()
    return data


@app.post("/api/brief/upload")
async def api_upload_brief(file: UploadFile = File(...)) -> Dict[str, Any]:
    """Accept dragged-and-dropped PDF, DOCX, XLSX, CSV, TXT, or EML client brief locally."""
    sess_dir = _get_uploads_root() / f"brief_{uuid.uuid4().hex[:8]}"
    sess_dir.mkdir(parents=True, exist_ok=True)
    safe_name = _safe_upload_name(file.filename, "brief.txt")
    dest = sess_dir / safe_name
    content = await file.read()
    dest.write_bytes(content)

    parsed = BriefParser().parse_file(dest)
    data = parsed.to_dict()
    data["raw_text"] = parsed.raw_text
    data["suggested_manifest_yaml"] = yaml.safe_dump(
        parsed.suggested_manifest, sort_keys=False, allow_unicode=True
    )
    EVENT_BUS.emit("brief.parsed", {"source": safe_name, "requirements": len(parsed.requirements)})
    return data


@app.post("/api/manifest/validate")
def api_validate_manifest(req: ManifestValidateRequest) -> Dict[str, Any]:
    try:
        raw = yaml.safe_load(req.manifest_yaml)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"YAML parse error: {exc}")
    errors = validate_manifest_dict(raw)
    if errors:
        return {"valid": False, "errors": errors, "slots": []}
    m = Manifest(raw)
    return {
        "valid": True,
        "errors": [],
        "manifest_sha256": m.sha256,
        "matrix_stats": m.matrix_stats,
        "rule_pack_versions": m.rule_pack_versions,
        "slots": [s.to_dict() for s in m.slots],
    }


@app.post("/api/qc/run")
def api_run_qc(req: QCRunRequest) -> Dict[str, Any]:
    if not Path(req.delivery_dir).exists():
        raise HTTPException(status_code=404, detail=f"Delivery folder not found: {req.delivery_dir}")
    raw = _parse_manifest_yaml_or_400(req.manifest_yaml)
    m = Manifest(raw)
    cache = _get_cache()
    try:
        report = QCEngine(event_bus=EVENT_BUS).run_on_folder(req.delivery_dir, m, enable_ocr=req.enable_ocr, cache=cache)
    finally:
        cache.close()
    receipt = build_delivery_receipt(m, report)

    db = _get_db()
    try:
        pid = m.project.get("id", "UNKNOWN")
        db.upsert_project(pid, m.project.get("client", "Client"), m.project.get("name", "Campaign"), m.project.get("deadline"))
        db.save_validation_run(pid, __version__, report.overall_status.value, report.inventory, [r.to_dict() for r in report.results])
    finally:
        db.close()

    return {"report": report.to_dict(), "receipt": receipt}


@app.post("/api/qc/jobs")
def api_create_qc_job(req: QCRunRequest) -> Dict[str, Any]:
    if not Path(req.delivery_dir).exists():
        raise HTTPException(status_code=404, detail=f"Delivery folder not found: {req.delivery_dir}")
    raw = _parse_manifest_yaml_or_400(req.manifest_yaml)
    return _dispatch_qc_job(req.delivery_dir, raw, enable_ocr=req.enable_ocr)


@app.post("/api/qc/upload-and-run")
async def api_upload_and_run_qc(
    files: List[UploadFile] = File(...),
    manifest_yaml: str = Form(...),
    enable_ocr: bool = Form(False),
) -> Dict[str, Any]:
    """Accept drag-and-drop media files or folders locally and dispatch a background SSE QC job."""
    raw = _parse_manifest_yaml_or_400(manifest_yaml)

    sess_dir = _get_uploads_root() / f"drop_{uuid.uuid4().hex[:8]}"
    sess_dir.mkdir(parents=True, exist_ok=True)
    saved = 0
    for uf in files:
        if not uf.filename:
            continue
        safe_name = _safe_upload_name(uf.filename, "")
        if not safe_name:
            continue
        dest = sess_dir / safe_name
        with dest.open("wb") as out_fh:
            shutil.copyfileobj(uf.file, out_fh)
        saved += 1

    if saved == 0:
        raise HTTPException(status_code=400, detail="No valid media files uploaded.")

    return _dispatch_qc_job(str(sess_dir), raw, enable_ocr=enable_ocr)


@app.get("/api/qc/jobs/{job_id}")
def api_get_qc_job(job_id: str) -> Dict[str, Any]:
    job = QC_JOBS.get(job_id)
    if job:
        return job
    db = _get_db()
    try:
        persisted = db.get_qc_job(job_id)
    finally:
        db.close()
    if not persisted:
        raise HTTPException(status_code=404, detail="Job not found")
    return persisted


@app.get("/api/qc/jobs/{job_id}/stream")
async def api_stream_qc_job(job_id: str) -> StreamingResponse:
    if job_id not in QC_JOBS:
        db = _get_db()
        try:
            persisted = db.get_qc_job(job_id)
        finally:
            db.close()
        if not persisted:
            raise HTTPException(status_code=404, detail="Job not found")
        QC_JOBS[job_id] = persisted

    async def event_gen():
        cursor = 0
        while True:
            job = QC_JOBS[job_id]
            events = job["events"]
            while cursor < len(events):
                yield f"data: {json.dumps(events[cursor])}\n\n"
                cursor += 1
            if job["status"] in ("completed", "failed"):
                yield f"data: {json.dumps({'status': job['status'], 'done': job['done'], 'total': job['total']})}\n\n"
                break
            await asyncio.sleep(0.1)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


@app.post("/api/preview/safezone")
def api_preview_safezone(req: SafeZonePreviewRequest) -> Dict[str, Any]:
    """Generate an on-demand Safe-Zone Red-Mask Overlay preview image for any local asset."""
    p = Path(req.file_path)
    if not p.exists() or not p.is_file():
        raise HTTPException(status_code=404, detail=f"Asset file not found: {req.file_path}")
    slot = None
    if req.manifest_yaml and req.slot_id:
        try:
            m = Manifest(_parse_manifest_yaml_or_400(req.manifest_yaml))
            slot = m.get_slot(req.slot_id)
        except Exception:
            slot = None
    meta = inspect_asset(p, enable_ocr=False, extract_keyframes=False)
    uri = build_asset_preview_data_uri(meta, slot=slot, max_dim=440)
    return {
        "file_name": meta.file_name,
        "media_type": meta.media_type,
        "preview_uri": uri,
        "slot_id": slot.id if slot else None,
        "platform": slot.platform if slot else None,
    }


@app.post("/api/impact/analyze")
def api_impact(req: ImpactRequest) -> Dict[str, Any]:
    m_old = Manifest(_parse_manifest_yaml_or_400(req.old_manifest_yaml))
    m_new = Manifest(_parse_manifest_yaml_or_400(req.new_manifest_yaml))
    assets = scan_delivery_folder(req.delivery_dir) if (req.delivery_dir and Path(req.delivery_dir).exists()) else []
    matches = AssetMatcher().match_assets(assets, m_old.slots) if assets else []
    res = analyze_requirement_change_impact(m_old, m_new, assets=assets, matches=matches)
    EVENT_BUS.emit("impact.analyzed", {"total_changes": res["total_changes"]})
    return res


@app.post("/api/decisions")
def api_record_decision(req: DecisionRequest) -> Dict[str, Any]:
    db = _get_db()
    try:
        return db.record_human_decision(
            req.project_id,
            req.target_type,
            req.target_id,
            req.decision,
            req.reviewer,
            req.notes,
            req.asset_sha256,
        )
    finally:
        db.close()


@app.post("/api/delivery/export")
def api_export_delivery(req: ExportRequest) -> Dict[str, Any]:
    if not Path(req.delivery_dir).exists():
        raise HTTPException(status_code=404, detail=f"Delivery folder not found: {req.delivery_dir}")
    m = Manifest(_parse_manifest_yaml_or_400(req.manifest_yaml))
    cache = _get_cache()
    try:
        report = QCEngine(event_bus=EVENT_BUS).run_on_folder(req.delivery_dir, m, enable_ocr=req.enable_ocr, cache=cache)
    finally:
        cache.close()
    db = _get_db()
    try:
        decisions = db.list_human_decisions(m.project.get("id", "UNKNOWN"))
        receipt = build_delivery_receipt(m, report, human_decisions=decisions)
        outputs = export_delivery_package(receipt, req.output_dir, include_pdf=True)
        review_html = export_client_review_bundle(m, report, receipt, Path(req.output_dir) / "client-review-bundle.html")
        outputs["client_review_html"] = str(review_html)
        db.save_delivery_receipt(
            m.project.get("id", "UNKNOWN"),
            receipt["delivery_package_id"],
            receipt,
            receipt["integrity_digest"]["payload_sha256"],
            brief_version=m.brief.get("version"),
            manifest_sha256=m.sha256,
        )
    finally:
        db.close()
    EVENT_BUS.emit("receipt.issued", {"delivery_package_id": receipt["delivery_package_id"]})
    return {
        "delivery_package_id": receipt["delivery_package_id"],
        "outputs": outputs,
        "receipt": receipt,
        "certificate_html": render_certificate_html(receipt),
    }


@app.post("/api/delivery/review-bundle")
def api_export_review_bundle(req: ExportRequest) -> Dict[str, Any]:
    if not Path(req.delivery_dir).exists():
        raise HTTPException(status_code=404, detail=f"Delivery folder not found: {req.delivery_dir}")
    m = Manifest(_parse_manifest_yaml_or_400(req.manifest_yaml))
    cache = _get_cache()
    try:
        report = QCEngine(event_bus=EVENT_BUS).run_on_folder(req.delivery_dir, m, enable_ocr=req.enable_ocr, cache=cache)
    finally:
        cache.close()
    receipt = build_delivery_receipt(m, report)
    out_html = export_client_review_bundle(m, report, receipt, Path(req.output_dir) / "client-review-bundle.html")
    return {"delivery_package_id": receipt["delivery_package_id"], "review_bundle_html": str(out_html)}


@app.post("/api/delivery/review-bundle/download")
def api_download_review_bundle(req: ExportRequest) -> Response:
    """Return a single-file Zero-Upload Client Review HTML Bundle directly as a browser download."""
    if not Path(req.delivery_dir).exists():
        raise HTTPException(status_code=404, detail=f"Delivery folder not found: {req.delivery_dir}")
    m = Manifest(_parse_manifest_yaml_or_400(req.manifest_yaml))
    cache = _get_cache()
    try:
        report = QCEngine(event_bus=EVENT_BUS).run_on_folder(req.delivery_dir, m, enable_ocr=req.enable_ocr, cache=cache)
    finally:
        cache.close()
    receipt = build_delivery_receipt(m, report)
    html_str = render_client_review_bundle_html(m, report, receipt)
    fname = f"client-review-{receipt['delivery_package_id']}.html"
    return Response(
        content=html_str,
        media_type="text/html; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.post("/api/demo/run")
def api_run_live_demo() -> Dict[str, Any]:
    """Generate a lightweight local US Demo Campaign (3 assets with intentional defects) and start a live SSE QC job."""
    from PIL import Image, ImageDraw

    demo_dir = _get_uploads_root() / "live_us_demo"
    demo_dir.mkdir(parents=True, exist_ok=True)

    # 1. Valid 1080x1080 RGB PNG (Google PMax)
    ok_png = demo_dir / "google_pmax_1x1_bfcm_v1.png"
    if not ok_png.exists():
        im = Image.new("RGB", (1080, 1080), (24, 78, 59))
        d = ImageDraw.Draw(im)
        d.rectangle([90, 90, 990, 990], fill=(255, 255, 255))
        d.text((180, 260), "BLACK FRIDAY $29.99", fill=(15, 23, 42))
        d.text((180, 340), "CODE: BFCM40", fill=(15, 23, 42))
        im.save(ok_png)

    # 2. Intentional CMYK JPG defect (Meta Feed 4:5)
    bad_cmyk = demo_dir / "meta_feed_4x5_bfcm_v1.jpg"
    if not bad_cmyk.exists():
        Image.new("CMYK", (1080, 1350), (0, 110, 220, 10)).save(bad_cmyk, format="JPEG")

    # 3. Intentional wrong promo code & price SRT (TikTok)
    bad_srt = demo_dir / "tiktok_9x16_en_bfcm_v1.srt"
    bad_srt.write_text(
        "1\n00:00:00,500 --> 00:00:04,500\nBlack Friday Deal $39.99!\n\n"
        "2\n00:00:05,000 --> 00:00:11,000\nUse code BFCM25 before 12/01/2026.\n",
        encoding="utf-8",
    )

    demo_manifest_yaml = """manifest_version: "1.0"
project:
  id: "US-BFCM-DEMO-2026"
  client: "Acme DTC (US)"
  name: "US Black Friday Demo Campaign"
brief:
  version: 1
  source: "us-bfcm-demo-brief.txt"
cross_asset_rules:
  expected_price: "$29.99"
  expected_promo_code: "BFCM40"
  expected_campaign_date: "12/01/2026"
  require_consistent_entities: true
delivery:
  slots:
    - id: "tiktok-9x16"
      type: "video"
      platform: "TikTok"
      market: "US"
      language: "en-US"
      rule_pack: "tiktok/in-feed"
      required: true
      count: 1
      requirements:
        duration:
          max_seconds: 15
    - id: "meta-feed-4x5"
      type: "image"
      platform: "Meta"
      market: "US"
      language: "en-US"
      required: true
      count: 1
      requirements:
        format:
          allowed: ["jpg", "png"]
        aspect_ratio:
          value: "4:5"
        color_mode:
          allowed: ["RGB", "RGBA"]
    - id: "google-pmax-1x1"
      type: "image"
      platform: "Google Ads"
      market: "US"
      language: "en-US"
      rule_pack: "google-ads/pmax"
      required: true
      count: 1
approval:
  human_review_required: true
  ai_results_require_confirmation: true
"""
    raw = yaml.safe_load(demo_manifest_yaml)
    job = _dispatch_qc_job(str(demo_dir), raw, enable_ocr=False)
    job["manifest_yaml"] = demo_manifest_yaml
    return job
