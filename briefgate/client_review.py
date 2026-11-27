"""Zero-Upload Interactive Client Review HTML Bundle Generator.

Produces a single self-contained offline HTML review file embedding:
- Compressed base64 asset previews with platform Safe-Zone Overlays
- 6-state QC evidence & traceable Requirement Sources
- Interactive per-asset Approve / Request Changes / Exception controls + comments
- One-click export of `client-approval-receipt.json` with SHA-256 integrity digest
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Dict

from .manifest import Manifest
from .qc_engine import QCRunReport
from .visual_evidence import build_asset_preview_data_uri, resolve_safe_zone


def render_client_review_bundle_html(
    manifest: Manifest,
    report: QCRunReport,
    receipt: Dict[str, Any],
) -> str:
    slot_by_id = {s.id: s for s in manifest.slots}
    match_by_path = {m.asset_path: m for m in report.matches}

    cards_data = []
    for asset in report.assets:
        mt = match_by_path.get(asset.file_path)
        slot = slot_by_id.get(mt.slot_id) if (mt and mt.slot_id) else None
        preview_uri = build_asset_preview_data_uri(asset, slot=slot, max_dim=360)
        sz = resolve_safe_zone(slot)
        asset_results = [r.to_dict() for r in report.results if r.asset_path == asset.file_path]
        status_counts = {"PASS": 0, "FAIL": 0, "WARNING": 0, "REVIEW_REQUIRED": 0}
        for r in asset_results:
            st = r["status"]
            if st in status_counts:
                status_counts[st] += 1
        cards_data.append(
            {
                "file_name": asset.file_name,
                "sha256": asset.sha256,
                "media_type": asset.media_type,
                "dimensions": f"{asset.width}x{asset.height}" if asset.width and asset.height else "-",
                "duration": round(asset.duration_seconds, 2) if asset.duration_seconds else None,
                "slot_id": slot.id if slot else "Unassigned",
                "platform": slot.platform if slot else "-",
                "safe_zone": sz,
                "preview_uri": preview_uri,
                "status_counts": status_counts,
                "results": asset_results,
            }
        )

    bundle_meta = {
        "delivery_package_id": receipt["delivery_package_id"],
        "project": manifest.project,
        "brief": manifest.brief,
        "manifest_sha256": manifest.sha256,
        "overall_status": report.overall_status.value,
        "missing_slot_ids": report.inventory.get("missing_slot_ids", []),
        "cards": cards_data,
    }
    safe_json = json.dumps(bundle_meta, ensure_ascii=False).replace("</", "<\\/")

    proj = manifest.project
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>BriefGate Client Review — {html.escape(str(proj.get('name', 'Campaign')))}</title>
<style>
  :root {{
    --bg: #f6f5f1; --card: #ffffff; --ink: #16181d; --muted: #5b616e; --border: #dcd8ce;
    --accent: #184e3b; --pass: #166534; --pass-bg: #dcfce7; --fail: #991b1b; --fail-bg: #fee2e2;
    --warn: #92400e; --warn-bg: #fef3c7; --rev: #5b21b6; --rev-bg: #ede9fe;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--ink); line-height: 1.5; }}
  header {{ background: var(--card); border-bottom: 1px solid var(--border); padding: 20px 32px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 14px; }}
  header h1 {{ margin: 0; font-size: 20px; }}
  .sub {{ font-size: 12.5px; color: var(--muted); }}
  .container {{ max-width: 1180px; margin: 24px auto; padding: 0 24px 60px; }}
  .bar {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 16px 20px; display: flex; gap: 12px; align-items: center; justify-content: space-between; flex-wrap: wrap; margin-bottom: 22px; }}
  input[type="text"] {{ padding: 8px 12px; border: 1px solid var(--border); border-radius: 7px; font-size: 13px; }}
  .btn {{ border: 1px solid var(--accent); background: var(--accent); color: #fff; padding: 9px 16px; border-radius: 7px; font-weight: 600; font-size: 13px; cursor: pointer; }}
  .btn-ghost {{ background: #fff; color: var(--ink); border-color: var(--border); }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 18px; }}
  .asset-card {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; overflow: hidden; display: flex; flex-direction: column; }}
  .preview {{ background: #111318; min-height: 210px; display: flex; align-items: center; justify-content: center; padding: 12px; position: relative; }}
  .preview img {{ max-width: 100%; max-height: 280px; border-radius: 6px; }}
  .body {{ padding: 16px; display: flex; flex-direction: column; gap: 10px; flex: 1; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; }}
  .b-PASS {{ background: var(--pass-bg); color: var(--pass); }}
  .b-FAIL {{ background: var(--fail-bg); color: var(--fail); }}
  .b-WARNING {{ background: var(--warn-bg); color: var(--warn); }}
  .b-REVIEW_REQUIRED {{ background: var(--rev-bg); color: var(--rev); }}
  .rules {{ font-size: 12px; max-height: 140px; overflow-y: auto; border-top: 1px solid var(--border); padding-top: 8px; }}
  .rule-row {{ margin-bottom: 6px; }}
  .decision-row {{ display: flex; gap: 6px; margin-top: auto; padding-top: 10px; border-top: 1px solid var(--border); }}
  .d-btn {{ flex: 1; padding: 7px 8px; border-radius: 6px; border: 1px solid var(--border); background: #fff; cursor: pointer; font-size: 12px; font-weight: 600; }}
  .d-btn.active-APPROVED {{ background: var(--pass); color: #fff; border-color: var(--pass); }}
  .d-btn.active-REJECTED {{ background: var(--fail); color: #fff; border-color: var(--fail); }}
  .d-btn.active-EXCEPTION_GRANTED {{ background: var(--rev); color: #fff; border-color: var(--rev); }}
  textarea.note {{ width: 100%; min-height: 54px; border: 1px solid var(--border); border-radius: 6px; padding: 7px; font-size: 12px; font-family: inherit; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>BriefGate Zero-Upload Client Review</h1>
    <div class="sub">Project: <strong>{html.escape(str(proj.get('name', '')))}</strong> ({html.escape(str(proj.get('client', '')))}) · Package: <code>{html.escape(str(receipt['delivery_package_id']))}</code></div>
  </div>
  <div style="display:flex;gap:8px;align-items:center;"><button class="d-btn" style="flex:none;padding:4px 9px;" onclick="toggleReviewLang()" id="rev-lang-btn">中文</button><span class="badge b-{html.escape(report.overall_status.value)}">QC: {html.escape(report.overall_status.value)}</span></div>
</header>
<div class="container">
  <div class="bar">
    <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
      <label class="sub">Reviewer Name:</label>
      <input type="text" id="reviewer-name" placeholder="e.g. Sarah Chen (Brand Lead)" style="width:240px;" />
      <span id="decision-count" class="sub">0 / 0 reviewed</span>
    </div>
    <button class="btn" onclick="exportSignedReceipt()">Export Signed Approval Receipt (.json)</button>
  </div>
  <div id="missing-banner"></div>
  <div id="cards" class="grid"></div>
</div>
<script>
function esc(v) {{
  return String(v == null ? '' : v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}}
const BUNDLE = {safe_json};
const decisions = {{}};

if (BUNDLE.missing_slot_ids && BUNDLE.missing_slot_ids.length) {{
  document.getElementById('missing-banner').innerHTML =
    `<div class="bar" style="border-color:#fca5a5;background:#fef2f2;color:#991b1b;"><strong>Missing Required Deliverable Slots:</strong> <code>${{BUNDLE.missing_slot_ids.map(esc).join(', ')}}</code></div>`;
}}

function setDecision(sha, choice) {{
  decisions[sha] = decisions[sha] || {{}};
  decisions[sha].decision = choice;
  renderCards();
}}

function setNote(sha, val) {{
  decisions[sha] = decisions[sha] || {{}};
  decisions[sha].notes = val;
}}

function renderCards() {{
  const root = document.getElementById('cards');
  root.innerHTML = BUNDLE.cards.map(c => {{
    const dec = (decisions[c.sha256] || {{}}).decision || '';
    const note = (decisions[c.sha256] || {{}}).notes || '';
    const prev = c.preview_uri
      ? `<img src="${{c.preview_uri}}" alt="${{esc(c.file_name)}}" />`
      : `<div style="color:#94a3b8;font-size:12px;">No visual preview (${{esc(c.media_type)}})</div>`;
    const ruleRows = c.results.map(r =>
      `<div class="rule-row"><span class="badge b-${{esc(r.status)}}">${{esc(r.status)}}</span> <strong>${{esc(r.rule_id)}}</strong>: ${{esc(r.message)}}</div>`
    ).join('') || '<div class="sub">No rules evaluated.</div>';
    return `
      <div class="asset-card">
        <div class="preview">${{prev}}</div>
        <div class="body">
          <div>
            <strong>${{esc(c.file_name)}}</strong>
            <div class="sub">Slot: <code>${{esc(c.slot_id)}}</code> · ${{esc(c.platform)}} · ${{esc(c.dimensions)}} ${{c.duration ? '· ' + c.duration + 's' : ''}}</div>
            <div class="sub">SHA-256: <code>${{esc(c.sha256.slice(0, 16))}}...</code></div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <span class="badge b-PASS">PASS ${{c.status_counts.PASS}}</span>
            <span class="badge b-FAIL">FAIL ${{c.status_counts.FAIL}}</span>
            <span class="badge b-WARNING">WARN ${{c.status_counts.WARNING}}</span>
            <span class="badge b-REVIEW_REQUIRED">REVIEW ${{c.status_counts.REVIEW_REQUIRED}}</span>
          </div>
          <div class="rules">${{ruleRows}}</div>
          <textarea class="note" placeholder="Optional feedback or exception reason..." oninput="setNote('${{c.sha256}}', this.value)">${{esc(note)}}</textarea>
          <div class="decision-row">
            <button class="d-btn ${{dec==='APPROVED'?'active-APPROVED':''}}" onclick="setDecision('${{c.sha256}}','APPROVED')">Approve</button>
            <button class="d-btn ${{dec==='REJECTED'?'active-REJECTED':''}}" onclick="setDecision('${{c.sha256}}','REJECTED')">Reject</button>
            <button class="d-btn ${{dec==='EXCEPTION_GRANTED'?'active-EXCEPTION_GRANTED':''}}" onclick="setDecision('${{c.sha256}}','EXCEPTION_GRANTED')">Exception</button>
          </div>
        </div>
      </div>`;
  }}).join('');
  const reviewed = Object.values(decisions).filter(d => d.decision).length;
  document.getElementById('decision-count').textContent = `${{reviewed}} / ${{BUNDLE.cards.length}} reviewed`;
}}

function sha256Fallback(ascii) {{
  function rightRotate(v, a) {{ return (v >>> a) | (v << (32 - a)); }}
  const maxWord = Math.pow(2, 32);
  let result = '';
  const words = [], asciiBitLength = ascii.length * 8;
  let hash = [], k = [], primeCounter = 0;
  const isComposite = {{}};
  for (let candidate = 2; primeCounter < 64; candidate++) {{
    if (!isComposite[candidate]) {{
      for (let i = 0; i < 313; i += candidate) isComposite[i] = candidate;
      hash[primeCounter] = (Math.pow(candidate, 0.5) * maxWord) | 0;
      k[primeCounter++] = (Math.pow(candidate, 1 / 3) * maxWord) | 0;
    }}
  }}
  ascii += '\x80';
  while (ascii.length % 64 - 56) ascii += '\x00';
  for (let i = 0; i < ascii.length; i++) {{
    const j = ascii.charCodeAt(i);
    words[i >> 2] |= j << ((3 - i) % 4) * 8;
  }}
  words[words.length] = ((asciiBitLength / maxWord) | 0);
  words[words.length] = (asciiBitLength);
  for (let j = 0; j < words.length;) {{
    const w = words.slice(j, j += 16), oldHash = hash.slice(0);
    hash = hash.slice(0, 8);
    for (let i = 0; i < 64; i++) {{
      const w15 = w[i - 15], w2 = w[i - 2];
      const a = hash[0], e = hash[4];
      const temp1 = hash[7] + (rightRotate(e, 6) ^ rightRotate(e, 11) ^ rightRotate(e, 25)) + ((e & hash[5]) ^ ((~e) & hash[6])) + k[i]
        + (w[i] = (i < 16) ? w[i] : (w[i - 16] + (rightRotate(w15, 7) ^ rightRotate(w15, 18) ^ (w15 >>> 3)) + w[i - 7] + (rightRotate(w2, 17) ^ rightRotate(w2, 19) ^ (w2 >>> 10))) | 0);
      const temp2 = (rightRotate(a, 2) ^ rightRotate(a, 13) ^ rightRotate(a, 22)) + ((a & hash[1]) ^ (a & hash[2]) ^ (hash[1] & hash[2]));
      hash = [(temp1 + temp2) | 0].concat(hash);
      hash[4] = (hash[4] + temp1) | 0;
    }}
    for (let i = 0; i < 8; i++) hash[i] = (hash[i] + oldHash[i]) | 0;
  }}
  for (let i = 0; i < 8; i++) {{
    for (let j = 3; j + 1; j--) {{
      const b = (hash[i] >> (j * 8)) & 255;
      result += ((b < 16) ? 0 : '') + b.toString(16);
    }}
  }}
  return result;
}}

async function sha256Hex(str) {{
  const bytes = new TextEncoder().encode(str);
  if (window.crypto && window.crypto.subtle) {{
    const buf = await window.crypto.subtle.digest('SHA-256', bytes);
    return Array.from(new Uint8Array(buf)).map(b => b.toString(16).padStart(2, '0')).join('');
  }}
  let bin = '';
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return sha256Fallback(bin);
}}

async function exportSignedReceipt() {{
  const reviewer = document.getElementById('reviewer-name').value.trim() || 'Client Reviewer';
  const payload = {{
    approval_receipt_version: "1.0",
    delivery_package_id: BUNDLE.delivery_package_id,
    manifest_sha256: BUNDLE.manifest_sha256,
    reviewer: reviewer,
    signed_at: new Date().toISOString(),
    decisions: BUNDLE.cards.map(c => ({{
      file_name: c.file_name,
      slot_id: c.slot_id,
      asset_sha256: c.sha256,
      decision: (decisions[c.sha256] || {{}}).decision || "PENDING",
      notes: (decisions[c.sha256] || {{}}).notes || ""
    }}))
  }};
  const digest = await sha256Hex(JSON.stringify(payload));
  payload.integrity_sha256 = digest;
  const blob = new Blob([JSON.stringify(payload, null, 2)], {{ type: 'application/json' }});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `client-approval-${{BUNDLE.delivery_package_id}}.json`;
  a.click();
}}

let REV_LANG = 'en';
function toggleReviewLang() {{
  REV_LANG = REV_LANG === 'en' ? 'zh' : 'en';
  document.getElementById('rev-lang-btn').textContent = REV_LANG === 'en' ? '中文' : 'EN';
  document.querySelector('header h1').textContent = REV_LANG === 'en' ? 'BriefGate Zero-Upload Client Review' : 'BriefGate 零上传离线客户审阅包';
  document.querySelector('.bar .btn').textContent = REV_LANG === 'en' ? 'Export Signed Approval Receipt (.json)' : '导出带签名审批回执 (.json)';
}}
renderCards();
</script>
</body>
</html>"""


def export_client_review_bundle(
    manifest: Manifest,
    report: QCRunReport,
    receipt: Dict[str, Any],
    output_html: str | Path,
) -> Path:
    out = Path(output_html)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_client_review_bundle_html(manifest, report, receipt), encoding="utf-8")
    return out
