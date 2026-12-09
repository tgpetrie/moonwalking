# Claude local workspace

Updated December 8, 2026.

On Tom's Windows PC, open this folder in Claude:

`C:\Users\tgpet\Projects\Moonwalking-Claude`

It is a worktree of the local repository at `C:\Users\tgpet\Projects\Moonwalking`
(Git common directory `C:\Users\tgpet\Projects\Moonwalking\.git`). Both the
working files and the common Git directory are outside OneDrive.

Its current branch is `claude/project-thread-isojsj`, cut from `origin/main` at
`13b067b1` (Paper decision loop slice 2A, #50). Start new Claude work from the
latest `origin/main`, not from older local branches.

## Older branches kept as they were

- `claude/local-review` (pushed, `929fdf16`) is 239 commits behind main. Its one
  commit not on main is the Claude design pass export (`docs/claude-design-pass`).
  It was left untouched; merge or cherry-pick it only if that design pass is wanted.
- Several other worktrees under `C:\Users\tgpet\Projects` and
  `Moonwalking\.claude\worktrees` hold uncommitted edits. Do not reset, delete or
  clean them; check `git worktree list` and each one's status before touching it.

## Already on main (no action needed)

These lanes from the previous version of this note have all landed on main:
the `codex/integrate-production` checkpoint (`51c35fb1`), the Cycle read and
Industry Pulse UI (`aa59e330`, `d74f5fe3`), and the cycle strategist routes and
Phase 2 (`464e7f3`). Main has since moved on through PRs #39 to #50 (design
system doc, freshness and signal lanes, Coinbase paper pilot Stage 2, paper
decision loop slices 1 and 2A).

## Instant Radar coverage reconciliation · resolved

- The same-millisecond false pass (an audit failure and resubscription in the
  same millisecond on a reused connection ID) was fixed by continuity epochs in
  `d80418ed`, on main since November 4 with the bounded reconciliation
  `a82f182f` and Claude's second probe set `055d5900`.
- Claude's review branch `claude/instant-coverage-reconciliation` (tip
  `1af0a64a`) is fully contained in main by patch; nothing on it is outstanding.
- A December 8 offline replay compared the pre-fix and fixed code on the same
  input (`input_sha256` `4b4a56ec…`, 63,258 packets, BTC, SOL, ALCX, AURORA).
  Both reconcile 33 of 33 failed proofs with 0 unreconciled and 0 conflicts;
  14,363 of 14,396 proofs verify. Outputs are under
  `C:\Users\tgpet\.moonwalking\analysis\coverage-replay-20261209-base` and
  `...-fixed` (each has `REPORT.json`). This is an offline check only: feed gate,
  full-feed and quote coverage remain unverified and nothing is live.

## Instant book/publication review · merged

- A separate Claude cloud session reviewed the offline book and publication
  clocks on `claude/instant-book-publication-review-20261104`. It found two book
  defects (B1 heartbeat knowledge time, B2 string-compared BBO clock), fixed both
  in `instant_book.py`, and found no publication defect.
- Codex merged it to main on November 4 as `5ff6a8fb`. Report:
  [CLAUDE_BOOK_PUBLICATION_REVIEW_20261104.md](../research/reviews/CLAUDE_BOOK_PUBLICATION_REVIEW_20261104.md).
  Later book work (`90ac9932`, snapshot staging through subscription
  acknowledgment, November 8) builds on it.
- The only commit on that branch not on main is `b95df554`, a handoff pointer
  that is now superseded by this note. Nothing is pending.

## Resume safely

Read `AGENTS.md`, `CLAUDE.md`, `docs/ai/AI_INDEX.md`, the top of `HANDOFF.md`, and
`MW_BACKLOG.md`. Check remote, branch, status, worktrees, and the Git common
directory. Work only in this Claude worktree; review and merge commits to
coordinate with Codex instead of editing Codex's active files. Port 5003 is the
always-on collector; never stop it.

This transfers code and Git history only. Secrets, runtime databases, and local
dependencies have not been copied from OneDrive. Do not scan the old checkout
or copy its environments to make startup work. Install dependencies locally;
coordinate a separate, deliberate migration if existing application data is needed.
