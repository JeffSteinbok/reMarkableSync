# Agent instructions

- Never push directly to `main`, and never bypass branch protection or rulesets (including with admin tokens). All changes go through a pull request.
- Wait for every required check to pass before merging a PR. Do not merge with failing or pending checks.
- Releases go through a version-bump PR: run the **Release Automation** workflow, which opens a `release/X.Y.Z` (or `prerelease/X.Y.Z`) PR that only changes `remarkablesync/__version__.py`. Merging it triggers **Publish Release**, which tags and builds that exact commit.
- Do not create tags or release commits by hand.
