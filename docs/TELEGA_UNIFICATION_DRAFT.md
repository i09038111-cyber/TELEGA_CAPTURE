# TELEGA unification map

**Status:** draft for review; not an active collector configuration.

This repository contains the CAPTURE code module of TELEGA. Financial accounting remains in the separate TRACK master journal. Merging the projects does not move financial calculations into this codebase or authorize recalculating closed bets.

## Google Drive layout

The root folder is `TELEGA` (ID `12GiNBn1QL1liSslKhJI-zkxpsjWs8qED`).

| Drive path | Contents | Folder / file ID |
|---|---|---|
| `TELEGA/CONTROL/` | Migration control, shared rules draft, crosswalk and evidence | `1FVC3cxDJPPa5y5lAmGaGPfTTnNyCrkVU` |
| `TELEGA/CAPTURE/TELEGA_CAPTURE/` | Preserved Capture source tree and its historical sibling directories | `1u5HtBq7HAGNQWe4I9kCNzJ_ueYHLp2F6` |
| `TELEGA/CAPTURE/TELEGA_CAPTURE/TELEGA_CAPTURE_GIT/` | Drive mirror of this repository | `1yCeRR_FBtFdqo93nea79laCavm5cUq4e` |
| `TELEGA/CAPTURE/TELEGA_CAPTURE_MTPROTO/` | MTProto archives, capture database, media and training data | `1JlN5GTe6da0MDNPL0azP8qLv4t2gByer` |
| `TELEGA/TRACK/` | Active journal, historical archive and preserved Track tree | `1Me4ie--h_ENX-gMwvH3L1aAjHn7qntzc` |
| `TELEGA/TRANSFER/` | Reserved for reviewed Capture-to-Track handoff packets | `1VPADx6FxrcZ1qrQvQcKpY0xTqGrsSlUw` |

The original Drive folder IDs were moved rather than copied over or deleted. The sync script uses stable folder IDs; do not replace those IDs or run broad `rclone sync`/move commands as part of this migration.

## Module boundary

- **CAPTURE** preserves source messages and revisions, media, OCR evidence, channel parsing profiles and training examples. It does not calculate financial entries or infer an author's stake.
- **TRACK** owns balances, stakes, settlement and the single active financial journal. Closed records stay closed and are not recalculated during migration.
- Handoff keeps Telegram peer ID, post ID, coupon ID, individual legs, exact odds, explicit status and source evidence distinct. Unknown fields remain unknown.

## Channel register reconciliation

The tracked `docs/TELEGA_CHANNEL_REGISTRY_DRAFT.json` is a migration crosswalk only. It is **not** loaded by the collector and does not replace root `channel_rules.json` or the source registry.

The crosswalk uses the latest available registry snapshot (15 Nov, 51 channels), the historical registry snapshot (6 Nov, 53), 58 parser profiles and the 20 Nov saved-source snapshot (13 groups, 367 messages). Profiles are linked only by an exact Telegram peer ID, including an exact numeric ID already present in an alias field. One profile without a verified ID and one hidden source remain unresolved. Names and usernames alone are never used to merge sources.

See [the Drive migration control](https://docs.google.com/document/d/1kmgLFrZe_S5cLUAmTY0c0Tw_jG0fSzHX/edit) and [the shared rules draft](https://docs.google.com/document/d/140xGyTn82El3bTwHSMYGwsJasGWvu1VY/edit). Both remain drafts pending local-path and collector review.

## Termux and preservation checkpoint

The Drive move does not change local Termux paths. The last reported working tree was `main` at `33b2418432805bd86684a311828bb4f44e4a6e13`; preserve all local untracked files, especially `scripts/review_saved_posts_peerid.py`. The collector test suite passed 94 tests, and the MTProto archive returned `verify: ok`. No source files or closed financial records were deleted or recalculated.

## Activation gate

Before activating the shared rules or crosswalk: refresh the Termux status, review exact Git diffs, verify source and training-data hashes, and check collector behavior. Keep the current source registries and project rules available until that review is complete.
