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
LOCK="$CACHE/autosync.lock"
LOCK_HELD=0
SYNC_PENDING_PR=0

mkdir -p "$CACHE"
exec > >(tee -a "$LOG") 2>&1
echo "[$(date -Is)] START $*"

die() { echo "ERROR: $*"; exit 1; }
on_error() {
  local rc=$?
  echo "ERROR: command failed at line ${BASH_LINENO[0]:-?} (exit $rc); COMPLETE withheld"
  exit "$rc"
}
trap on_error ERR

need() { command -v "$1" >/dev/null 2>&1 || die "Required command missing: $1"; }
need git
need rclone

[[ -d "$ROOT/.git" ]] || die "Project checkout not found: $ROOT"

MODE=auto
if [[ $# -gt 0 ]]; then MODE="$1"; fi

# This denylist is used by every Drive copy/check and by the Git staging filter.
SECRET_EXCLUDES=(
  "config.json"
  "config_*.json"
  "*.session*"
  "telega_favorites_login_tmp.py"
  "*.sqlite3"
  "capture.lock"
)
rclone_filter_args() {
  local pattern
  for pattern in "${SECRET_EXCLUDES[@]}"; do
    printf '%s\0' --exclude "$pattern" --exclude "**/$pattern"
  done
}
RCLONE_FILTER_ARGS=()
while IFS= read -r -d '' arg; do RCLONE_FILTER_ARGS+=("$arg"); done < <(rclone_filter_args)

is_secret_path() {
  local rel="${1#./}" pattern
  for pattern in "${SECRET_EXCLUDES[@]}"; do
    if [[ "$rel" == "$pattern" || "$rel" == */"$pattern" ]]; then
      return 0
    fi
  done
  return 1
}

rclone_copy() {
  local folder_id="$1"
  shift
  rclone copy --drive-root-folder-id "$folder_id" "${RCLONE_FILTER_ARGS[@]}" "$@"
}
rclone_check() {
  local folder_id="$1"
  shift
  rclone check --drive-root-folder-id "$folder_id" "${RCLONE_FILTER_ARGS[@]}" "$@"
}

acquire_lock() {
  if ! mkdir "$LOCK" 2>/dev/null; then
    local owner="unknown"
    if [[ -f "$LOCK/pid" ]]; then
      IFS= read -r owner <"$LOCK/pid" || owner="unknown"
    fi
    die "Autosync lock exists ($LOCK, pid=$owner); verify stale locks manually"
  fi
  if ! printf '%s\n' "$$" >"$LOCK/pid"; then
    rmdir "$LOCK" 2>/dev/null || true
    die "Unable to write autosync lock"
  fi
  LOCK_HELD=1
}
release_lock() {
  [[ "$LOCK_HELD" -eq 1 ]] || return 0
  local owner=""
  if [[ -f "$LOCK/pid" ]]; then
      IFS= read -r owner <"$LOCK/pid" || owner="unknown"
    fi
  if [[ "$owner" == "$$" ]]; then
    rm -f "$LOCK/pid"
    rmdir "$LOCK" 2>/dev/null || true
  fi
}
if [[ "$MODE" != status ]]; then
  acquire_lock
  trap release_lock EXIT
fi

validate_channel_path() {
  local rel="$1"
  case "$rel" in
    ""|/*|..|../*|*/../*|*/..|*//*)
      die "Unsafe channel path"
      ;;
  esac
}
check_copy_integrity() {
  local folder_id="$1"
  shift
  rclone_check "$folder_id" --one-way --checksum --stats 1s --stats-one-line "$@"
}
pull_training_from_drive() {
  mkdir -p "$ROOT/training-examples"
  rclone_copy "$TRAINING_ID" --ignore-existing --checksum --stats 1s --stats-one-line \
    --exclude 'SYNC_BACKUPS/**' --exclude '*.bak' --exclude '*_DRIVE_PRE_*' \
    gdrive: "$ROOT/training-examples"
  check_copy_integrity "$TRAINING_ID" --exclude 'SYNC_BACKUPS/**' \
    --exclude '*.bak' --exclude '*_DRIVE_PRE_*' gdrive: "$ROOT/training-examples"
}
copy_phone_to_drive() {
  [[ -d "$PHONE" ]] || die "PHONE_SOURCE_MISSING: $PHONE"
  rclone_copy "$MTPROTO_ID" --ignore-existing --checksum --stats 1s --stats-one-line \
    "$PHONE" gdrive:
  check_copy_integrity "$MTPROTO_ID" "$PHONE" gdrive:
}
fetch_channel() {
  local rel="$1"
  validate_channel_path "$rel"
  local local_path="$PHONE/$rel"
  mkdir -p "$local_path"
  rclone_copy "$MTPROTO_ID" --ignore-existing --checksum --stats 1s --stats-one-line \
    "gdrive:$rel" "$local_path"
  check_copy_integrity "$MTPROTO_ID" "gdrive:$rel" "$local_path" || \
    die "Fetched channel differs from Drive; both copies preserved"
  printf '%s\n' "$rel" >"$CACHE/active-channel"
  echo "FETCHED_CHANNEL: $rel"
}
archive_channel() {
  local rel="$1"
  validate_channel_path "$rel"
  local local_path="$PHONE/$rel"
  [[ -e "$local_path" ]] || die "LOCAL_CHANNEL_MISSING: $rel"
  rclone_copy "$MTPROTO_ID" --ignore-existing --checksum --stats 1s --stats-one-line \
    "$local_path" "gdrive:$rel"
  check_copy_integrity "$MTPROTO_ID" "$local_path" "gdrive:$rel" || \
    die "Archive differs from Drive; both copies preserved"
  echo "ARCHIVED_AND_VERIFIED_LOCAL_RETAINED: $rel"
}
archive_active_channel() {
  [[ -f "$CACHE/active-channel" ]] || die "No active-channel marker; refusing finish-channel"
  local rel
  IFS= read -r rel <"$CACHE/active-channel"
  archive_channel "$rel"
  rm -f "$CACHE/active-channel"
}
archive_all_phone_data() {
  [[ -d "$PHONE" ]] || die "PHONE_SOURCE_MISSING: $PHONE"
  rclone_copy "$MTPROTO_ID" --ignore-existing --checksum --stats 1s --stats-one-line \
    "$PHONE" gdrive:
  check_copy_integrity "$MTPROTO_ID" "$PHONE" gdrive:
  echo "PHONE_PROJECT_FILES_ARCHIVED_LOCAL_RETAINED"
}

write_tracked_file_list() {
  local list="$1" path
  : >"$list"
  while IFS= read -r -d '' path; do
    is_secret_path "$path" && continue
    case "$path" in data/*) continue ;; esac
    printf '%s\n' "$path" >>"$list"
  done < <(git -C "$ROOT" ls-files -z)
}
reject_staged_secret_paths() {
  local path
  while IFS= read -r -d '' path; do
    if is_secret_path "$path"; then
      git -C "$ROOT" reset -q -- "$path" || true
      die "Secret-like staged path was unstaged and rejected"
    fi
  done < <(git -C "$ROOT" diff --cached --name-only -z)
}
push_tracked_project_to_drive() {
  local list="$CACHE/tracked-files.txt"
  write_tracked_file_list "$list"
  rclone_copy "$REPO_ID" --files-from "$list" --ignore-existing \
    --checksum --stats 1s --stats-one-line "$ROOT" gdrive:
  rclone_check "$REPO_ID" --files-from "$list" --one-way --checksum \
    --stats 1s --stats-one-line "$ROOT" gdrive:
}
auto_sync() {
  local branch path rel
  branch="$(git -C "$ROOT" branch --show-current)"
  [[ -n "$branch" ]] || die "Detached HEAD; autosync paused"
  [[ "$branch" != main ]] || die "Direct push to main is disabled; switch to a topic branch"
  git -C "$ROOT" check-ref-format --branch "$branch" >/dev/null
  [[ ! -e "$ROOT/.git/rebase-merge" && ! -e "$ROOT/.git/rebase-apply" ]] || die "Git rebase is in progress"
  git -C "$ROOT" diff --cached --quiet || die "Staged changes exist; autosync paused"

  pull_training_from_drive
  copy_phone_to_drive

  git -C "$ROOT" add -u -- channel_rules.json PARSER_SPEC.md source_categories.json scripts src/telega_capture
  if [[ -d "$ROOT/training-examples" ]]; then
    while IFS= read -r -d '' path; do
      is_secret_path "$path" || git -C "$ROOT" add -- "$path"
    done < <(find "$ROOT/training-examples" -maxdepth 1 -type f -name '*.jsonl' \
      ! -name '*_DRIVE_PRE_*' -print0)
  fi
  if [[ -d "$ROOT/learned-corrections" ]]; then
    while IFS= read -r -d '' path; do
      rel="${path#"$ROOT/"}"
      is_secret_path "$rel" || git -C "$ROOT" add -- "$path"
    done < <(find "$ROOT/learned-corrections" -type f -name '*.jsonl' ! -name '*.bak*' -print0)
  fi
  reject_staged_secret_paths
  git -C "$ROOT" diff --cached --check
  git -C "$ROOT" fsck --full --no-reflogs >/dev/null

  if ! git -C "$ROOT" diff --cached --quiet; then
    git -C "$ROOT" commit -m "Autosync reviewed TELEGA_CAPTURE data $STAMP"
  fi
  git -C "$ROOT" fetch --progress origin
  if ! git -C "$ROOT" rebase origin/main; then
    die "Rebase conflict; local and remote files were preserved for manual resolution"
  fi
  git -C "$ROOT" diff --check
  git -C "$ROOT" fsck --full --no-reflogs >/dev/null
  if ! git -C "$ROOT" push --progress origin "HEAD:refs/heads/$branch"; then
    die "Topic-branch push failed; no force push attempted"
  fi
  local local_sha remote_sha
  local_sha="$(git -C "$ROOT" rev-parse HEAD)"
  remote_sha="$(git -C "$ROOT" ls-remote --refs origin "refs/heads/$branch" | awk 'NR == 1 {print $1}')"
  [[ "$remote_sha" == "$local_sha" ]] || die "GitHub branch verification failed"
  push_tracked_project_to_drive
  echo "GITHUB_TOPIC_BRANCH_VERIFIED: $branch $local_sha"
  echo "SYNC_STATUS: AWAITING_PULL_REQUEST_AND_CI"
  SYNC_PENDING_PR=1
}
case "$MODE" in
  auto) auto_sync ;;
  pull)
    git -C "$ROOT" diff --quiet && git -C "$ROOT" diff --cached --quiet || \
      die "Tracked local edits exist; refusing pull"
    git -C "$ROOT" fsck --full --no-reflogs >/dev/null
    git -C "$ROOT" pull --ff-only origin main
    pull_training_from_drive
    ;;
  fetch)
    [[ $# -eq 2 ]] || die "Usage: telega_autosync.sh fetch CHANNEL_PATH"
    fetch_channel "$2"
    ;;
  finish-channel)
    auto_sync
    [[ "$SYNC_PENDING_PR" -eq 0 ]] || die "GitHub PR/CI is pending; channel archival deferred"
    archive_active_channel
    ;;
  archive-all) archive_all_phone_data ;;
  status)
    git -C "$ROOT" status --short --branch
    rclone listremotes
    ;;
  *) die "Usage: telega_autosync.sh {auto|pull|fetch CHANNEL_PATH|finish-channel|archive-all|status}" ;;
esac
if [[ "$SYNC_PENDING_PR" -eq 1 ]]; then
  echo "INCOMPLETE: Pull request and CI must pass before main is synchronized"
  exit 0
fi
echo "[$(date -Is)] COMPLETE $MODE"
