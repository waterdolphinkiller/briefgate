# Validator Plugin SDK

Extend BriefGate with custom studio or enterprise validators by subclassing `BaseValidator`:

```python
from briefgate.plugin_sdk import BaseValidator
from briefgate.models import ValidationResult, ValidationStatus

class WatermarkPresenceValidator(BaseValidator):
    name = "watermark-validator"
    supported_types = ["image", "video"]

    def validate(self, asset, slot, context=None):
        return [
            ValidationResult(
                rule_id="L3.custom.watermark",
                layer=3,
                layer_name="Content Compliance",
                status=ValidationStatus.REVIEW_REQUIRED,
                asset_path=asset.file_path,
                asset_sha256=asset.sha256,
                slot_id=slot.id if slot else None,
                expected="studio watermark visible",
                actual="awaiting reviewer confirmation",
                message="Confirm studio watermark visibility.",
                requires_human_confirmation=True,
            )
        ]
```
