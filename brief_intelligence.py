"""Module 01: Brief Intelligence — Multi-Format Client Brief Parser with Requirement Evidence & Conflict Detection."""

from __future__ import annotations

import csv
import email
import hashlib
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .models import RequirementEvidence, RequirementStatus, RequirementType


@dataclass
class BriefConflict:
    rule_key: str
    requirement_ids: List[str]
    values: List[Any]
    description: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rule_key": self.rule_key,
            "requirement_ids": self.requirement_ids,
            "values": self.values,
            "description": self.description,
        }


@dataclass
class ParsedBrief:
    source_file: str
    sha256: str
    raw_text: str
    project_meta: Dict[str, Any] = field(default_factory=dict)
    requirements: List[RequirementEvidence] = field(default_factory=list)
    conflicts: List[BriefConflict] = field(default_factory=list)
    suggested_manifest: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_file": self.source_file,
            "sha256": self.sha256,
            "project_meta": self.project_meta,
            "requirements": [r.to_dict() for r in self.requirements],
            "conflicts": [c.to_dict() for c in self.conflicts],
            "suggested_manifest": self.suggested_manifest,
        }


def _extract_segments(file_path: Path) -> Tuple[str, List[Tuple[int, int, str]]]:
    """Return (full_text, list of (page, paragraph, text))."""
    ext = file_path.suffix.lower()
    segments: List[Tuple[int, int, str]] = []

    if ext == ".pdf":
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(file_path))
            for page_idx, page in enumerate(reader.pages, start=1):
                text = page.extract_text() or ""
                for p_idx, para in enumerate([p.strip() for p in re.split(r"\n+", text) if p.strip()], start=1):
                    segments.append((page_idx, p_idx, para))
        except Exception as exc:
            raise ValueError(f"Unreadable or corrupt PDF brief '{file_path.name}': {exc}") from exc

    elif ext == ".docx":
        try:
            import docx

            doc = docx.Document(str(file_path))
        except Exception as exc:
            raise ValueError(f"Unreadable or corrupt DOCX brief '{file_path.name}': {exc}") from exc
        p_idx = 0
        for p in doc.paragraphs:
            if p.text.strip():
                p_idx += 1
                segments.append((1, p_idx, p.text.strip()))
        for table in doc.tables:
            for row in table.rows:
                line = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if line:
                    p_idx += 1
                    segments.append((1, p_idx, line))

    elif ext in (".xlsx", ".xlsm"):
        try:
            import openpyxl

            wb = openpyxl.load_workbook(str(file_path), data_only=True)
        except Exception as exc:
            raise ValueError(f"Unreadable or corrupt XLSX brief '{file_path.name}': {exc}") from exc
        for sheet_idx, sheet_name in enumerate(wb.sheetnames, start=1):
            ws = wb[sheet_name]
            for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
                if cells:
                    segments.append((sheet_idx, row_idx, f"[{sheet_name}] " + " | ".join(cells)))

    elif ext == ".csv":
        with file_path.open("r", encoding="utf-8", errors="replace") as fh:
            for row_idx, row in enumerate(csv.reader(fh), start=1):
                cells = [c.strip() for c in row if c.strip()]
                if cells:
                    segments.append((1, row_idx, " | ".join(cells)))

    elif ext == ".eml":
        raw = file_path.read_text(encoding="utf-8", errors="replace")
        msg = email.message_from_string(raw)
        body = ""
        if msg.is_multipart():
            html_fallback = ""
            for part in msg.walk():
                ctype = part.get_content_type()
                payload = part.get_payload(decode=True)
                if not payload:
                    continue
                decoded = payload.decode("utf-8", errors="replace")
                if ctype == "text/plain":
                    body += decoded + "\n"
                elif ctype == "text/html":
                    html_fallback += re.sub(r"<[^>]+>", " ", decoded) + "\n"
            if not body.strip() and html_fallback.strip():
                body = html_fallback
        else:
            payload = msg.get_payload(decode=True)
            body = payload.decode("utf-8", errors="replace") if payload else str(msg.get_payload())
        header_line = f"Subject: {msg.get('Subject', '')} | From: {msg.get('From', '')}"
        segments.append((1, 1, header_line))
        for p_idx, para in enumerate([p.strip() for p in re.split(r"\n+", body) if p.strip()], start=2):
            segments.append((1, p_idx, para))

    else:
        text = file_path.read_text(encoding="utf-8", errors="replace")
        for p_idx, para in enumerate([p.strip() for p in re.split(r"\n+", text) if p.strip()], start=1):
            segments.append((1, p_idx, para))

    full_text = "\n".join(seg[2] for seg in segments)
    return full_text, segments


