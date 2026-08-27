# Contributing to Koan

Thanks for your interest in improving Koan. This document explains how to
contribute and what to expect.

## Important: this repository is a projection

The public `koan` repository is a **curated, one-way projection** of a larger
private codebase. The private tree is the source of truth for the Core tier;
the public repo is generated from it and accepts contributions on top.

Practical consequences:

- **Some directories are intentionally absent** (see [docs/TIERS.md](docs/TIERS.md)).
  Don't add code that depends on Excluded-tier subsystems (identity/PII graph,
  resource connectors, the hosted relay server) — such PRs cannot be merged.
- **Gated-tier code ships disabled.** New experimental features should be behind
  a feature flag and off by default.
- Maintainers reconcile accepted public changes back into the private tree, so
  please keep PRs focused and well-described to make that review tractable.

## Ground rules

By participating you agree to our [Code of Conduct](CODE_OF_CONDUCT.md).

- Be respectful and constructive.
- Keep changes scoped. One logical change per pull request.
- Don't introduce new runtime network calls or telemetry. Koan is local-first.
- Never commit secrets, credentials, tokens, API keys, or personal data.
- Don't commit anything from a `data/` directory.

## Development setup

```bash
git clone https://github.com/antaresdk/koan.git
cd koan
python -m venv .venv
# Windows: .venv\Scripts\activate   |   Linux/mac: source .venv/bin/activate
pip install -r requirements.txt
pip install -r requirements-dev.txt   # if present
```

Run the GUI locally with `python -m koan gui` (see [docs/QUICKSTART.md](docs/QUICKSTART.md)).

## Before you open a pull request

1. **Tests.** Add or update tests for your change and run the suite:
   ```bash
   python -m pytest -q
   ```
2. **Lint / types.** Keep the code clean (formatting, linting, type checks as
   configured in the repo).
3. **No secrets / no data.** Double-check your diff for credentials, tokens, or
   anything from `data/`. CI runs a secret/PII scan and will fail the PR.
4. **Scope.** Don't refactor unrelated code, and don't add features beyond what
   the PR describes.
5. **Docs.** If you change behavior, update the relevant doc under `docs/`.

## Commit and PR conventions

- Write clear, imperative commit messages ("Add X", "Fix Y").
- Reference related issues (`Fixes #123`).
- Fill out the pull request template.
- Mark work-in-progress PRs as drafts.

## Reporting bugs and requesting features

- **Bugs / features:** open an issue using the appropriate template.
- **Security vulnerabilities:** do **not** open a public issue. Follow the
  [Security Policy](SECURITY.md).

## Developer Certificate of Origin

By submitting a contribution you certify that you wrote it or otherwise have the
right to submit it under the project's Apache-2.0 license (per the
[DCO](https://developercertificate.org/)). Sign your commits with `git commit -s`.

## License of contributions

Unless you state otherwise, contributions are submitted under the
[Apache License 2.0](LICENSE), consistent with the rest of the project.
