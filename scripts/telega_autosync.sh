#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$HOME/TELEGA_CAPTURE/TELEGA_CAPTURE_GIT"
PHONE="$HOME/storage/shared/Download/TELEGA_CAPTURE_MTPROTO"
REPO_ID="1yCeRR_FBtFdqo93nea79laCavm5cUq4e"
REPO_SLUG="i09038111-cyber/TELEGA_CAPTURE"
TRAINING_ID="1H_kujUq-0UsPP6egzwgmLZgjlv4o4oY-"
MTPROTO_ID="1JlN5GTe6da0MDNPL0azP8qLv4t2gByer"
CACHE="$HOME/.cache/telega-capture"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
LOG="$CACHE/autosync.log"
LOCK="$CACHE/autosync.lock"
PENDING_SYNC="$CACHE/pending-sync"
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

source "$SCRIPT_DIR/telega_sync_security.sh"
RCLONE_FILTER_ARGS=()
while IFS= read -r -d '' arg; do RCLONE_FILTER_ARGS+=("$arg"); done < <(rclone_filter_args)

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
  umask 077
  printf '%s\n' "$rel" >"$CACHE/active-channel.tmp"
  mv -f -- "$CACHE/active-channel.tmp" "$CACHE/active-channel"
  chmod 600 "$CACHE/active-channel"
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
}
archive_all_phone_data() {
  [[ -d "$PHONE" ]] || die "PHONE_SOURCE_MISSING: $PHONE"
  rclone_copy "$MTPROTO_ID" --ignore-existing --checksum --stats 1s --stats-one-line \
    "$PHONE" gdrive:
  check_copy_integrity "$MTPROTO_ID" "$PHONE" gdrive:
  echo "PHONE_PROJECT_FILES_ARCHIVED_LOCAL_RETAINED"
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
write_changed_paths() {
  local base="$1" main="$2" output="$3" path
  : >"$output"
  while IFS= read -r path; do
    [[ -n "$path" ]] || continue
    [[ "$path" != *$'\n'* ]] || die "Newline in changed path; refusing Drive sync"
    is_secret_path "$path" && continue
    case "$path" in data/*) continue ;; esac
    # Keep Drive originals when a merged PR deletes a tracked file.
    git -C "$ROOT" cat-file -e "$main:$path" 2>/dev/null || continue
    printf '%s\n' "$path" >>"$output"
  done < <(git -C "$ROOT" diff --name-only --no-renames "$base" "$main")
}
extract_paths() {
  local ref="$1" list="$2" destination="$3"
  local -a paths=()
  mkdir -p "$destination"
  mapfile -t paths <"$list"
  ((${#paths[@]} == 0)) && return 0
  git -C "$ROOT" archive "$ref" -- "${paths[@]}" | tar -xf - -C "$destination"
}
mirror_merged_changes_to_drive() {
  local base="$1" main="$2" work base_all main_all changed
  local old_list="$CACHE/drive-old-files.txt"
  local old_one="$CACHE/drive-old-one.txt" new_one="$CACHE/drive-new-one.txt"
  local path
  work="$(mktemp -d "$CACHE/verified-main.XXXXXX")"
  base_all="$work/base"
  main_all="$work/main"
  changed="$work/changed.txt"
  write_changed_paths "$base" "$main" "$changed"
  : >"$old_list"
  while IFS= read -r path; do
    [[ -n "$path" ]] || continue
    if git -C "$ROOT" cat-file -e "$base:$path" 2>/dev/null; then
      printf '%s\n' "$path" >>"$old_list"
    else
      :
    fi
  done <"$changed"
  extract_paths "$base" "$old_list" "$base_all"
  extract_paths "$main" "$changed" "$main_all"

  # A remote file must still contain either the approved base version or the
  # already-applied main version. Anything else is a manual conflict.
  : >"$CACHE/drive-already-current.txt"
  : >"$CACHE/drive-safe-update.txt"
  : >"$CACHE/drive-safe-add.txt"
  while IFS= read -r path; do
    [[ -n "$path" ]] || continue
    : >"$old_one"; printf '%s\n' "$path" >"$new_one"
    remote="gdrive:$path"
    if git -C "$ROOT" cat-file -e "$base:$path" 2>/dev/null; then
      if rclone_check "$REPO_ID" --files-from "$old_one" --one-way --checksum "$base_all" gdrive: >/dev/null 2>&1; then
        printf '%s\n' "$path" >>"$CACHE/drive-safe-update.txt"
      elif rclone_check "$REPO_ID" --files-from "$new_one" --one-way --checksum "$main_all" gdrive: >/dev/null 2>&1; then
        printf '%s\n' "$path" >>"$CACHE/drive-already-current.txt"
      else
        die "Drive conflict at $path; both versions preserved, manual review required"
      fi
    else
      # For a new file, copy without overwrite then verify. A pre-existing
      # different remote file makes the check fail and is left untouched.
      printf '%s\n' "$path" >>"$CACHE/drive-safe-add.txt"
    fi
  done <"$changed"

  if [[ -s "$CACHE/drive-safe-update.txt" ]]; then
    rclone_copy "$REPO_ID" --files-from "$CACHE/drive-safe-update.txt" \
      --ignore-existing --checksum --stats 1s --stats-one-line \
      "$base_all" "gdrive:SYNC_BACKUPS/$STAMP"
    rclone_check "$REPO_ID" --files-from "$CACHE/drive-safe-update.txt" \
      --one-way --checksum "$base_all" "gdrive:SYNC_BACKUPS/$STAMP"
    rclone_copy "$REPO_ID" --files-from "$CACHE/drive-safe-update.txt" \
      --checksum --stats 1s --stats-one-line "$main_all" gdrive:
    rclone_check "$REPO_ID" --files-from "$CACHE/drive-safe-update.txt" \
      --one-way --checksum "$main_all" gdrive:
  fi
  if [[ -s "$CACHE/drive-safe-add.txt" ]]; then
    rclone_copy "$REPO_ID" --files-from "$CACHE/drive-safe-add.txt" \
      --ignore-existing --checksum --stats 1s --stats-one-line "$main_all" gdrive:
    rclone_check "$REPO_ID" --files-from "$CACHE/drive-safe-add.txt" \
      --one-way --checksum "$main_all" gdrive:
  fi
  rm -rf -- "$work"
  echo "VERIFIED_MAIN_CHANGES_MIRRORED: $main"
}
write_pending_sync() {
  local branch="$1" head_sha="$2" base_sha="$3" tmp
  umask 077
  tmp="$(mktemp "$CACHE/pending-sync.XXXXXX")"
  printf '%s\n%s\n%s\n' "$branch" "$head_sha" "$base_sha" >"$tmp"
  mv -f -- "$tmp" "$PENDING_SYNC"
  chmod 600 "$PENDING_SYNC"
}
finish_pending_sync() {
  local branch head_sha base_sha merge_sha main_sha current_branch
  [[ -f "$PENDING_SYNC" ]] || die "No pending PR state; use auto to create a topic branch"
  [[ -f "$CACHE/active-channel" ]] || die "No active-channel marker; channel archival deferred"
  {
    IFS= read -r branch
    IFS= read -r head_sha
    IFS= read -r base_sha
  } <"$PENDING_SYNC"
  git -C "$ROOT" check-ref-format --branch "$branch" >/dev/null || die "Invalid pending topic branch"
  [[ "$branch" != main && "$head_sha" =~ ^[0-9a-f]{40}$ && "$base_sha" =~ ^[0-9a-f]{40}$ ]] || die "Invalid pending sync state"
  current_branch="$(git -C "$ROOT" branch --show-current)"
  [[ "$current_branch" == "$branch" || "$current_branch" == main ]] || die "Checkout changed while PR was pending"
  git -C "$ROOT" diff --quiet && git -C "$ROOT" diff --cached --quiet || die "Tracked edits exist; refusing finish-channel"

  need python3
  need tar
  git -C "$ROOT" fetch --progress origin main
  main_sha="$(git -C "$ROOT" rev-parse FETCH_HEAD)"
  merge_sha="$(python3 "$SCRIPT_DIR/telega_autosync_github.py" "$REPO_SLUG" "$branch" "$head_sha")" || \
    die "PR is not merged with all required CI checks successful; pending state retained"
  [[ "$merge_sha" =~ ^[0-9a-f]{40}$ ]] || die "GitHub returned an invalid merge commit"
  git -C "$ROOT" merge-base --is-ancestor "$merge_sha" "$main_sha" || \
    die "Verified PR merge is not present on origin/main; pending state retained"

  if [[ "$current_branch" == "$branch" ]]; then
    git -C "$ROOT" switch main
  fi
  git -C "$ROOT" merge --ff-only "$main_sha"
  mirror_merged_changes_to_drive "$base_sha" "$main_sha"
  archive_active_channel
  rm -f -- "$CACHE/active-channel" "$PENDING_SYNC"
  echo "PR_CI_VERIFIED: $branch $head_sha $merge_sha"
}
auto_sync() {
  local branch path rel base_sha local_sha remote_sha
  [[ ! -e "$PENDING_SYNC" ]] || die "A PR is already pending; use finish-channel after PR and CI"
  branch="$(git -C "$ROOT" branch --show-current)"
  [[ -n "$branch" ]] || die "Detached HEAD; autosync paused"
  if [[ "$branch" == main ]]; then
    git -C "$ROOT" diff --cached --quiet || die "Staged edits exist; refusing to create topic branch"
    git -C "$ROOT" switch -c "autosync/$STAMP"
    branch="autosync/$STAMP"
  fi
  git -C "$ROOT" check-ref-format --branch "$branch" >/dev/null
  [[ ! -e "$ROOT/.git/rebase-merge" && ! -e "$ROOT/.git/rebase-apply" ]] || die "Git rebase is in progress"
  git -C "$ROOT" diff --cached --quiet || die "Staged changes exist; autosync paused"

  pull_training_from_drive
  copy_phone_to_drive

  git -C "$ROOT" add -u -- channel_rules.json PARSER_SPEC.md source_categories.json scripts src/telega_capture
  if [[ -d "$ROOT/training-examples" ]]; then
    while IFS= read -r -d '' path; do
      rel="${path#"$ROOT/"}"
      is_secret_path "$rel" || git -C "$ROOT" add -- "$path"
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
  base_sha="$(git -C "$ROOT" rev-parse origin/main)"
  write_pending_sync "$branch" "$local_sha" "$base_sha"
  echo "GITHUB_TOPIC_BRANCH_VERIFIED: $branch $local_sha"
  echo "SYNC_STATUS: AWAITING_PULL_REQUEST_AND_CI; canonical Drive unchanged"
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
    if [[ -f "$PENDING_SYNC" ]]; then
      finish_pending_sync
    else
      auto_sync
    fi
    ;;
  archive-all) archive_all_phone_data ;;
  status)
    git -C "$ROOT" status --short --branch
    rclone listremotes
    ;;
  *) die "Usage: telega_autosync.sh {auto|pull|fetch CHANNEL_PATH|finish-channel|archive-all|status}" ;;
esac
if [[ "$SYNC_PENDING_PR" -eq 1 ]]; then
  echo "INCOMPLETE: Pull request and CI must pass before Drive mirroring and channel archival"
  exit 3
fi
echo "[$(date -Is)] COMPLETE $MODE"
