# Contributing

## Workflow
1. Branch from `main` (`task/<name>`), make the change, run `just ci` (and `just test`).
2. Add a line under **Unreleased** in [docs/CHANGELOG.md](docs/CHANGELOG.md) in the same commit.
3. Use Conventional Commit messages (`feat:`, `fix:`, `docs:`, `build:`, `ci:`).
4. Open a pull request; CI must pass before merge.

## Releasing
Versions are `MAJOR.MINOR.PATCH`; while `0.x`, GitHub Releases are marked pre-release. `VERSION` is the only place the
number is written, and `backend/pyproject.toml` must equal it.

1. Branch `task/release-X.Y.Z`.
2. Set `VERSION` and `backend/pyproject.toml` to `X.Y.Z`.
3. Add `docs/releases/X.Y.Z.md` (Highlights, Upgrade notes, What was checked, Known issues).
4. In `docs/CHANGELOG.md`, move **Unreleased** entries under a new `## Release X.Y.Z` heading.
5. Merge to `main`. The `release` workflow runs CI, then creates GitHub Release `vX.Y.Z`. An existing release is never
   changed; a merge that does not change `VERSION` creates nothing.
6. Deploy: Actions > `deploy` > Run workflow, tag `vX.Y.Z` (staging, then production after approval). Pushing a `v*`
   tag by hand also starts `deploy`.
