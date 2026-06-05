<div align="center">

# Koan

**Local-first autonomous AI assistant you can actually inspect.**

Koan runs on your machine, thinks out loud, stores everything in formats you can
open and read, and only reaches the network when you explicitly turn it on.

[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Status](https://img.shields.io/badge/status-public%20beta-orange.svg)](#project-status)
[![Edition](https://img.shields.io/badge/edition-local--first-green.svg)](docs/DATA.md)

[Quick start](#quick-start) ·
[How your data is stored](docs/DATA.md) ·
[Architecture](docs/ARCHITECTURE.md) ·
[Security](SECURITY.md) ·
[Contributing](CONTRIBUTING.md) ·
[koan-assistant.com](https://koan-assistant.com) ·
[Apply for beta](https://koan-assistant.com/beta)

</div>

---

## What is Koan?

Koan is an autonomous AI assistant that runs as a local process on your computer.
It has a chat GUI, a background reflection engine, and a tool system that lets it
actually *do* things (read files, search the web, run scaffolded tasks) instead
of only giving advice.

Two design commitments make Koan different, and both are about **trust**:

1. **Local-first.** By default nothing leaves your machine. Your data lives in
   plain SQLite and JSON on disk — you can open it with any standard viewer.
2. **Inspectable.** Koan's reasoning is streamed to the GUI, its storage layout
   is documented, and the privacy boundary (where personal data is isolated) is
   explicit in the code.

Optional, opt-in connectivity (a relay channel and a companion phone app) lets
Koan talk across your devices. When you enable it, that traffic is
end-to-end encrypted — see [Relay & Satellite](docs/RELAY_AND_SATELLITE.md).

> **This repository is the public, local-first edition of Koan.** It is a curated
> projection of a larger private codebase. Some advanced subsystems ship here
> disabled and marked experimental; some private/hosted infrastructure is not
> included. See [docs/TIERS.md](docs/TIERS.md) for exactly what is and isn't here.

## Why trust it?

Because you don't have to take our word for anything:

| Claim | How you verify it |
| --- | --- |
| "Your data stays local" | Open `data/` — it's SQLite + JSON on your disk. Nothing is uploaded unless you enable the relay. |
| "You can see what it's thinking" | The GUI streams the model's chain-of-thought and every tool call. |
| "Personal data is protected" | Raw personal data is isolated from the rest of the store; see [docs/DATA.md](docs/DATA.md). |
| "Relay can't read your content" | Cross-device traffic is end-to-end encrypted; the relay only routes. See [docs/RELAY_AND_SATELLITE.md](docs/RELAY_AND_SATELLITE.md). |
| "Nothing dangerous runs by default" | Capabilities that control your computer or devices are off until you opt in. See [docs/TIERS.md](docs/TIERS.md). |

## Quick start

> Requires Python 3.14+ and a local LLM runtime ([Ollama](https://ollama.com)).
> Full instructions: [docs/QUICKSTART.md](docs/QUICKSTART.md).

```bash
# 1. Clone
git clone https://github.com/antaresdk/koan.git
cd koan

# 2. Create a virtual environment and install
python -m venv .venv
# Windows:  .venv\Scripts\activate
# Linux/mac: source .venv/bin/activate
pip install -r requirements.txt

# 3. Pull a local model (qwen3.5:9b is the recommended default —
#    it doubles as the vision model, so one pull covers chat and screen vision)
ollama pull qwen3.5:9b

# 4. Run the GUI (http://127.0.0.1:3000)
python -m koan gui
```

Everything Koan writes goes into a local `data/` directory you fully control.

## What ships here (and what doesn't)

Koan is organized into capability tiers. Full detail in
[docs/TIERS.md](docs/TIERS.md).

| Tier | What | Default |
| --- | --- | --- |
| **Core** | Reasoning, local storage, reflections, tools, GUI, local crypto | On, fully local |
| **Connected** | Relay client + companion phone app (cross-device) | Opt-in, beta-gated, E2E-encrypted |
| **Gated** | Computer control, vision, prediction, autonomy | Ships disabled, experimental |
| **Excluded** | Identity/PII graph, resource connectors, hosted relay server | Not in this repository |

## How your data is stored

This is the part most assistants hide. Koan documents it. Short version:

```
data/
  entities/     all structured records as JSON + a readable registry
  koan.db       SQLite (full-text search + vector embeddings) — open it yourself
  vectors/      semantic memory
  memory/       long-term memory
  pii/          raw personal data lives ONLY here, isolated from the graph
  config/       local, encrypted credentials
  logs/         rotating logs
```

Local by default. Opt-in relay traffic is end-to-end encrypted and the server
sees routing metadata only — never your content. Full map and the encryption
boundary: **[docs/DATA.md](docs/DATA.md)**.

## Safety

Koan can be given the ability to act on your behalf. That power is gated:

- Capabilities that control your computer, take screenshots, or drive devices are
  **off by default** and require explicit opt-in.
- The relay channel and companion app are **opt-in** and access-controlled.
- See [SECURITY.md](SECURITY.md) and [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md)
  before enabling anything in the Gated tier.

Run experimental capabilities only on machines and accounts you are comfortable
giving an autonomous agent access to.

## Project status

Public **beta**. The Core tier is intended to be stable and runnable. Gated-tier
subsystems are experimental and may change or be incomplete. Expect rough edges
and breaking changes; pin a tag if you need stability. See
[CHANGELOG.md](CHANGELOG.md).

This repo is a **source-available reference projection** of a larger private
codebase: it imports cleanly and is faithful to read, but Excluded-tier
subsystems are replaced with no-op stubs rather than shipped. See
[docs/TIERS.md](docs/TIERS.md#how-excluded-code-is-handled-in-this-projection)
for exactly how that works.

## Contributing

Contributions are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md) and our
[Code of Conduct](CODE_OF_CONDUCT.md). For security issues, please follow the
[Security Policy](SECURITY.md) and do **not** open a public issue.

## Name and trademark

The code is Apache-2.0 licensed and you are free to use, modify, and redistribute
it. **"Koan" and the Koan logo are trademarks of Antares (antaresdk)** and are
*not* licensed under Apache-2.0.

You may say your project is "built on Koan" or "based on Koan." You may **not**
name a fork or a competing hosted service "Koan," or use the name/logo in a way
that implies official affiliation or endorsement. See [NOTICE](NOTICE).

## License

[Apache License 2.0](LICENSE) — including an explicit patent grant. Copyright
2026 Antares (antaresdk).
