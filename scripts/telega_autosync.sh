#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$HOME/TELEGA_CAPTURE/TELEGA_CAPTURE_GIT"
PHONE="$HOME/storage/shared/Download/TELEGA_CAPTURE_MTPROTO"
REPO_ID="1yCeRR_FBtFdqo93nea79laCavm5cUq4e"
TRAINING_ID="1H_kujUq-0UsPP6egzwgmLZgjlv4o4oY-"
MTPROTO_ID="1JlN5GTe6da0MDNPL0azP8qLv4t2gByer"
CACHE="$HOME/.cache/telega-capture"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
LOG="$CACHE/autosync.log"
mkdir -p "$CACHE"
exec > >(tee -a "$LOG") 2>&1
echo "[$(date -Is)] START $*"
die() { echo "ERROR: $*"; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || die "Required command missing: $1"; }
need git
need rclone
[[ -d "$ROOT/.git" ]] || die "Project checkout not found: $ROOT"
MODE=auto
if [[ $# -gt 0 ]]; then MODE="$1"; fi
pull_training_from_drive() {
  mkdir -p "$ROOT/training-examples"
  rclone copy --drive-root-folder-id "$TRAINING_ID" \
    --ignore-existing --checksum --stats 1s --stats-one-line \
    --exclude 'SYNC_BACKUPS/**' \
    --exclude '*.bak' \
    --exclude '*_DRIVE_PRE_*' \
    gdrive: "$ROOT/training-examples"
}
copy_phone_to_drive() {
  [[ -d "$PHONE" ]] || { echo "PHONE_SOURCE_MISSING: $PHONE"; return 0; }
  rclone copy --drive-root-folder-id "$MTPROTO_ID" \
    --update --checksum --stats 1s --stats-one-line \
    --exclude '**/config.json' \
    --exclude '**/config_*account*.json' \
    --exclude '**/*.session*' \
    --exclude '**/telega_favorites_login_tmp.py' \
    --exclude '**/*.sqlite3' \
    --exclude '**/capture.lock' \
    "$PHONE" gdrive:
}
push_tracked_project_to_drive() {
  local list="$CACHE/tracked-files.txt"
  git -C "$ROOT" ls-files |
    while IFS= read -r path; do
      case "$path" in
        data/*|config.json|*/config.json|config_*account*.json|*/config_*account*.json|*.session*|*/telega_favorites_login_tmp.py|telega_favorites_login_tmp.py|*.sqlite3|*/capture.lock)
          continue
          ;;
      esac
      printf '%s\n' "$path"
    done >"$list"
  rclone copy --drive-root-folder-id "$REPO_ID" \
    --files-from "$list" --update --checksum --stats 1s --stats-one-line \
    "$ROOT" gdrive:
}
auto_sync() {
  [[ "$(git -C "$ROOT" branch --show-current)" == "main" ]] || die "Autosync runs only on main"
  [[ ! -e "$ROOT/.git/rebase-merge" && ! -e "$ROOT/.git/rebase-apply" ]] || die "Git rebase is in progress"
  git -C "$ROOT" diff --cached --quiet || die "Staged changes exist; autosync paused"
  pull_training_from_drive
  copy_phone_to_drive
  git -C "$ROOT" add -u -- channel_rules.json PARSER_SPEC.md source_categories.json scripts src/telega_capture
  if [[ -d "$ROOT/training-examples" ]]; then
    find "$ROOT/training-examples" -maxdepth 1 -type f -name '*.jsonl' \
      ! -name '*_DRIVE_PRE_*' -print0 |
      xargs -0 -r git -C "$ROOT" add --
  fi
  if [[ -d "$ROOT/learned-corrections" ]]; then
    find "$ROOT/learned-corrections" -type f -name '*.jsonl' \
      ! -name '*.bak*' -print0 |
      xargs -0 -r git -C "$ROOT" add --
  fi
  if ! git -C "$ROOT" diff --cached --quiet; then
    git -C "$ROOT" commit -m "Autosync reviewed TELEGA_CAPTURE data $STAMP"
  fi
  git -C "$ROOT" fetch --progress origin
  git -C "$ROOT" rebase origin/main
  git -C "$ROOT" push --progress origin main
  push_tracked_project_to_drive
}
case "$MODE" in
  auto) auto_sync ;;
  pull)
    git -C "$ROOT" diff --quiet && git -C "$ROOT" diff --cached --quiet ||
      die "Tracked local edits exist; refusing pull"
    git -C "$ROOT" pull --ff-only origin main
    pull_training_from_drive
    ;;
  status)
    git -C "$ROOT" status --short --branch
    rclone listremotes
    ;;
  *) die "Usage: telega_autosync.sh {auto|pull|status}" ;;
esac
echo "[$(date -Is)] COMPLETE $MODE"
