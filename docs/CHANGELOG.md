# Changelog

Every change to this repository is recorded here, newest first. Update it in the same commit as the change. Release
notes with upgrade steps and what was checked live in `docs/releases/<version>.md`.

## Unreleased
- Static demo on GitHub Pages: `VITE_DEMO=true` swaps the API for in-browser synthetic data (`frontend/src/api/demo.ts`, tested), new `pages` workflow, responsive layout and focus/hover/transition feedback. The Docker app is unchanged.
- `release` workflow also publishes the `api` and `web` images to GitHub Packages (GHCR) as `vX.Y.Z` and `latest`, signed with cosign. Nothing is deployed. Repository topics added.
- Release process: `VERSION`, this changelog, `docs/releases/`, `CONTRIBUTING.md` and the `release` workflow, which
  creates the GitHub Release when `VERSION` changes on `main`. No application code changed.

## Release 0.2.0
First tracked release. It records the state of `main` at the time the release process was added; see
[releases/0.2.0.md](releases/0.2.0.md) and [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) for what is built.
