# Projection stubs

This directory holds **no-op stub modules** that the exporter (`publish_oss.ps1`)
copies into the public tree *after* the main projection, filling the slots of
Excluded-tier modules that Core files import.

Why they exist: the open-source repository is a **source-available reference
projection** of a larger private tree. A handful of Core modules import
subsystems that are intentionally *not* published (identity/PII graph, resource
connectors, the credential store, route memory, beta feedback, etc.). Without a
placeholder, the public package would fail to import.

Each stub provides just enough surface (class names, function names, empty
mixins) for the public package to **import cleanly**. The stubs contain no real
logic — calling into a stubbed feature is a no-op. Running the full assistant
requires the complete distribution.

Layout mirrors the projected tree: a stub at `src/mind/<path>.py` here is copied
to `source/src/mind/<path>.py` in the public repo, overwriting/replacing the
excluded module slot.

Do not put real implementation here. Stubs only.
