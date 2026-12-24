#!/usr/bin/env bash
# Delete old rollback builds of the frontend, keeping the 2 newest.
#
#   ./deploy/homeserver/prune_rollbacks.sh --dry-run   only list what would go
#   ./deploy/homeserver/prune_rollbacks.sh             delete
#
# A deploy that swaps builds leaves the old one in frontend/dist-prev-<commit>,
# and nothing else removes it. Only real folders with that name, directly inside
# frontend/, are ever deleted, and never the one the site is being served from.
# Written for the bash 3.2 that ships with macOS as well as Linux.
set -euo pipefail

KEEP=2

DRY_RUN=0
case "$#:${1:-}" in
  0:) ;;
  1:--dry-run) DRY_RUN=1 ;;
  *) echo "usage: $0 [--dry-run]" >&2; exit 2 ;;
esac

cd "$(dirname "${BASH_SOURCE[0]}")/../../frontend"

# Without a working live build, any of the old ones may still be needed.
if [ ! -s dist/index.html ]; then
  echo "[prune] no live build in frontend/dist; keeping every rollback build"
  exit 0
fi

builds=()
for path in dist-prev-*; do
  # Skips files, links, and the live build if dist is a link to it.
  if [ -d "$path" ] && [ ! -L "$path" ] && [ ! "$path" -ef dist ]; then
    builds+=("$path")
  fi
done

if [ "${#builds[@]}" -le "$KEEP" ]; then
  echo "[prune] ${#builds[@]} rollback build(s), at most $KEEP kept; nothing to delete"
  exit 0
fi

# Renaming a folder leaves its date alone, so this compares when each was built.
# Folders with the same date never push each other out.
for path in "${builds[@]}"; do
  newer=0
  for other in "${builds[@]}"; do
    if [ "$other" -nt "$path" ]; then
      newer=$((newer + 1))
    fi
  done
  if [ "$newer" -lt "$KEEP" ]; then
    echo "[prune] keeping frontend/$path"
  elif [ "$DRY_RUN" -eq 1 ]; then
    echo "[prune] would delete frontend/$path"
  else
    echo "[prune] deleting frontend/$path"
    rm -rf -- "./$path"
  fi
done
