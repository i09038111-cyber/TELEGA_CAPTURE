#!/usr/bin/env bash

# Basename patterns shared by Git staging and every rclone operation.
SECRET_EXCLUDES=(
  "config.json"
  "config_*.json"
  "*.session*"
  "telega_favorites_login_tmp.py"
  "*.sqlite3"
  "capture.lock"
  ".env*"
  "*.key"
  "*.pem"
  "*.token"
  # This reviewed SV bet batch is private Drive-only training data.
  "sv_bet_esports_2026-12-02.jsonl"
  "rclone.conf"
  "*secret*"
  ".git"
  ".trashed-*"
)

is_secret_path() {
  local rel="${1#./}" component pattern
  local -a components=()
  [[ -n "$rel" && "$rel" != /* ]] || return 0
  IFS=/ read -r -a components <<< "$rel"
  for component in "${components[@]}"; do
    [[ -n "$component" && "$component" != . && "$component" != .. ]] || continue
    for pattern in "${SECRET_EXCLUDES[@]}"; do
      if [[ "$component" == $pattern ]]; then
        return 0
      fi
    done
  done
  return 1
}

rclone_filter_args() {
  local pattern
  for pattern in "${SECRET_EXCLUDES[@]}"; do
    # Match files plus directory names and all descendants at any depth.
    printf '%s\0' --exclude "$pattern" --exclude "**/$pattern" \
      --exclude "$pattern/**" --exclude "**/$pattern/**"
  done
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  if [[ "${1:-}" == "match" && $# -eq 2 ]]; then
    if is_secret_path "$2"; then exit 0; else exit 1; fi
  fi
  if [[ "${1:-}" == "filters" && $# -eq 1 ]]; then
    rclone_filter_args
    exit 0
  fi
  echo "Usage: telega_sync_security.sh {match PATH|filters}" >&2
  exit 2
fi
