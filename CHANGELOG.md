# Changelog

## 0.1.0

- Two-clock facts (valid time and recorded time) with corrections that never overwrite.
- Dependency engine: conclusions record their supports and recompute when a fact changes.
- Conflicts are returned as records, never silently decided.
- Branches with explicit merges, entity merge with undo.
- Retraction vs purge deletion, full event-log replay.
- `what_if` dry runs and `check_integrity` self-audit.
- FastAPI app with a local demo chat UI, GitHub Status and USGS connectors (offline fixtures), PDF and DOCX importers.
- 241 tests including scale, crash-safety and random-operation suites.
