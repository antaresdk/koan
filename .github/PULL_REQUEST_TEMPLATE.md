# Pull request

## Summary

<!-- What does this PR change and why? -->

## Related issues

<!-- e.g. Fixes #123 -->

## Tier

<!-- Which tier does this touch? -->
- [ ] Core (local only)
- [ ] Connected (relay / satellite)
- [ ] Gated (experimental, off by default)

## Checklist

- [ ] I read [CONTRIBUTING.md](../CONTRIBUTING.md).
- [ ] My change does not depend on an Excluded-tier subsystem (see [docs/TIERS.md](../docs/TIERS.md)).
- [ ] I added/updated tests and they pass (`python -m pytest -q`).
- [ ] I did not introduce new network calls or telemetry (Koan is local-first).
- [ ] No secrets, credentials, or `data/` contents are included in this diff.
- [ ] New experimental features are behind a feature flag and off by default.
- [ ] I updated relevant docs under `docs/`.
- [ ] Commits are signed off (`git commit -s`, per the DCO).
