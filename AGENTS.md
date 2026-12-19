# Repository workflow

- Never push directly to `main` or bypass branch protection or required checks.
- Make changes on a branch and open a pull request. Wait for all applicable
  checks to pass and required reviews to complete before merging.
- Releases go through a version-bump PR: run **Create Release** on `main`, review
  the `release/<version>` PR (it changes only `remarkablesync/__version__.py`),
  and merge it. **Publish Release** then tags that commit and builds the release.
  Keep code changes out of that PR and never tag or push versions by hand.
