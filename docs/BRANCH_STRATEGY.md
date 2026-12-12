# Repository branches / 版本分支

## Current workflow

The owner reserves protected `main` for the accepted version running on the actual host.
The public `codex/service-weave-20261212` branch is a reviewed source selection based on
`origin/main`. Its public commit must have no private repository history as a parent.
Use the active integration source for ongoing work and keep one writer per worktree.
Preserve uncommitted work. A public review snapshot cannot replace a deployment checkout.
Record the public commit, internal source, running release and acceptance evidence separately.
A public push never activates a host.

| Branch | Role |
|---|---|
| `main` | Protected release line for the verified operational version |
| `codex/service-weave-20261212` | Source review only. Keep the original history and leave host material out |
| `codex/<task>` | Isolated implementation or review against the current integration source |
| `codex/mainline` | Historical integration line; not a new base or PR target |
| `collab/agent-workspace`, `collab/*` | Historical collaboration references; preserve existing work |
| `nicegui-self-hosted` | Matching platform release snapshot |
| `streamlit-cloud` | Read-only historical Streamlit reference |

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
- `nicegui-self-hosted` is not a second implementation line. Update it only
  when it represents the matching verified platform release.
