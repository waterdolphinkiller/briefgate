"""Validator Plugin SDK — Extensible interface for custom community and enterprise validators."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, List, Optional

from .models import AssetMetadata, DeliverableSlot, ValidationResult


class BaseValidator(ABC):
    """Base class for all built-in and third-party BriefGate validators."""

    name: str = "base-validator"
    supported_types: List[str] = []

    def supports(self, media_type: str) -> bool:
        return not self.supported_types or media_type in self.supported_types

    @abstractmethod
    def validate(
        self,
        asset: AssetMetadata,
        slot: Optional[DeliverableSlot],
        context: Optional[Dict] = None,
    ) -> List[ValidationResult]:
        """Run validation checks against an asset and return structured ValidationResults."""
        raise NotImplementedError


class ValidatorRegistry:
    """Registry managing built-in and custom user-registered validators."""

    def __init__(self) -> None:
        self._validators: Dict[str, BaseValidator] = {}

    def register(self, validator: BaseValidator) -> None:
        self._validators[validator.name] = validator

    def unregister(self, name: str) -> None:
        self._validators.pop(name, None)

    def list_validators(self) -> List[str]:
        return list(self._validators.keys())

    def get_for_type(self, media_type: str) -> List[BaseValidator]:
        return [v for v in self._validators.values() if v.supports(media_type)]
