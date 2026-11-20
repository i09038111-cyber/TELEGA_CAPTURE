# TELEGA_CAPTURE channel learning registry

This file is the source-of-truth index for channel-specific parsing behavior and reviewed correction archives. Update it whenever a channel rule or correction archive changes.

Global status rule: retain a status only when it is explicitly visible in the source channel post or its attached media, and keep the source message ID/evidence with it. When an author status is recognized, the final TXT line must contain only the source post link, coefficient, and status; omit event, selection, date, and other details from that settled line. Unmarked picks keep the channel-specific export fields. Never infer, calculate, or externally verify outcomes in TELEGA_CAPTURE; result checking belongs in the separate TELEGA chat.

## Channel rules

| Channel | Required output | Stored behavior |
|---|---|---|
| `@solovyev_project` | Match, selection, odds, user-authorized stake when present, status only when explicit; preserve express parent/legs | Applies training-examples/solovyev_project_2026-11-12.jsonl as exact reviewed records by Telegram post ID, including multiple independent records in one post. Original author status is retained; linked result reports remain evidence and do not populate the bet status. Stake capture is authorized by the user for this channel. Earlier reviewed correction archives remain active. |
| `@rvatbukov` | Match, selection, odds when shown, explicit status | Per-post reviewed corrections are loaded. Stake is not required. Ignore OCR board fragments and possible winnings. |
| `@panageabets` / `@d2anal` | Match, selection, odds, stake | `Nu`/unit amounts convert at 1 unit = 500 RUB; bracketed numbers remain odds. |
| `@cupistrade` | If settled: status and odds; otherwise: match, selection, odds | Keep unsettled picks complete for later calculation. |
| `@infinitybets` | Status and odds | Read status markers and odds from the post/caption; no event fields in this channel's export. |
| `@tt_eliteseries` | If status is visible: status and odds only; otherwise: match, selection and odds | Green `✅` means win; `⛔` means loss. Find the selected light-colored market cell on the dark screenshot and OCR its right-side coefficient; if it is not unique, retain only the ambiguous coefficient for review. |
| `@vseprosportvip` | Match, selection, odds | Export the requested pick fields. |
| `@vplyuse_alexpigarev` | Match, selection, odds | Export `ОДИНАРЫ` and `ЭКСПРЕССЫ` separately; retain each express parent coefficient and its numbered legs. Stake is not required. |
| `@kedikiim` | Match, selection, odds, visible status | Stake and ticket structure are not required. Drop empty OCR legs; never reopen a card marked `correct`. |
| `Goodzon Bet` | Source, odds and visible status. Open picks also include the matchup and selection. | Read the unique filled bookmaker cell or the Pinnacle odds column. Save reports separately and link them only by a confirmed reference or a unique earlier matchup and selection. |
| `⚽️WinStreak | Ставки на футбол` | Match, one free pick, explicit coefficient when present, and result status | Read the single selection line after the matchup; use caption `КФ`, then a unique trailing ticket OCR price; never use settlement return 1.00 as original odds. Map ✅/🔴/🔙 to WIN/LOSS/REFUND. Prefer ticket market when caption wording conflicts; ignore streak counters, promotions, and ticket return 1.00. Reapply 12 reviewed examples with media hashes and OCR evidence by source message ID; keep absent odds empty. Gallery confirmed stake 1000 on posts 14146, 14320, and 14369; apply only to those IDs and ignore promotion date fragments as stake. |
| `@anti_gol` | Settled daily report: date, strategy category, source bet ID, status and odds | Parse numbered report rows; use the inline marker and trailing parenthesized coefficient. Ignore payout/profit amounts and summary aggregates. Do not invent match or selection from the category. |

## Goodzon Bet

- The saved-post rebuild reads images from `media/` next to `saved_posts.json`. It isolates the selected odds cell in landscape and portrait bookmakers' listings and locates the Pinnacle odds column from the card logo. A visually confirmed price takes precedence over a different caption price and the discrepancy is retained in JSONL. A reviewed odds correction takes precedence over OCR.
- `GOODZON_BET_PICKS.txt` contains the source link and odds plus the author's visible status, or the matchup and market selection when there is no visible status. The original caption and OCR remain available in the bet JSONL. Use the original Telegram post ID in `https://t.me/c/3266699676/<id>`.
- `GOODZON_BET_REPORTS.jsonl` preserves reports without bets and their linkage evidence. The rebuild links only an unambiguous same-channel post link or a unique earlier matchup and selection. Unmatched reports and conflicting statuses are surfaced by the review summary.
- Five checked examples with image hashes and observed prices/statuses are in `training-examples/goodzonbet_2026-11-20.jsonl`. They cover the 1.85 image price versus the 1.90 caption in post 33, two Pinnacle cards, a settled single and an unmatched report.

Rebuild the existing export on Termux with no Telegram connection:

```sh
review_dir="$HOME/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/goodzonbet-review"
python scripts/review_saved_posts.py --serve-only --collect-only --source "Goodzon Bet" \
  --output "$review_dir" --parsed "$review_dir/rebuilt_goodzonbet.jsonl"
```

## Reviewed correction archives

These are versioned in `reviewed-corrections/` and loaded automatically by channel source prefix:

- `solovyev_project.jsonl`: 84 reviewed correction records.
- `solovyev_project_audit.jsonl`: 52 audit correction records.
- `rvatbukov.jsonl`: 24 reviewed correction records.
- `vseprosportvip.jsonl`: 1 reviewed correction record.

The Oleg audit archive is included automatically along with the main archive. Correction records are keyed by original Telegram message ID and leg index; they are not discarded when parser rules change.

## Learning from new reviews

- Active profiles in `channel_rules.json` now cover `@solovyev_project`, `@rvatbukov`, `@panageabets`/`@d2anal`, `@cupistrade`, `@infinitybets`, `@tt_eliteseries`, `@vseprosportvip`, `@vplyuse_alexpigarev`, `@kedikiim`, Goodzon Bet, `@anti_gol`, and WinStreak. Both collection review and rebuild load these profiles on each run.
- A confirmed gallery correction is appended to the channel's local `learned-corrections/<source>.jsonl` memory. Each example records the source post and leg, corrected fields, image SHA-256, OCR text/alternates, and any detected highlighted odds; exact corrections are reapplied on later rebuilds.
- Solovyev’s 2026-11-12 verified archive contains 233 exact records from 215 Telegram posts (294 legs). The rebuild replaces OCR output by source post ID with the reviewed record set, preserving multiple 