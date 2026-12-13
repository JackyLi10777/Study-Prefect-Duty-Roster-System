# Repository branches / 版本分支

## Current workflow

Protected `main` carries the reviewed public source. Use a pull request and the required checks.
Start public contributions from `origin/main` and use a short-lived topic branch.
Keep private history, operational files and credentials in the integration repository.
Record each public source selection separately from the release candidate and installed version.

## Historical branches

`codex/mainline`, `codex/rc32-ui-command-id-fix` and `collab/agent-workspace` belong
to earlier integration work. The `streamlit-cloud` and `nicegui-self-hosted` branches
have been retired. Use the preserved release tags and the deployment records when
identifying a historical build.

Full task rules are in [AI Agent Git Guide](AI_AGENT_GIT_GUIDE.md).
These documentation changes do not change remote protection rules.

## Source and integration rules

- Record the intended base SHA. Fetch when working with a remote. Use the verified local source for independent integration work.
- Review explicit paths and commit by concern. Never stage an unreviewed
  `git add -A` or `git add .`.
- Integrate completed peer work from an immutable SHA and a reviewed functional
  difference. Do not cherry-pick stale giant patches or overwrite whole modules
  to resolve competing implementations.
- Shared changes with the same Git tree are one source, not two independent
  implementations. Preserve the accepted behavior tests from both sources.
- If main advances, synchronize by a normal reviewed merge and revalidate.
  Never rebase or amend already shared history.
- Keep credentials, runtime databases, logs and unapproved data out of commits.
- Preserve immutable release tags and historical evidence. Never replace shared
  history. GitHub can delete a task branch when its PR merges. Protect long-lived
  branches and review their purpose before changing those rules.
- For authorized manual cleanup, check that the exact tip was integrated, exclude
  live worktrees and open reviews, verify a recoverable copy, then remove only
  unchanged references. Keep unmerged work and deployment or rollback references.
  See [the Git guide](AI_AGENT_GIT_GUIDE.md#分支整理).
