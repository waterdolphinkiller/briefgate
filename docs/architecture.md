# BriefGate Architecture

BriefGate follows a **Local-First + Open Core** architecture:

```text
Client Brief (PDF/DOCX/XLSX/CSV/TXT/EML)
        │
        ▼
[Module 01: Brief Intelligence] ──► Requirement Evidence + Conflict Detection
        │ (Human Confirmation)
        ▼
[Module 02: CDM v1.0 & Conditional Matrix] ──► Deliverable Slots + Platform Rule Packs
        │
        ▼
[Module 03: Asset Intelligence] ──► SHA-256, dHash, Keyframe Fingerprints, Slot Auto-Matcher
        │
        ▼
[Module 04: 5-Layer QC Engine] + [Module 05: Cross-Asset Intelligence] + [Plugin SDK]
        │
        ├──► [Module 06: Version Intelligence & Requirement Change Impact]
        ├──► [Module 07: Auto Remediation + Mandatory Re-Validation]
        └──► [Module 08: Delivery Certificate (JSON Receipt + HTML/PDF)]
        │
        ▼
[Local SQLite Evidence Store (.briefgate/evidence.sqlite)] ◄──► [CLI & FastAPI Dashboard]
```
