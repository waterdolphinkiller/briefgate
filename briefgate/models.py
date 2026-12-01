"""Core data models for BriefGate."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Dict, List, Optional


class ValidationStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    WARNING = "WARNING"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    BLOCKED_UNKNOWN = "BLOCKED_UNKNOWN"


class VersionStatus(str, Enum):
    DRAFT = "Draft"
    SUBMITTED = "Submitted"
    APPROVED = "Approved"
    SUPERSEDED = "Superseded"


class RequirementType(str, Enum):
    DETERMINISTIC = "Deterministic"
    AI_ASSISTED = "AI-Assisted"
    HUMAN_APPROVAL = "Human Approval"


class RequirementStatus(str, Enum):
    DRAFT = "Draft"
    CONFIRMED = "Confirmed"
    NEEDS_CLARIFICATION = "Needs Clarification"


class AssetCategory(str, Enum):
    MAIN_CREATIVE = "Main Creative"
    ALTERNATIVE_CREATIVE = "Alternative Creative"
    THUMBNAIL = "Thumbnail"
    PRODUCT_IMAGE = "Product Image"
    VIDEO_CUTDOWN = "Video Cutdown"
    CAPTIONED_VIDEO = "Captioned Video"
    CLEAN_VIDEO = "Clean Video"
    SUBTITLE_FILE = "Subtitle File"
    AUDIO_TRACK = "Audio Track"
    DOCUMENT = "Document"
    HTML5_AD = "HTML5 Ad"
    UNKNOWN = "Unknown"


@dataclass
class RequirementEvidence:
    requirement_id: str
    parsed_rule: str
    rule_key: str
    expected_value: Any
    requirement_type: RequirementType
    source_file: str
    page: int = 1
    paragraph: int = 1
    excerpt: str = ""
    confidence: float = 0.85
    status: RequirementStatus = RequirementStatus.DRAFT
    scope: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["requirement_type"] = self.requirement_type.value
        d["status"] = self.status.value
        return d


@dataclass
class DeliverableSlot:
    id: str
    type: str
    concept: str = ""
    platform: str = ""
    placement: str = ""
    market: str = ""
    language: str = ""
    subtitle_version: str = ""
    audio_version: str = ""
    brand_version: str = ""
    required: bool = True
    count: int = 1
    rule_pack: Optional[str] = None
    requirements: Dict[str, Any] = field(default_factory=dict)
    requirement_sources: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class AssetMetadata:
    file_path: str
    file_name: str
    extension: str
    detected_mime: str
    media_type: str  # image, video, audio, subtitle, document, html5, unknown
    file_size_bytes: int
    sha256: str
    created_at: str
    modified_at: str
    category: AssetCategory = AssetCategory.UNKNOWN
    width: Optional[int] = None
    height: Optional[int] = None
    aspect_ratio: Optional[str] = None
    duration_seconds: Optional[float] = None
    fps: Optional[float] = None
    is_vfr: Optional[bool] = None
    codec: Optional[str] = None
    container: Optional[str] = None
    bitrate_kbps: Optional[float] = None
    rotation: int = 0
    color_mode: Optional[str] = None
    # Video colour facts (see briefgate.color_qc.describe_color)
    color_primaries: Optional[str] = None
    color_transfer: Optional[str] = None
    color_matrix: Optional[str] = None
    color_range: Optional[str] = None
    pix_fmt: Optional[str] = None
    bit_depth: Optional[int] = None
    dynamic_range: Optional[str] = None  # sdr | hdr10 | hdr10plus | hlg | dolby_vision
    hdr_metadata: Dict[str, Any] = field(default_factory=dict)
    has_alpha: Optional[bool] = None
    dpi: Optional[List[float]] = None
    audio_streams: List[Dict[str, Any]] = field(default_factory=list)
    subtitle_streams: List[Dict[str, Any]] = field(default_factory=list)
    exif: Dict[str, Any] = field(default_factory=dict)
    ocr_text: str = ""
    perceptual_hash: Optional[str] = None
    keyframe_hashes: List[str] = field(default_factory=list)
    decode_error: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["category"] = self.category.value
        return d


@dataclass
class SlotMatch:
    asset_path: str
    asset_sha256: str
    slot_id: Optional[str]
    confidence: float
    reasons: List[str] = field(default_factory=list)
    needs_human_confirmation: bool = False
    confirmed_by: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ValidationResult:
    rule_id: str
    layer: int  # 1..5
    layer_name: str
    status: ValidationStatus
    asset_path: Optional[str]
    asset_sha256: Optional[str]
    slot_id: Optional[str]
    expected: Any
    actual: Any
    message: str
    requirement_source: Optional[Dict[str, Any]] = None
    evidence: Dict[str, Any] = field(default_factory=dict)
    confidence: float = 1.0
    requires_human_confirmation: bool = False
    remediation_hint: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        return d


@dataclass
class HumanDecision:
    decision_id: str
    target_type: str  # validation_result, requirement, slot_match, asset_version
    target_id: str
    decision: str  # APPROVED, REJECTED, EXCEPTION_GRANTED, CONFIRMED
    reviewer: str
    notes: str
    timestamp: str
    asset_sha256: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ImpactItem:
    slot_id: str
    change_type: str  # ADDED_RULE, MODIFIED_RULE, REMOVED_RULE, SLOT_ADDED, SLOT_REMOVED
    rule_path: str
    old_value: Any
    new_value: Any
    affected_assets: List[str] = field(default_factory=list)
    assets_need_reexport: List[str] = field(default_factory=list)
    assets_still_valid: List[str] = field(default_factory=list)
    invalidated_approvals: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
