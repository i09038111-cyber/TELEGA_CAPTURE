# Autosync archive safety audit — 22.11.2026

This is an operational audit note. It does not change collector code or activate the unified registry.

## Verified migration checkpoint

Termux `main` and `origin/main` are synchronized at `4d426a897c8532440d58e5e628d422b5ed7155b4`. The user confirmed a read-only rclone check against the canonical Drive repository folder for `channel_rules.json`, `docs/TELEGA_CHANNEL_REGISTRY_DRAFT.json`, and `docs/TELEGA_UNIFICATION_DRAFT.md`: **0 differences, 3 matching files**.

## Archive modes to avoid until migration sign-off

Read-only review of `scripts/telega_autosync.sh` found that:

- `finish-channel` runs autosync and then `archive_active_channel`; `archive_channel` copies and checks the selected local folder, then runs `rm -rf` on that local folder.
- `archive-all` checks eligible files and then runs `rclone move`, which removes eligible source files from the phone.
- Both archive paths exclude configuration files, Telegram sessions, and SQLite databases from the copy/check. In `finish-channel`, the later recursive local removal can therefore also remove excluded local files.

Until migration and storage verification are signed off, do not run `finish-channel` or `archive-all`. The regular collector workflow and read-only checks remain available. This note records the finding; it does not modify runtime behavior.

## Data and registry status

No files were deleted or moved by this audit. Financial history, closed bets, capture database, and training data were not changed. The channel registry and unified rules remain drafts; hidden peer ID `-1003941820335` remains unresolved.
