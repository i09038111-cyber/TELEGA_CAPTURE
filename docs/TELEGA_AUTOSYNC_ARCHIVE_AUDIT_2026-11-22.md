# Autosync archive safety audit — 22.11.2026

This is an operational audit note. It does not change collector code or activate the unified registry.

## Verified migration checkpoint

Termux `main` and `origin/main` are synchronized at `4d426a897c8532440d58e5e628d422b5ed7155b4`. The user confirmed a read-only rclone check against the canonical Drive repository folder for `channel_rules.json`, `docs/TELEGA_CHANNEL_REGISTRY_DRAFT.json`, and `docs/TELEGA_UNIFICATION_DRAFT.md`: **0 differences, 3 matching files**.

## Archive modes reviewed and made non-destructive in this PR

Read-only review of `scripts/telega_autosync.sh` found that:

- On the audited main, `finish-channel` removed the selected local folder with `rm -rf` after copy/check, including config, Telegram session, and SQLite files excluded from the transfer.
- On the audited main, `archive-all` used `rclone move` and removed eligible phone-side files after its check.
- This PR changes both paths to `rclone copy`, verifies the Drive copy, and retains local source files. The excluded config, sessions, and SQLite files remain local and are not transferred.

Until this PR is merged and Termux is updated, do not run `finish-channel` or `archive-all`. The regular collector workflow and read-only checks remain available.

## Data and registry status

No files were deleted or moved during this audit. The PR changes only archive behavior in `scripts/telega_autosync.sh` plus this note; it does not alter capture parsing or collection. Financial history, closed bets, capture database, and training data were not changed. The channel registry and unified rules remain drafts; hidden peer ID `-1003941820335` remains unresolved.
