# Security Policy

## Reporting a vulnerability

**Do not open a public issue for security vulnerabilities.**

If you discover a security or privacy vulnerability, report it privately:

- Use GitHub's [private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)
  on this repository ("Security" tab → "Report a vulnerability"), or
- Email the maintainers (see the repository profile for contact).

Please include:

- A description of the issue and its impact
- Steps to reproduce (proof-of-concept if possible)
- Affected version / commit
- Any suggested remediation

We aim to acknowledge reports promptly and will keep you informed as we work on
a fix. Please give us reasonable time to address the issue before any public
disclosure.

## Supported versions

This project is in public **beta**. Security fixes are applied to the latest
release on the default branch. Older tags are not maintained.

## Scope and threat model

Koan is an autonomous agent that can be granted the ability to act on your
machine and across devices. Some important boundaries:

- **Local-first by default.** The Core tier does not send your data over the
  network. See [docs/DATA.md](docs/DATA.md).
- **Dangerous capabilities are off by default.** Computer control, vision,
  device automation, and autonomy (the "Gated" tier) ship disabled and must be
  explicitly enabled. Only enable them on machines/accounts you are comfortable
  giving an autonomous agent access to.
- **Relay/satellite are opt-in and end-to-end encrypted.** The relay routes
  traffic but cannot read message content. See
  [docs/RELAY_AND_SATELLITE.md](docs/RELAY_AND_SATELLITE.md).
- **Personal data isolation.** Raw personal data is confined to a dedicated,
  isolated store and kept out of the general graph.

For the full picture, see [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md).

## Good security hygiene for operators

- Never commit secrets, credentials, tokens, or anything from a `data/`
  directory. The repository `.gitignore` is configured to help prevent this.
- Treat the local `data/` directory as sensitive — it contains your memory,
  context, and encrypted credentials.
- Revoke a device's access (relay token / beta approval) if a device is lost or
  compromised.