class BriefParser:
    """Extracts traceable RequirementEvidence and generates draft CDM manifests.

    Supports deterministic rule extraction out of the box plus an optional
    BYO-LLM hook (`llm_extractor`) whose outputs are always marked Draft/AI-Assisted
    so unconfirmed AI interpretations never auto-activate.
    """

    def __init__(self, llm_extractor: Optional[Callable[[str], List[Dict[str, Any]]]] = None) -> None:
        self.llm_extractor = llm_extractor

    def parse_file(self, file_path: str | Path) -> ParsedBrief:
        path = Path(file_path)
        file_bytes = path.read_bytes()
        sha256 = hashlib.sha256(file_bytes).hexdigest()
        full_text, segments = _extract_segments(path)
        return self._parse_segments(path.name, sha256, full_text, segments)

    def parse_text(self, text: str, source_name: str = "inline-brief.txt") -> ParsedBrief:
        sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
        segments = [
            (1, idx, line.strip())
            for idx, line in enumerate(text.splitlines(), start=1)
            if line.strip()
        ]
        return self._parse_segments(source_name, sha256, text, segments)

    def _parse_segments(
        self,
        source_file: str,
        sha256: str,
        full_text: str,
        segments: List[Tuple[int, int, str]],
    ) -> ParsedBrief:
        meta: Dict[str, Any] = {
            "project_id": "CAMPAIGN-001",
            "client": "Client",
            "name": Path(source_file).stem.replace("_", " ").replace("-", " ").title(),
            "deadline": "",
            "naming_convention": "",
        }
        reqs: List[RequirementEvidence] = []
        seq = 0

        def add_req(
            parsed_rule: str,
            rule_key: str,
            expected: Any,
            req_type: RequirementType,
            page: int,
            para: int,
            excerpt: str,
            confidence: float = 0.9,
            scope: Optional[Dict[str, Any]] = None,
        ) -> None:
            nonlocal seq
            seq += 1
            status = (
                RequirementStatus.NEEDS_CLARIFICATION
                if confidence < 0.7
                else RequirementStatus.DRAFT
            )
            reqs.append(
                RequirementEvidence(
                    requirement_id=f"R-{seq:03d}",
                    parsed_rule=parsed_rule,
                    rule_key=rule_key,
                    expected_value=expected,
                    requirement_type=req_type,
                    source_file=source_file,
                    page=page,
                    paragraph=para,
                    excerpt=excerpt[:260],
                    confidence=confidence,
                    status=status,
                    scope=scope or {},
                )
            )

        for page, para, text in segments:
            # Project metadata extraction
            m_id = re.search(r"(?:Campaign\s*ID|Project\s*ID)\s*[:：]\s*([A-Za-z0-9_-]+)", text, re.I)
            if m_id:
                meta["project_id"] = m_id.group(1).strip()

            m_client = re.search(r"(?:Client|Brand|客户)\s*[:：]\s*([^|\n,;]+)", text, re.I)
            if m_client:
                meta["client"] = m_client.group(1).strip()

            m_name = re.search(r"(?:Campaign\s*Name|Project\s*Name|Campaign|项目名称)\s*[:：]\s*([^|\n,;]+)", text, re.I)
            if m_name:
                meta["name"] = m_name.group(1).strip()

            m_dl = re.search(r"(?:Deadline|Due\s*Date|截止日期)\s*[:：]\s*([^|\n]+)", text, re.I)
            if m_dl:
                meta["deadline"] = m_dl.group(1).strip()

            m_naming = re.search(r"(?:File\s*Naming|Naming\s*Convention|文件命名)\s*[:：]\s*([^\n]+)", text, re.I)
            if m_naming:
                meta["naming_convention"] = m_naming.group(1).strip()
                add_req(
                    f"naming.template == {meta['naming_convention']}",
                    "naming.template",
                    meta["naming_convention"],
                    RequirementType.DETERMINISTIC,
                    page,
                    para,
                    text,
                    0.92,
                )

            # Duration max / exact
            for m in re.finditer(
                r"(?:max(?:imum)?|under|<=|不超过|最长|within)\s*(\d+(?:\.\d+)?)\s*(?:s\b|sec(?:ond)?s?\b|秒)",
                text,
                re.I,
            ):
                sec = float(m.group(1))
                scope = self._infer_scope(text)
                add_req(
                    f"duration_max_seconds <= {sec:g}",
                    "duration.max_seconds",
                    sec,
                    RequirementType.DETERMINISTIC,
                    page,
                    para,
                    text,
                    0.94,
                    scope,
                )

            # File size limit
            for m in re.finditer(
                r"(?:max(?:imum)?|under|<=|不超过|limit)\s*(\d+(?:\.\d+)?)\s*(MB|GB|KB)\b",
                text,
                re.I,
            ):
                val = float(m.group(1))
                unit = m.group(2).upper()
                mb = val * 1024 if unit == "GB" else (val / 1024 if unit == "KB" else val)
                add_req(
                    f"file_size_max_mb <= {mb:g}",
                    "file_size.max_mb",
                    round(mb, 3),
                    RequirementType.DETERMINISTIC,
                    page,
                    para,
                    text,
                    0.95,
                    self._infer_scope(text),
                )

            # Resolution (e.g. 1080x1920 or 1080×1920)
            for m in re.finditer(r"\b(\d{1,2},\d{3}|\d{3,4})\s*[x×]\s*(\d{1,2},\d{3}|\d{3,4})\b", text):
                w, h = int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))
                add_req(
                    f"resolution == {w}x{h}",
                    "resolution",
                    {"width": w, "height": h},
                    RequirementType.DETERMINISTIC,
                    page,
                    para,
                    text,
                    0.95,
                    self._infer_scope(text),
                )

            # Aspect ratio (e.g. 9:16, 1:1, 16:9, 4:5)
            for m in re.finditer(r"\b(9:16|16:9|1:1|4:5|4:3|2:3|1\.91:1)\b", text):
                ar = m.group(1)
                add_req(
                    f"aspect_ratio == {ar}",
                    "aspect_ratio.value",
                    ar,
                    RequirementType.DETERMINISTIC,
                    page,
                    para,
                    text,
                    0.93,
                    self._infer_scope(text),
                )

            # Formats / containers
            fmts = sorted(set(m.group(1).lower() for m in re.finditer(r"\b(MP4|MOV|JPG|JPEG|PNG|SRT|VTT|PDF|HTML5)\b", text, re.I)))
            if fmts:
                add_req(
                    f"format in {fmts}",
                    "format.allowed",
                    fmts,
                    RequirementType.DETERMINISTIC,
                    page,
                    para,
                    text,
                    0.90,
                    self._infer_scope(text),
                )

            # Promo price (RM99, $49.99, SGD 29, etc.)
            for m in re.finditer(r"((?:RM|USD|SGD|MYR|CNY|RMB|\$|€|£|¥|￥)\s?\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|满\d+减\d+)", text):
                price = re.sub(r"[\s,]+", "", m.group(1)).upper()
                price = re.sub(r"\.00$", "", price)
                add_req(
                    f"cross_asset.price == {price}",
                    "cross_asset.expected_price",
                    price,
                    RequirementType.AI_ASSISTED,
                    page,
                    para,
                    text,
                    0.88,
                )

            # Promo code
            m_code = re.search(r"(?:promo\s*code|coupon\s*code|voucher|use\s+code|优惠码)\s*(?:is|[:：]|as)?\s*['\"]?([A-Z0-9][A-Z0-9-]{2,19})['\"]?", text, re.I)
            if m_code and m_code.group(1).upper() not in {"REQUIRED", "APPLIES", "VALID", "OPTIONAL", "NEEDED", "INCLUDED", "MUST"}:
                code = m_code.group(1).upper()
                add_req(
                    f"cross_asset.promo_code == {code}",
                    "cross_asset.expected_promo_code",
                    code,
                    RequirementType.AI_ASSISTED,
                    page,
                    para,
                    text,
                    0.90,
                )

            # Subtitles requirement
            if re.search(r"(\b(?:subtitles?|captions?|srt|vtt)\b|字幕)", text, re.I):
                lang = self._infer_language(text)
                add_req(
                    f"subtitles.required == true (language={lang or 'unspecified'})",
                    "subtitles.required",
                    {"required": True, "language": lang},
                    RequirementType.DETERMINISTIC,
                    page,
                    para,
                    text,
                    0.86,
                    self._infer_scope(text),
                )

            # Logo requirement (AI-Assisted)
            if re.search(r"\b(logo|brand\s*mark|watermark)\b", text, re.I):
                add_req(
                    "content.require_logo_review == true",
                    "content.require_logo_review",
                    True,
                    RequirementType.AI_ASSISTED,
                    page,
                    para,
                    text,
                    0.80,
                )

            # Brand tone / visual approval (Human Approval)
            if re.search(r"(brand\s*tone|brand\s*guidelines|visual\s*aesthetic|品牌调性|创意审批)", text, re.I):
                add_req(
                    "approval.human_brand_review == required",
                    "approval.human_review_required",
                    True,
                    RequirementType.HUMAN_APPROVAL,
                    page,
                    para,
                    text,
                    0.78,
                )

            # Loudness LUFS
            for m_lufs in re.finditer(r"(-?\d+(?:\.\d+)?)\s*(?:LUFS|LKFS)", text, re.I):
                lufs = float(m_lufs.group(1))
                add_req(
                    f"audio.target_lufs ~= {lufs}",
                    "audio.target_lufs",
                    lufs,
                    RequirementType.DETERMINISTIC,
                    page,
                    para,
                    text,
                    0.92,
                )

        # Optional BYO-LLM extractor hook (always marked Draft + AI-Assisted)
        if self.llm_extractor is not None:
            for item in self.llm_extractor(full_text):
                seq += 1
                reqs.append(
                    RequirementEvidence(
                        requirement_id=f"R-{seq:03d}",
                        parsed_rule=item.get("parsed_rule", "ai_extracted_rule"),
                        rule_key=item.get("rule_key", "ai.custom"),
                        expected_value=item.get("expected_value"),
                        requirement_type=RequirementType.AI_ASSISTED,
                        source_file=source_file,
                        page=int(item.get("page", 1)),
                        paragraph=int(item.get("paragraph", 1)),
                        excerpt=str(item.get("excerpt", ""))[:260],
                        confidence=float(item.get("confidence", 0.72)),
                        status=RequirementStatus.DRAFT,
                        scope=item.get("scope", {}),
                    )
                )

        conflicts = self._detect_conflicts(reqs)
        suggested_manifest = self._build_draft_manifest(source_file, sha256, meta, reqs)

        return ParsedBrief(
            source_file=source_file,
            sha256=sha256,
            raw_text=full_text,
            project_meta=meta,
            requirements=reqs,
            conflicts=conflicts,
            suggested_manifest=suggested_manifest,
        )

    @staticmethod
    def _infer_scope(text: str) -> Dict[str, Any]:
        scope: Dict[str, Any] = {}
        for platform in ("TikTok", "Meta", "Instagram", "YouTube", "Google", "CTV", "Broadcast"):
            if re.search(rf"\b{platform}\b", text, re.I):
                scope["platform"] = platform
                break
        m_ar = re.search(r"\b(9:16|16:9|1:1|4:5)\b", text)
        if m_ar:
            scope["aspect_ratio"] = m_ar.group(1)
        lang = BriefParser._infer_language(text)
        if lang:
            scope["language"] = lang
        return scope

    @staticmethod
    def _infer_language(text: str) -> str:
        low = text.lower()
        if any(k in low for k in ("malay", "bahasa", "ms-my", "马来文")):
            return "ms-MY"
        if any(k in low for k in ("chinese", "mandarin", "zh-cn", "中文")):
            return "zh-CN"
        if any(k in low for k in ("english", "en-us", "en-my", "英文")):
            return "en"
        return ""

    @staticmethod
    def _detect_conflicts(reqs: List[RequirementEvidence]) -> List[BriefConflict]:
        """Detect contradictory requirements on the same rule_key & overlapping scope."""
        grouped: Dict[Tuple[str, str], List[RequirementEvidence]] = {}
        singleton_keys = {
            "duration.max_seconds",
            "file_size.max_mb",
            "cross_asset.expected_price",
            "cross_asset.expected_promo_code",
            "audio.target_lufs",
        }
        for r in reqs:
            if r.rule_key in singleton_keys:
                scope_sig = f"{r.scope.get('platform', '*')}|{r.scope.get('aspect_ratio', '*')}"
                grouped.setdefault((r.rule_key, scope_sig), []).append(r)

        conflicts: List[BriefConflict] = []
        for (rule_key, scope_sig), items in grouped.items():
            distinct_vals = []
            for it in items:
                if it.expected_value not in distinct_vals:
                    distinct_vals.append(it.expected_value)
            if len(distinct_vals) > 1:
                conflicts.append(
                    BriefConflict(
                        rule_key=rule_key,
                        requirement_ids=[it.requirement_id for it in items],
                        values=distinct_vals,
                        description=f"Conflicting values for {rule_key} (scope={scope_sig}): {distinct_vals}",
                    )
                )
        return conflicts

    @staticmethod
    def _build_draft_manifest(
        source_file: str,
        sha256: str,
        meta: Dict[str, Any],
        reqs: List[RequirementEvidence],
    ) -> Dict[str, Any]:
        cross_rules: Dict[str, Any] = {"require_consistent_entities": True}
        video_reqs: Dict[str, Any] = {"container": {"allowed": ["mp4", "mov"]}}
        image_reqs: Dict[str, Any] = {"format": {"allowed": ["jpg", "png"]}}
        video_sources: List[Dict[str, Any]] = []
        image_sources: List[Dict[str, Any]] = []

        for r in reqs:
            src_ref = {
                "requirement_id": r.requirement_id,
                "source_file": r.source_file,
                "page": r.page,
                "paragraph": r.paragraph,
                "excerpt": r.excerpt,
                "confidence": r.confidence,
                "status": r.status.value,
            }
            if r.rule_key == "cross_asset.expected_price":
                cross_rules["expected_price"] = r.expected_value
            elif r.rule_key == "cross_asset.expected_promo_code":
                cross_rules["expected_promo_code"] = r.expected_value
            elif r.rule_key == "duration.max_seconds":
                video_reqs.setdefault("duration", {})["max_seconds"] = r.expected_value
                video_sources.append(src_ref)
            elif r.rule_key == "aspect_ratio.value":
                if r.expected_value == "9:16":
                    video_reqs["aspect_ratio"] = {"value": "9:16"}
                    video_sources.append(src_ref)
                elif r.expected_value == "1:1":
                    image_reqs["aspect_ratio"] = {"value": "1:1"}
                    image_sources.append(src_ref)
            elif r.rule_key == "file_size.max_mb":
                ex_low = r.excerpt.lower()
                if not (("html5" in ex_low or "banner" in ex_low) and float(r.expected_value) < 1.0):
                    if "video" in ex_low or "mp4" in ex_low:
                        video_reqs["file_size"] = {"max_mb": r.expected_value}
                    elif "image" in ex_low or "jpg" in ex_low or "png" in ex_low:
                        image_reqs["file_size"] = {"max_mb": r.expected_value}
                    else:
                        video_reqs.setdefault("file_size", {"max_mb": r.expected_value})
                        image_reqs.setdefault("file_size", {"max_mb": r.expected_value})
            elif r.rule_key == "subtitles.required":
                video_reqs["subtitles"] = {"required": True, "language": r.expected_value.get("language", "")}
                video_sources.append(src_ref)

        slots = [
            {
                "id": "video-primary",
                "type": "video",
                "platform": "TikTok",
                "required": True,
                "count": 1,
                "requirements": video_reqs,
                "requirement_sources": video_sources,
            },
            {
                "id": "image-primary",
                "type": "image",
                "platform": "Meta",
                "required": True,
                "count": 1,
                "requirements": image_reqs,
                "requirement_sources": image_sources,
            },
        ]

        return {
            "manifest_version": "1.0",
            "project": {
                "id": meta["project_id"],
                "client": meta["client"],
                "name": meta["name"],
                "deadline": meta["deadline"],
                "naming_convention": meta["naming_convention"],
            },
            "brief": {
                "version": 1,
                "source": source_file,
                "hash": sha256,
            },
            "cross_asset_rules": cross_rules,
            "delivery": {"slots": slots},
            "approval": {
                "human_review_required": True,
                "ai_results_require_confirmation": True,
                "require_zero_fail": True,
            },
        }
