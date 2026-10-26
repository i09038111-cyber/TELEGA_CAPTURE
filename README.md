# TELEGA CAPTURE

A standalone, read-only Telegram bet capture project for Android Termux (Python + MTProto).

## Scope
- Collect messages and media from Telegram chats that the authenticated account may access, starting 2026-10-19.
- Store immutable raw captures and export recoverable archives.
- Check for duplicates and missing message ranges; generate auditable reports.
- Prepare screenshots for optional external interpretation without uploading them automatically.

## Safety boundaries
- Do not modify TELEGA_GUARD, TELEGA_TRACK, WEB v0.66, or the OCR v0.8 fallback.
- Do not write to production journals, place bets, or send Telegram messages.
- Never commit Telegram API secrets, login codes, or session files.
- All Telegram collection/export actions run locally in Termux under user authorization.

## Status
Repository initialized. Implementation and tests to be added via Codex.
