# Your data

Most assistants hide where your data goes. Koan documents it. This page is the
ground truth for what is stored, where, and what (if anything) leaves your
machine.

## Principle: local-first

By default, **nothing leaves your computer.** Koan writes everything to a local
`data/` directory in open, inspectable formats. You can browse it with any file
manager and open the database with any SQLite viewer.

Network access happens only when:

- a tool you invoked needs it (e.g. web search/fetch you asked for), or
- you explicitly enable the opt-in **relay/satellite** connectivity.

## Local storage map

```
data/
  entities/      Structured records as JSON, plus a readable registry index.
                 Reflections, tasks, knowledge, reviews, etc.
  koan.db        SQLite database: full-text search (FTS5) + vector search.
                 The searchable backbone of memory. Open it yourself.
  vectors/       Semantic memory (embeddings) for retrieval.
  memory/        Long-term memory.
  journal/       Append-only event journal.
  context/       Working context assembled for the model.
  config/        Local configuration, including the system prompt and an
                 ENCRYPTED credentials file (credentials.enc).
  pii/           Raw personal data is isolated HERE and nowhere else.
  logs/          Rotating local logs.
```

Notes:

- **Encrypted credentials.** Secrets you give Koan are stored encrypted at rest
  in `config/credentials.enc`, not in plaintext.
- **Personal-data isolation.** Raw personal data is confined to `pii/`. The rest
  of the system works with redacted fields, hashes, or opaque references — not
  raw values.

## What goes through the relay (opt-in only)

If — and only if — you enable the **Connected** tier, the following can travel
between your devices via the relay:

- Cross-device chat messages
- Commands you send to a paired device (e.g. "take a screenshot")
- Screenshots/results returned by a paired device

### The encryption boundary

This traffic is **end-to-end encrypted** between your devices.

- The relay **routes** messages between your devices.
- The relay can see **routing metadata** — which device, and when.
- The relay **cannot read message content** — it is encrypted end-to-end.

```
 your device  ──[E2E encrypted payload]──►  relay  ──[E2E encrypted payload]──►  your other device
                                             │
                                  sees: device id + timestamp
                                  cannot see: content
```

If you never enable the relay, none of this applies — Koan stays fully local.

## What never leaves

- Your `data/` directory contents (entities, database, vectors, memory,
  journal, context, logs).
- Raw personal data in `pii/`.
- Your encrypted credentials.

## Deleting your data

Because storage is local and file-based, you control it directly: stop Koan and
remove or back up the `data/` directory (or specific subfolders). There is no
remote copy to chase unless you enabled the relay, in which case revoke the
device and clear its local store.

## See also

- [ARCHITECTURE.md](ARCHITECTURE.md) — how the pieces fit together
- [RELAY_AND_SATELLITE.md](RELAY_AND_SATELLITE.md) — the opt-in connectivity
- [THREAT_MODEL.md](THREAT_MODEL.md) — what to watch out for
