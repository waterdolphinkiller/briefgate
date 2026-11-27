# Creative Delivery Manifest (CDM) v1.0 Specification

The Creative Delivery Manifest (`schemas/cdm-v1.0.schema.json`) defines a portable YAML/JSON contract between a client brief and a creative delivery folder.

## Key Sections

- `manifest_version`: Fixed `"1.0"`.
- `project`: `id`, `client`, `name`, `deadline`, `timezone`, `naming_convention`.
- `brief`: `version`, `source`, `hash`, `effective_date`.
- `cross_asset_rules`: Campaign-wide entity invariants (`expected_price`, `expected_promo_code`, `expected_campaign_date`, `expected_url`, `expected_disclaimer`, `banned_words`).
- `delivery.matrix`: Optional multi-dimensional generator supporting `dimensions`, `exclude_when` (conditional exclusions), `base_requirements`, and `conditional_requirements`.
- `delivery.slots`: Explicit deliverable slots referencing optional official `rule_pack` IDs, `requirements`, and `requirement_sources` (page/paragraph/excerpt traceability).
- `approval`: Governs `human_review_required`, `ai_results_require_confirmation`, and `require_zero_fail`.
