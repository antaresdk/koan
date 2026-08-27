# Capability tiers

Koan's functionality is organized into four tiers. This page explains what each
tier is, its default state, and — importantly — **what is and isn't included in
this public repository.**

This repository is a curated, one-way projection of a larger private codebase.
The private tree is the source of truth for the Core tier; the public repo is
generated from it.

| Tier | In this repo? | Default state |
| --- | --- | --- |
| **Core** | Yes | On, fully local |
| **Connected** | Yes | Opt-in, access-controlled, E2E-encrypted |
| **Gated** | Yes | Shipped disabled, experimental |
| **Excluded** | No | Not published |

---

## Core — included, on, local

The local-first assistant. Everything here runs on your machine with no network
dependency.

- Chat GUI + API server, SSE streaming, inspection UI
- Local LLM provider integration (e.g. Ollama) and model-compatibility handling
- Foreground reasoning agent and the background reflection engine (modes)
- Entity store (SQLite + FTS5), vector store, memory, context, journal, chat
  history
- Tool system (files, code, web fetch/search/browser) with a dispatch guard
- BASE + EXTENSION plugins/managers (safe subset)
- Prompt builder and modular prompt sections
- Scheduling, queues, lifecycle management, error learning
- Local crypto, encrypted credentials, and the personal-data isolation boundary
- Logging, diagnostics, feature flags

## Connected — included, opt-in, beta-gated

Cross-device features. **Off until you enable them.** When enabled, traffic
between your devices is end-to-end encrypted; the relay routes but cannot read
content.

- Relay client (network ingestion of advanced graph data is trimmed out of the
  public build)
- HTTP tunnel and event adapter for device messages
- Channels and channel routing
- Device pairing and presence
- Onboarding wizard

Access is controlled server-side (the hosted relay is **not** part of this
repository — only the client is). See
[RELAY_AND_SATELLITE.md](RELAY_AND_SATELLITE.md).

## Gated — included, disabled by default, experimental

Powerful capabilities that let Koan perceive and act on your computer/devices.
These ship **disabled** and are experimental — interfaces and behavior may
change. Enable only on machines/accounts you are comfortable giving an
autonomous agent access to. Read [THREAT_MODEL.md](THREAT_MODEL.md) first.

- Computer control (observe → act → verify → recover) and control primitives
- Vision (screenshot description, surface detection)
- Perception pipeline and signal handling
- The two-contour runtime and execution kernel
- Autonomy, goals, planning, prediction, and intent interpretation

## Excluded — not in this repository

Some subsystems are intentionally **not published**. Do not send pull requests
that depend on them; they cannot be merged into the public repo.

- The identity / personal-data graph and identity resolution
- Resource connectors and credential-driven resource access
- Resource/identity graph read-models, route memory, projection/verification
  planners
- Product-specific telemetry/feedback pipelines and internal monitors
- The hosted **relay server** itself (a separate, private service)

---

## How Excluded code is handled in this projection

This repository is a **source-available reference projection**. It is generated
from the private tree by a whitelist exporter, with a fail-closed secret scan, so
that the public source imports cleanly and can be read and reasoned about as a
coherent whole.

To keep the tree import-clean without shipping Excluded-tier logic, the exporter
fills Excluded dependency slots with **generated no-op stub modules**. A stub
exposes the same import surface (class and function names) but does nothing — it
constructs without arguments and returns inert values. Concretely:

- Excluded subsystems referenced at **module level** (e.g. identity/PII graph,
  resource connectors, route memory, credentials store, feedback pipelines) are
  replaced by no-op stubs so the modules that reference them import successfully.
- Excluded subsystems referenced only at **function level** inside `try/except`
  blocks (e.g. the relay client's graph-ingest path) are simply **not shipped**.
  Those call sites fail closed and degrade to no-ops at runtime.

Practical consequence: the public tree **imports cleanly** and is faithful as a
reference, but it is **not a drop-in, fully-featured runtime** for the Excluded
subsystems — those integrations are inert by construction. The Core tier is
designed to run locally on its own; Excluded behaviour is absent, not emulated.

---

## How tiers map to defaults

- If you just run Koan, you get **Core** — local and self-contained.
- To use multiple devices, opt into **Connected**.
- To experiment with autonomy/computer control, explicitly enable specific
  **Gated** features and accept the risk.
- **Excluded** functionality is simply absent from this build.
