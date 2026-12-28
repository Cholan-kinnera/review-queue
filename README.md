# Review queue

[fossasia/eventyay](https://github.com/fossasia/eventyay) gets hundreds of pull requests a month, and several people often fix the same issue. This project helps on both sides:

- **Maintainers** see what to review next, and which pull requests compete: **[open the page](https://cholan-kinnera.github.io/review-queue/)**.
- **Contributors** check that an issue is free before they write code.

It reads public GitHub data, never writes to GitHub, and makes no AI calls. It is an unofficial project by a contributor.

## Command line

You need [uv](https://docs.astral.sh/uv/). `check` and `--live` also need a logged-in [`gh`](https://cli.github.com/).

```sh
uv tool install git+https://github.com/Cholan-kinnera/review-queue
review-queue check 7918
```

| Command | Shows |
|---|---|
| `check <number>` | Whether an issue is free to work on, or what a pull request is waiting for |
| `next` | Pull requests waiting on a maintainer, in review order |
| `same` | Open pull requests that fix the same issue |
| `issues` | New issues, with similar older ones |
| `basics` | Pull requests missing an issue, tests, screencast or passing CI |

Every result has a link. Add `--json` for scripts. `check` exits with 0 when nothing blocks the issue, 1 when something does, and 2 when it could not tell. The lists use the last published data; add `--live` to read GitHub now, which takes about a minute.

## Coding agents

In Claude Code:

```sh
claude plugin marketplace add Cholan-kinnera/review-queue
claude plugin install review-queue@review-queue
```

For other agents, copy [`skills/review-queue`](skills/review-queue/SKILL.md) into the agent's skills folder.

It works alongside [Arnstack](https://github.com/fossasia/arnstack). Use this to find out whether work is free or needs review, then Arnstack's `review` to read a diff or `triage-backlog` to prepare closures.

## What the rules mean

**Who acts next** (the first match wins)

| Lane | When |
|---|---|
| Draft or on hold | The PR is a draft or has the `On Hold` label |
| Author | Merge conflict, failing or cancelled CI, the `needs-screencast` label, or a change request newer than the last commit |
| Maintainer | Everything else |

**Order for maintainers:** passing CI and no conflict, then a linked `verified` issue, more approvals, fewer changed lines, and longest open. Each step only breaks ties in the one before. Priority labels are shown but don't change the order.

**Approvals** count people with write access. Bot approvals don't count, which matches Eventyay's own `approvals: k/3` label.

**Same issue** lists open PRs that close the same issue, or an issue that a merged PR already links. It does not pick a winner.

**Possibly related** compares the words in issue titles and descriptions. It is a hint to read both, not proof of a duplicate.

**Missing basics** lists facts only. The page does not guess whether a PR was written by AI, and it does not score people.

## Known limits

- Duplicate PRs that don't link an issue are not found.
- "Newer than the last commit" uses the commit's date, not the push date. Merging `dev` into a branch also counts as a new commit.
- A cancelled check counts as failing, although the author may not be at fault.
- Related issues are found by shared words, so the same bug in different words is missed. Only the last 180 days are searched.
- GitHub pauses scheduled workflows in a public repository after 60 days without activity. The page warns readers when it is more than 8 hours old.
- `check` does not read comments, where people also claim issues.

## Develop

```sh
python3 -m unittest test_review_queue.py
python3 review_queue.py        # writes site/index.html and site/queue.json
```

The font is [Public Sans](https://github.com/uswds/public-sans), under the [Open Font License](fonts/OFL.txt). The code is under the [MIT License](LICENSE).
