# TELEGA_CAPTURE channel learning registry

This file is the source-of-truth index for channel-specific parsing behavior and reviewed correction archives. Update it whenever a channel rule or correction archive changes.

Global status rule: retain a status only when it is explicitly visible in the source channel post or its attached media, and keep the source message ID/evidence with it. If no clear status is shown, leave it empty. Never infer, calculate, or externally verify outcomes in TELEGA_CAPTURE; result checking belongs in the separate TELEGA chat.

## Channel rules

| Channel | Required output | Stored behavior |
|---|---|---|
| `@solovyev_project` | Match, selection, odds, stake when present, status when explicit; preserve express parent/legs | Reviewed correction archives are loaded by source prefix, including the audit archive. Outcomes are linked to original bets instead of exported as new bets. |
| `@rvatbukov` | Match, selection, odds when shown, explicit status | Per-post reviewed corrections are loaded. Stake is not required. Ignore OCR board fragments and possible winnings. |
| `@panageabets` / `@d2anal` | Match, selection, odds, stake | `Nu`/unit amounts convert at 1 unit = 500 RUB; bracketed numbers remain odds. |
| `@cupistrade` | If settled: status and odds; otherwise: match, selection, odds | Keep unsettled picks complete for later calculation. |
| `@infinitybets` | Status and odds | Read status markers and odds from the post/caption; no event fields in this channel's export. |
| `@tt_eliteseries` | If status is visible: status and odds only; otherwise: match, selection and odds | Green `✅` means win; `⛔` means loss. Find the selected light-colored market cell on the dark screenshot and OCR its right-side coefficient; if it is not unique, retain only the ambiguous coefficient for review. |
| `@vseprosportvip` | Match, selection, odds | Export the requested pick fields. |
| `@vplyuse_alexpigarev` | Match, selection, odds | Export `ОДИНАРЫ` and `ЭКСПРЕССЫ` separately; retain each express parent coefficient and its numbered legs. Stake is not required. |
| `@kedikiim` | Match, selection, odds, visible status | Stake and ticket structure are not required. Drop empty OCR legs; never reopen a card marked `correct`. |
| `Goodzon Bet` | Visible status and odds only | Read result markers from the channel profile; take odds from the uniquely selected bookmaker price cell, then explicit caption OCR; ignore event and market fragments. |
| `⚽️WinStreak | Ставки на футбол` | Match, one free pick, explicit coefficient when present, and result status | Read the single selection line after the matchup; use caption `КФ`, then a unique trailing ticket OCR price; never use settlement return 1.00 as original odds. Map ✅/🔴/🔙 to WIN/LOSS/REFUND. Prefer ticket market when caption wording conflicts; ignore streak counters, promotions, and ticket return 1.00. Reapply 12 reviewed examples with media hashes and OCR evidence by source message ID; keep absent odds empty. Gallery confirmed stake 1000 on posts 14146, 14320, and 14369; apply only to those IDs and ignore promotion date fragments as stake. |
| `@anti_gol` | Settled daily report: date, strategy category, source bet ID, status and odds | Parse numbered report rows; use the inline marker and trailing parenthesized coefficient. Ignore payout/profit amounts and summary aggregates. Do not invent match or selection from the category. |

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
- Accumulated image/OCR examples are retained for refining recurring recognition rules. One-off corrections remain exact examples and are not generalized to unrelated posts.
- TT Elite's 2026-11-02 verified export is archived at `training-examples/tt_eliteseries_2026-11-02.jsonl`: 26 status/odds examples (15 wins, 11 losses). It is an output-format reference only; it has no source message IDs or image hashes and is not used to assign odds to posts.

- WinStreak's 2026-11-03 examples are archived at `training-examples/winstreak_2026-11-03.jsonl`: 12 single-pick result posts. The rebuild applies the reviewed event, selection, coefficient, and status by source message ID; absent coefficients remain unresolved.
- AntiGol's 2026-11-03 report examples are archived at `training-examples/antigol_2026-11-03.jsonl`: 199 settled rows from 35 text posts (94 wins, 105 losses). The rebuild reapplies exact examples for matching source message IDs; new reports use the numbered-row pattern and check the header summary against the inline results.

- The review command backfills verified reviews from sibling channel folders that contain `saved_posts.json`, `review_state.json`, and `rebuilt.jsonl`.
- The rebuild derives an automatic field alias only when the same exact event/selection correction is confirmed on at least two distinct source posts and points to one target. Conflicting or one-off corrections are not generalized.
- Explicit reviewed corrections always take precedence over learned aliases.
- This is auditable rule-based learning, not model fine-tuning. Keep uncertain cases in the review gallery.

## Capture/export conventions

- Read saved posts from Telegram “Избранное” through MTProto.
- Keep channel datasets separate.
- Text exports use a blank line between records.
- Do not export potential winnings.
- Show the user only unresolved ambiguities.

| ⚽️ На шаг впереди 🏒 | Preserve posted singles, each express leg as its own single record, and each express parent separately; keep author status, verified outcome, market period, exact odds and bonus evidence. Ignore stakes and payouts. | Link #12744 → #12743 and #12752 → #12748 as settlement updates, excluded from new-bet counts. Both parent coupons WIN. Final screenshots confirm x1.03; #12748 initially showed x1.04, then x1.03 after the Rubin IT1 leg was refunded. Refund belongs only to that leg. Ticket odds: #12743 3.52/3.65/2.85; #12748 3.35/3.58/1.57/3.33. «Инд. тотал 1-го» is team 1 total, not first half; period is unspecified if no period appears on the ticket. Preserve market period/source, and distinguish author total, base product, and bonus-adjusted settlement coefficient. |
| `МАКСОН ПЛЮСУЕТ` | Match, exact coupon selection/odds, explicit source status when shown, source post ID, ticket ID, stake when visible, and ticket structure. | Keep each `Одинар` coupon separate, even when one post has several; only `Экспресс xN` is an express. For #11718 preserve both ordered legs and export each as a single as well. Ignore possible payout; never transfer express stake to its leg singles. Capture status only when clearly visible in the source post; if absent, leave it empty. Never calculate or externally verify a result here; external result checking stays in the separate TELEGA chat. |

- На шаг впереди training examples cover the full recollection. Express (N) tickets retain all N ordered legs and emit each as a separate single record while keeping the parent express. #12744 and #12752 are linked settlement updates, not new bets. #12743/#12748 are WIN; #12748 leg 3 alone is REFUND. Final bonus is x1.03; the original #12748 ticket's x1.04 remains recorded as initial-state evidence. Market periods and exact coefficients are taken from the ticket screenshots.

- МАКСОН ПЛЮСУЕТ examples cover all 16 saved posts. The two multi-coupon posts (#11715 and #11742) each contain two separate singles; #11718 is the only express. Store coupon IDs and exact accepted odds, plus an explicitly visible channel status and its source post ID. Leave absent statuses empty; never calculate results.
