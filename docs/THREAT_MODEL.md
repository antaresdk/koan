# Threat model

Koan can be granted the ability to act autonomously on your machine and across
your devices. This document describes what that means for security and how the
design limits the blast radius. Read it before enabling anything in the
**Gated** tier or the **Connected** tier.

## What Koan is

- A local process that reads/writes a local `data/` directory.
- An agent that can call tools (files, code, web) and — if you enable it —
  control a computer or paired devices.
- Optionally networked, via an opt-in, end-to-end-encrypted relay.

## Assets to protect

- Your local data (`data/`): memory, context, journal, chat history.
- Raw personal data (isolated in `data/pii/`).
- Credentials (`data/config/credentials.enc`, encrypted at rest).
- Your computer and accounts, if Gated capabilities are enabled.
- Your paired devices, if Connected is enabled.

## Trust boundaries

1. **Local process ↔ disk.** Koan trusts the local `data/` directory. Anyone
   with access to that directory can read your memory and (encrypted)
   credentials. Protect it with OS-level file permissions and disk encryption.
2. **Agent ↔ tools.** Tools are powerful. A dispatch guard (circuit breaker)
   limits runaway/looping tool calls, but tools you enable can take real action.
3. **Device ↔ relay (opt-in).** Content is end-to-end encrypted; the relay sees
   routing metadata only. The relay server is trusted for *availability and
   routing*, not for *confidentiality of content*.
4. **Model ↔ inputs.** The LLM processes untrusted content (web pages, files,
   messages). Treat model output and tool arguments derived from such content as
   potentially adversarial.

## Primary risks and mitigations

### Prompt injection
Untrusted content (web pages, files, device messages) may try to manipulate the
agent into taking unwanted actions.
- **Mitigation:** dangerous capabilities are off by default; the tool guard
  limits loops; review what you enable. When using web/file tools on untrusted
  content, keep Gated capabilities disabled.

### Over-broad autonomous action
A Gated-tier agent could take actions you didn't intend.
- **Mitigation:** Gated features ship disabled and are opt-in per capability.
  Enable them only on machines/accounts you accept the agent acting on.

### Credential exposure
Secrets are needed for some integrations.
- **Mitigation:** credentials are stored encrypted at rest; raw personal data is
  isolated to `data/pii/`. Never commit `data/` or secrets (the `.gitignore`
  helps prevent this).

### Relay compromise (Connected)
If the relay were compromised, what's exposed?
- **Mitigation:** end-to-end encryption means a compromised relay sees routing
  metadata (device id, timestamps), not message content. Revoke a device's
  access if it is lost or compromised.

### Lost or stolen device (Connected)
- **Mitigation:** revoke the device token / access on the relay. Clear the
  device's local store.

## Operator responsibilities

- Run Koan under an OS account with appropriate file permissions; use disk
  encryption.
- Keep the `data/` directory private and backed up.
- Only enable Gated capabilities deliberately and on suitable machines.
- Rotate/revoke credentials and device access when needed.
- Keep Koan and its model runtime updated.

## Out of scope

- The hosted relay server's own operational security (it is a separate, private
  service not included in this repository).
- The security of third-party model runtimes and dependencies (see their
  upstreams).
- Physical access to an unlocked machine running Koan.

## Reporting

Found a vulnerability? Follow [../SECURITY.md](../SECURITY.md). Do not open a
public issue.
