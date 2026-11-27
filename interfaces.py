"""v2.0 Extensibility Interfaces — Decoupled Contracts for Storage, AI, Entity Extraction, Remediation & Events."""

from __future__ import annotations

import json
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional


# ---------------------------------------------------------------------------
# 1. StorageBackend Protocol (SQLite local-first <-> PostgreSQL Cloud Control Plane)
# ---------------------------------------------------------------------------
class StorageBackend(ABC):
    @abstractmethod
    def upsert_project(self, project_id: str, client_name: str, name: str, deadline: Optional[str] = None, status: str = "Active") -> Dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def list_projects(self) -> List[Dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    def save_validation_run(self, project_id: str, engine_version: str, overall_status: str, summary: Dict[str, Any], results: List[Dict[str, Any]], manifest_version_id: Optional[str] = None) -> str:
        raise NotImplementedError

    @abstractmethod
    def record_human_decision(self, project_id: str, target_type: str, target_id: str, decision: str, reviewer: str, notes: str = "", asset_sha256: Optional[str] = None) -> Dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def save_delivery_receipt(self, project_id: str, delivery_package_id: str, receipt: Dict[str, Any], payload_sha256: str, run_id: Optional[str] = None, brief_version: Optional[str] = None, manifest_sha256: Optional[str] = None) -> str:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# 2. AIProvider Protocol (BYO-LLM / VLM / Whisper.cpp pluggable backend)
# ---------------------------------------------------------------------------
class AIProvider(ABC):
    name: str = "base-ai-provider"

    @abstractmethod
    def extract_brief_requirements(self, brief_text: str) -> List[Dict[str, Any]]:
        """Extract candidate requirements from raw brief text (always tagged Draft / AI-Assisted)."""
        raise NotImplementedError

    def inspect_visual_element(self, image_path: str, prompt: str) -> Dict[str, Any]:
        """Optional VLM hook for logo / visual compliance checks (returns evidence + confidence)."""
        return {"supported": False, "confidence": 0.0, "notes": "Visual model not configured."}

    def transcribe_audio(self, media_path: str) -> str:
        """Optional Whisper.cpp / ASR hook for audio-to-subtitle alignment."""
        return ""


class NoOpAIProvider(AIProvider):
    """Default local zero-AI provider ensuring 100% offline deterministic execution."""

    name = "noop-local"

    def extract_brief_requirements(self, brief_text: str) -> List[Dict[str, Any]]:
        return []


# ---------------------------------------------------------------------------
# 3. EntityExtractor Protocol (Deterministic Regex + Multilingual/LLM Dual-Track)
# ---------------------------------------------------------------------------
class EntityExtractor(ABC):
    name: str = "base-entity-extractor"

    @abstractmethod
    def extract(self, text: str) -> Dict[str, List[str]]:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# 4. RemediationProvider Protocol (Pluggable Auto-Fixers)
# ---------------------------------------------------------------------------
class RemediationProvider(ABC):
    name: str = "base-remediation-provider"
    handled_rules: List[str] = []

    @abstractmethod
    def can_handle(self, rule_id: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def apply(self, asset_path: str, output_dir: str, rule_id: str, context: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# 5. EventBus & WebhookSink (Integrations: Slack, Frame.io, CI/CD, SaaS Control Plane)
# ---------------------------------------------------------------------------
@dataclass
class BriefGateEvent:
    event_type: str  # brief.parsed, qc.started, qc.asset_completed, qc.completed, impact.analyzed, receipt.issued
    payload: Dict[str, Any]
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": self.event_type,
            "timestamp": self.timestamp,
            "payload": self.payload,
        }


class EventBus:
    """Lightweight in-process pub/sub event bus with wildcard & webhook sink support."""

    def __init__(self) -> None:
        self._subscribers: Dict[str, List[Callable[[BriefGateEvent], None]]] = {}
        self.history: List[BriefGateEvent] = []

    def subscribe(self, event_type: str, handler: Callable[[BriefGateEvent], None]) -> None:
        self._subscribers.setdefault(event_type, []).append(handler)

    def emit(self, event_type: str, payload: Dict[str, Any]) -> BriefGateEvent:
        ev = BriefGateEvent(event_type=event_type, payload=payload)
        self.history.append(ev)
        for handler in self._subscribers.get(event_type, []) + self._subscribers.get("*", []):
            handler(ev)
        return ev


class WebhookSink:
    """Delivers BriefGateEvent payloads to external HTTP webhook endpoints (Slack, CI, SaaS)."""

    def __init__(self, url: str, timeout: int = 5) -> None:
        self.url = url
        self.timeout = timeout

    def __call__(self, event: BriefGateEvent) -> None:
        data = json.dumps(event.to_dict()).encode("utf-8")
        req = urllib.request.Request(
            self.url,
            data=data,
            headers={"Content-Type": "application/json", "User-Agent": "BriefGate-Webhook/2.0"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout):
                pass
        except Exception:
            pass
