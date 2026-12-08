# Architecture

This document gives a high-level map of how Koan is put together. It describes
the **public, local-first edition** in this repository. Some subsystems
referenced in the larger project are not included here — see
[TIERS.md](TIERS.md).

## Overview

Koan is a single local process with three cooperating parts:

1. **A GUI + API server** (`http://127.0.0.1:3000`) for chat and inspection.
2. **A foreground reasoning loop** that handles your messages with tools.
3. **A background reflection engine** that runs lifecycle work (reflect, review,
   tasks, learning) when idle.

Everything is backed by a **local store** (SQLite + JSON on disk).

<!-- koan:gen counts.public -->
<!-- сгенерировано `python -m docsys stamp` — руками не править -->
| what | how many |
|---|---|
| modules | 348 |
| lines of code | 145 853 |
| language | `py` |
| code root | `source/src/mind` |

This tree is a one-way projection of a larger private codebase: its modules are a copy, and these numbers must not be added to the numbers of the source tree.
<!-- /koan:gen -->

```
            ┌─────────────────────────────────────────────┐
            │                  GUI / API                   │
            │     chat • streamed thoughts • inspection    │
            └───────────────┬──────────────┬──────────────┘
                            │              │
                   foreground agent   background reflections
                            │              │
                            └──────┬───────┘
                                   │
                       ┌───────────▼───────────┐
                       │      Tool system      │
                       │  files • web • code   │
                       └───────────┬───────────┘
                                   │
                       ┌───────────▼───────────┐
                       │     Local store       │
                       │ SQLite • JSON • vectors│
                       └───────────────────────┘
```

## Layers

### Reasoning
- **Foreground agent** — a ReAct-style loop that responds to user messages,
  calling tools until the task is done. Its chain-of-thought is streamed to the
  GUI.
- **Background reflection engine** — modular "modes" (reflect, review, task,
  learn, audit, housekeep, digest, …) dispatched by a registry. Runs when the
  assistant is idle.

### Tools
A pluggable tool system gives the agent real capabilities: file operations, code
operations, web fetch/search/browser, and entity/store operations. Tools are
described with JSON schemas and dispatched through a guard (circuit breaker) that
protects against runaway calls.

Tools follow a **BASE + EXTENSION** model:
- **BASE** tools/plugins are bundled and stable.
- **EXTENSION** tools/plugins live in your local project directory and can be
  added or overridden without rebuilding.

### Entities and memory
- **Entity store** — a unified CRUD layer over SQLite with full-text search.
  Structured records (reflections, tasks, knowledge, …) are entities, also
  mirrored as readable JSON.
- **Vector store** — semantic memory via embeddings.
- **Memory / context / journal** — long-term memory, working context, and an
  append-only journal.

### Prompts
System prompts are assembled from modular Markdown sections by a prompt builder,
selected per task. This keeps behavior rules in one place rather than scattered
through code.

### Streaming and events
Server-Sent Events (SSE) stream tokens, tool calls, and feed updates to the GUI
in real time, so you can watch what the assistant is doing.

## Optional connectivity (opt-in)

The **Connected** tier adds a relay client and a companion phone app for
cross-device use. It is off until you enable it, and its traffic is
end-to-end encrypted. See [RELAY_AND_SATELLITE.md](RELAY_AND_SATELLITE.md).

## Experimental subsystems (disabled by default)

The **Gated** tier includes computer control, vision, prediction, and autonomy.
These ship disabled and are experimental. See [TIERS.md](TIERS.md) and
[THREAT_MODEL.md](THREAT_MODEL.md) before enabling them.

## Where data lives

See [DATA.md](DATA.md) for the full storage map and the encryption boundary.
