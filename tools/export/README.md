# Export / projection tooling

This directory contains the machinery that produces the **public** `koan`
repository from the **private** `koan` source tree.

## Why a projection?

The private tree is the source of truth for the Core tier. The public repo is a
curated, **one-way** projection of it: only whitelisted paths are published, and
some files are trimmed (e.g. graph-ingest wiring is removed from the relay
client). This keeps internal-only subsystems and any sensitive material out of
the public release while letting us develop in one place.

Only `source/` is published from the private tree. Do not copy sibling-repo
marketing assets into this repository root.

## Files

- **`projection.manifest.json`** — the whitelist. Defines:
  - `source_root` / `source_subdir` — where the private tree is (relative to the
    public repo root, e.g. `..\koan\source`).
  - `include_globs` — what to publish (WHITELIST).
  - `exclude_globs` — hard exclusions applied on top of includes.
  - `trim` — files that need manual editing after copy.
  - `secret_scan` — regex heuristics; the exporter refuses to write if any match.
- **`publish_oss.ps1`** — the exporter. Reads the manifest, scans for
  secrets/PII (fail-closed), and copies whitelisted files into `source/`.

The whitelist includes `src/mind/third_party/**`, including `NOTICES.md` and
the complete upstream license texts it contains. The exporter refuses a
selection that includes third-party files without that notices file. On a
write run it also generates the `Third-party code` section in the root
`NOTICE`, linking to `source/src/mind/third_party/NOTICES.md`; reruns preserve
the section without duplicating it. `-DryRun` changes neither file.

## Usage

From the public repo root, with the private `koan` repo checked out next to
it (`..\koan`):

```powershell
# Preview what would be copied — writes nothing
pwsh tools/export/publish_oss.ps1 -DryRun

# Perform the projection (overwrite existing projected files)
pwsh tools/export/publish_oss.ps1 -Force
```

The exporter **never commits or pushes.** After running it:

1. Manually apply the trims listed in `manifest.trim` (e.g. strip graph-ingest
   from `relay_connect.py`).
2. Review the full diff (`git diff`, `git status`).
3. Run the test suite.
4. Commit, and push only after review.

## Safety guarantees

- **Whitelist, not blacklist.** A file is published only if it explicitly
  matches `include_globs` and does not match `exclude_globs`. New private files
  are *not* published by default.
- **Fail-closed secret scan.** If any secret/PII heuristic matches, the exporter
  aborts and writes nothing.
- **No history leakage.** The exporter copies file contents only; it does not
  carry over the private git history.
- **No auto-commit / no auto-push.** Publishing is always a deliberate, reviewed
  step.

## Maintaining the manifest

When you add a new Core-tier module privately and want it public, add its path to
`include_globs`. When you add internal-only code, make sure it is covered by
`exclude_globs` (or simply not in `include_globs`). Keep the tier mapping in
[../../docs/TIERS.md](../../docs/TIERS.md) in sync.
