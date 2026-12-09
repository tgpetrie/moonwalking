# Moonwalking Agent Workflow

These rules apply to every agent working in this repository.

## Canonical repository

- Use the active Moonwalking Git checkout connected to the project's authoritative remote. Its local path may differ between computers and does not need to be inside OneDrive.
- Confirm the checkout with `git remote -v`, `git status --short --branch`, and `git worktree list` before making changes.
- For local-only work, keep both the checkout and its Git common directory outside OneDrive or other synced folders. Verify with `git rev-parse --show-toplevel --absolute-git-dir --git-common-dir`. A worktree outside OneDrive is insufficient if its Git storage still points into OneDrive.
- Do not use `DEVv\recovered\Moonwalking` for development, merging, or history repair.
- Treat committed Git history as the source of truth. Imported chat history provides context but does not override the repository state.
- For another-computer and master-PC access procedures, read `docs/ai/WORK_FROM_ANYWHERE.md`.

## Working with other AIs

Several AIs (Claude, Codex, Gemini and others) work in this repository, often
at the same time. These rules keep them from overwriting each other.

### Main is the single source of truth

- `main` on GitHub is the only authoritative version of the project. Anything
  not merged to `main` is work in progress.
- Before starting any task, pull the latest `main`
  (`git fetch origin` then branch from or merge `origin/main`). Never start new
  work from an old local branch.
- Changes reach `main` only through a pull request. Do not commit or push
  directly to `main`.

### One AI, one branch, one folder

- Each AI works on its own branch, in its own worktree folder. Branch names
  start with the AI's name, for example `claude/...` or `codex/...`.
- Claude's home folder on Tom's Windows PC is
  `C:\Users\tgpet\Projects\Moonwalking-Claude`. Other AIs use their own
  `C:\Users\tgpet\Projects\Moonwalking-<Name>` folders.
- Only one AI edits a folder at a time. Never edit files in another AI's
  worktree, even to fix something small. Ask for the change, or make it on
  your own branch.

### Sharing one feature

When several AIs work on the same feature, they share one feature branch and
take turns:

1. Pull the latest feature branch.
2. Do your piece of work.
3. Commit it with a clear message.
4. Push it, so the next AI starts from your work.

Never leave a turn with uncommitted or unpushed changes on a shared branch.

### Working in parallel

To work on the same feature at the same time, either:

- split the work by files, so no two AIs touch the same file, or
- give each AI its own sub-branch off the feature branch
  (for example `feature/x-claude` and `feature/x-codex`), then merge each
  sub-branch back into the feature branch through a reviewed merge.

Resolve overlapping work through commits and reviewed diffs, not by copying
files between worktrees.

### Protect other work

- Never delete, reset, clean or remove another worktree that has uncommitted
  edits. Check `git worktree list` and that folder's `git status` first.
- Do not switch branches, merge, rebase, reset, restore, clean or discard
  changes until every uncommitted file has been identified and preserved.

## Before changing files

1. Run `git fetch --all --prune` and bring your branch up to date with `origin/main`.
2. Inspect `git status --short --branch`, recent `git log`, `git worktree list`, and the current diff.
3. Read `docs/ai/AI_INDEX.md`, `HANDOFF.md`, and `MW_BACKLOG.md`.
4. Check whether another agent has active or uncommitted work that overlaps the requested files.

## Handoff requirements

Before handing work to another agent or declaring it complete:

1. Run the relevant tests and checks.
2. Commit coherent changes with a descriptive message.
3. Push the branch unless the user explicitly requests a local-only checkpoint.
   When the work is ready for `main`, open a pull request; merge only after Tom approves.
4. Report the branch, commit, checks run, and any remaining modified or untracked files.
5. For the instant-radar lane, update `docs/ai/RESUME_HERE.md` and
   `docs/ai/ACTIVE_WORK.json` whenever the active branch, implementation
   checkpoint, review ownership/status, evidence location, gates or next
   action changes. Push the checkpoint with the work. Keep code-commit
   references distinct from later documentation-only commits, preserve other
   agents' status unless verified, and carry a pointer forward if the active
   branch changes. Another computer/session must be able to resume from GitHub.
