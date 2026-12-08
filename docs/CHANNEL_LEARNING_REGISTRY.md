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
| `⚽️WinStreak | Ставки на футбол` | Match, one free pick, explicit coefficient when present, and result status | Read the single selection line after the matchup; use caption `КФ`, then a unique trailing ticket OCR price; never use settlement return 1.00 as original odds. Map ✅/🔴/🔙 to WIN/LOSS/REFUND. Prefer ticket market when caption wording conflicts; ignore streak counters, promotions, and ticket return 1.00. Reapply 20 reviewed examples in two batches by source message ID. In the result header, 🔙 and «ВОЗВРАТ БЕСПЛАТКИ» indicate REFUND. Keep confirmed absent odds empty and export the full pick context. Gallery confirmed stake 1000 on posts 14146, 14320, and 14369; apply only to those IDs and ignore promotion date fragments as stake. |
| `@anti_gol` | Settled daily report: date, strategy category, source bet ID, status and odds | Parse numbered report rows; use the inline marker and trailing parenthesized coefficient. Ignore payout/profit amounts and summary aggregates. Do not invent match or selection from the category. |
| `SV bet` | Source post, event, market/period, selection, exact odds, explicit status; preserve one express parent and ordered legs | Parse each coefficient-backed caption pick separately. Multiple picks are independent singles unless the caption explicitly labels an express. `✅` = WIN, `❌` = LOSS, `🔄` = REFUND. An unmarked pick keeps its event, market, period, selection and odds with no inferred status. |

## Хоккейный Бомонд

- Один пост с купоном BETBOOM — одна одиночная ставка; не создавай экспрессы и не объединяй разные публикации.
- Сопоставляй матч и порядок команд по тексту и карточке. Из карточки сохраняй рынок, выбранную сторону и коэффициент. «Итоговая победа: Ком.1/Ком.2» относится к матчу; «Исход: П1/П2» и «Двойной шанс: X2» сохраняют выбранный рынок и период.
- WIN или LOSS ставь только по явной отметке «Выигрыш»/✅/❌ в карточке или подписи текущего поста. Сумма вида «10 000 → 16 500» — возможная выплата и сама по себе не подтверждает исход. Внешний расчёт не подставлять в авторский статус.
- В посте №3261 учитывай только текущую карточку Миннесота — Сан-Хосе; накопительный список коэффициентов в подписи не считать отдельными ставками. В посте №3263 три ❌ в подписи подтверждают LOSS. В посте №3286 сохраняй одинар Эдмонтон — Филадельфия @1.80 без статуса и игнорируй OCR-фрагменты как дополнительные плечи.
- Проверенные примеры: `training-examples/hockey_bomond_2026-11-05.jsonl` и `training-examples/hockey_bomond_2026-11-21.jsonl`, посты №3222, №3232, №3246, №3261, №3263, №3275, №3285 и №3286. Контроль среза: 8 одинаров — 6 WIN, 1 LOSS, 1 без статуса, 0 неоднозначных.
- TXT: `HOCKEY_BOMOND_STATUS_ODDS.txt`. Для рассчитанной ставки строка содержит ссылку на пост, коэффициент и статус; для ставки без статуса сохраняются матч, рынок, период, дата матча и коэффициент.

Пересобрать сохранённый набор на Termux без подключения к Telegram и скачивания изображений:

```sh
cd ~/TELEGA_CAPTURE/TELEGA_CAPTURE_GIT &&
. .venv/bin/activate &&
hockey_dir="$HOME/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/hockey-bomond-review" &&
python scripts/rebuild_saved_posts.py --source "Хоккейный Бомонд" \
  --input "$hockey_dir/saved_posts.json" \
  --previous "$hockey_dir/rebuilt.jsonl" \
  --review-state "$hockey_dir/review_state.json" \
  --output "$hockey_dir/recheck/rebuilt_hockey_bomond.jsonl"
```

Результирующий TXT: `$hockey_dir/recheck/HOCKEY_BOMOND_STATUS_ODDS.txt`.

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
- Solovyev’s 2026-11-12 verified archive contains 233 exact records from 215 Telegram posts (294 legs). The rebuild replaces OCR output by source post ID with the reviewed record set, preserving multiple bets in one post and avoiding settlement status transfer. Only missing total odds in posts 115958 and 116191 remain flagged.
- Accumulated image/OCR examples are retained for refining recurring recognition rules. One-off corrections remain exact examples and are not generalized to unrelated posts.
- TT Elite's 2026-11-02 verified export is archived at `training-examples/tt_eliteseries_2026-11-02.jsonl`: 26 status/odds examples (15 wins, 11 losses). It is an output-format reference only; it has no source message IDs or image hashes and is not used to assign odds to posts.

- WinStreak has [12 historical examples](../training-examples/winstreak_2026-11-03.jsonl) and [8 reviewed examples from 21.11.2026](../training-examples/winstreak_2026-11-21.jsonl). The second batch has four WIN, three LOSS and one REFUND. Original odds are absent in posts 14465, 14573, 14615 and 14626. JSONL stores `odds: null` and `odds_absence_confirmed: true` for these legs. The rebuild writes `WINSTREAK_STATUS_ODDS.txt` beside the JSONL, with full pick details where odds or status are missing. The TXT is also included in the review ZIP.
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

| ⚽️ На шаг впереди 🏒 | Preserve 47 singles including express legs, plus 10 express parents; keep author status, verified outcome, match date, exact odds, and separate bonus evidence. Ignore stakes and payouts. | Link #12744 → #12743 and #12752 → #12748 as settlement updates, excluded from new-bet counts. #12743 matches are dated 30.10; Brisbane–Auckland ended 1:1. Final coefficients: #12743 37.715304 with separate x1.03 bonus; #12748 41.1347907 with initial x1.04 and settlement x1.03. Rubin «Инд. тотал 1-го» means team-1 total, not first half; period unspecified. |
| `МАКСОН ПЛЮСУЕТ` | Match, exact coupon selection/odds, explicit source status when shown, source post ID, ticket ID, and ticket structure. | Ignore stake and payout values entirely. Keep each `Одинар` coupon separate, even when one post has several. Preserve an explicit `Экспресс xN` as one bet with ordered legs inside it; do not emit legs as separate singles. Capture status only when clearly visible in the source post; if absent, leave it empty. Never calculate or externally verify a result here; external result checking stays in the separate TELEGA chat. |

- На шаг впереди training examples cover the full recollection: 47 singles (including express legs), 10 express parents, and two linked updates that are not new bets. #12743: match date 30.10, Brisbane–Auckland 1:1, final coefficient 37.715304, bonus x1.03 stored separately. #12748: Rubin IT1 is first-team total, period unspecified; only that leg is refunded. Initial bonus x1.04, final x1.03, final coefficient 41.1347907.

- МАКСОН ПЛЮСУЕТ examples cover all 16 saved posts. The two multi-coupon posts (#11715 and #11742) each contain two separate singles; #11718 is one express with both ordered legs inside the parent record. Ignore stake/payout values. Store coupon IDs, exact accepted odds, and any explicitly visible status with its source post ID; leave absent statuses empty.

## LUCKY BETS - Паровозики

Export each coupon as one express record with its ordered legs nested inside it. Do not export the legs as separate single records. Compare a visible `Экспресс (N)`/`Экспресс xN` label with the extracted leg count and flag mismatches for review. Ignore stake and possible winnings. Capture explicit author status markers only; leave missing statuses null and do not infer or externally verify results. The 2026-11-04 review contains 18 coupons and 126 ordered legs; OCR omitted or misaligned legs in posts #507, #520, #521 and #522. #514's total coefficient is calculated from the legs and marked calculated.

Training data: `training-examples/lucky_bets_parovoziki_2026-11-04.jsonl`. Export: `exports/LUCKY_BETS_PAROVOZIKI_2026-11-04.txt`.

## Мастерская Ничьих (@masterdraw)

- Один пост с купоном содержит один экспресс. Каждая строка «Ничья (осн. время)» задаёт одно плечо. Одни и те же плечи выгружаются внутри экспресса и как отдельные одиночные представления.
- Матчи читаются по строкам рынка. Tesseract читает коэффициенты плеч сверху вниз из правой колонки, а общий коэффициент отдельно из синей строки под купоном. Сверка произведения с показанным итогом с точностью до сотых служит проверкой OCR. При расхождении сохраняется прочитанный итог, а коэффициенты плеч отправляются на проверку. Если медиа или раскладка недоступны, JSONL и TXT сохраняют контекст для ручной сверки.
- Номер купона читается из отдельной строки подписи с эмодзи-цифрами, включая 🅾️ как ноль, или из строки «Купон №…». ID Telegram берётся из метаданных пересылки, а внутренний идентификатор записи имеет формат `masterdraw-<ID поста>`.
- Строка эмодзи задаёт результаты плеч по порядку только при однозначной раскладке и совпадении количества. Статус экспресса берётся из отдельной строки «Экспресс» с явным маркером, если такая строка есть.
- Обучающие примеры `training-examples/masterdraw_2026-11-04.jsonl` и `training-examples/masterdraw_2026-11-20.jsonl` привязаны к ID поста и SHA-256 вложения. Во втором срезе проверены посты №139–143, купоны №98–102, 15 плеч и общие коэффициенты 39.20, 39.08, 40.85, 42.60 и 35.36. Пост №142 содержит выигрыш второго плеча, остальные 14 плеч проиграны. Статусы всех пяти экспрессов пустые.
- Штатная пересборка `scripts/rebuild_saved_posts.py --source @masterdraw` читает `saved_posts.json` и соседний каталог `media/`. Ей нужны Pillow и Tesseract с языком `eng` для коэффициентов, а при первичном сборе постов полное OCR использует `rus+eng`. Выходы пересборки — JSONL и `MASTERDRAW_PICKS.txt`. При проверке сборки проверьте `records_needing_review`, `missing_or_ambiguous_fields` и `coefficient_discrepancies`.

## Ameneli Bets

- Treat each listed pick as an independent single; do not combine picks into expresses. Keep market/selection, event, main coefficient, explicit author status, source post ID and pick order.
- Use the first coefficient after «за» as the main odds. A second value after 👩‍✈ is an alternate bookmaker quote and must not replace it. Never capture or export stake, Max bet, payout, or any other monetary amount.
- Map ✅ / 🐵✅ to WIN and ❌ / 🐵❌ to LOSS when attached to a coefficient-backed pick or when a detached marker sequence has the same count as the picks. A single pick may have repeated identical WIN or LOSS markers; count it once. Ignore incidental prose such as “за 2026” when counting pick lines. Unmarked picks stay blank. Do not externally verify results.
- Ignore attached league tables and schedules as bet evidence when picks are in the message text. When the caption has no pick lines, parse X-closed bookmaker coupon cards as separate singles. Never use Max bet, Payout, or a displayed payout of 0 as a status. OCR prices remain provisional until checked against the image.
- Preserve both training batches: `training-examples/ameneli_bets_2026-11-04.jsonl` and `training-examples/ameneli_bets_2026-12-02.jsonl`. The earlier 12-post/89-pick batch remains active. The 2026-12-02 correction file has 38 reviewed picks across posts #4357–#4359, #4360, #4367–#4369 and #4377, tied to the original media SHA-256 values. Full package result: 63 independent singles, 9 WIN, 53 LOSS, 1 explicitly unmarked; no unresolved fields.
- The 2026-12-02 archive also verifies album #4362 as one source post represented by four saved-message entries; do not emit its league-table images as bets. In #4367 position 5, preserve Liquid–BC.Game (GOSH), total 21.5 map 1 @1.91 as one combined-market single. In #4377, retain exactly 18 coefficient-backed rows; exclude the Krylya Sovetov–Dynamo Moscow line because the author says the line is not available.
- In the earlier batch, #4344's five ❌ markers mean one LOSS for Nemiga–FURIA, FURIA -1.5 @1.85. Post #4339 has two attached coupons and two ordered markers ✅❌.
- Independent review correction for #4369: the reviewed batch must preserve the screenshot headers and periods exactly. The six markets are FaZe–GOSH (special, Map 1), Liquid–Wildcard (special, Map 1), Eternal Fire–DENDELE (money line, Match), PVISION–FlyQuest (handicap, Map 1), 9z–M80 (total, Map 1), and 100 Thieves–Imperial (special, Map 1). The earlier annotations incorrectly named Wildcard as FaZe's opponent and Map 2 for Liquid; this came from manual transcription errors that lacked per-field image assertions. The corrected examples are bound to media SHA-256 `faeaefa2d7a36c115cd330f5ad996fb6b4e2b8b2a3ea1be55b04144d358a9f99` and the regression asserts event, market, period, selection, and odds for all six legs.
- Export: `exports/AMENELI_BETS_2026-11-04.txt`.


## Пан или Попан | Футбольные ничьи

- One source post is one express of three draw picks. Keep all three picks inside the express and do not emit them as standalone bets; the author states that singles are excluded from the channel statistics.
- Use the author’s 📀 total coefficient from БК Олимп as primary and 🐵 Pinnacle coefficient as alternate. Do not recompute the express coefficient from the legs.
- Read the overall ✅/❌ marker as the explicit express status. Keep «n из 3» as status detail. Map visible per-leg ➕ to WIN and ➖ to LOSS only inside the express; do not derive outcomes or check match results.
- Ignore stake fields, bookmaker Max bet limits, payout values, and OCR duplicates from bookmaker coupons.
- Reviewed 10 posts (#13–#22; source IDs 3653, 3660, 3662, 3664, 3668, 3678, 3683, 3685, 3687, 3689): 10 express records, all LOSS, with 30 constituent legs. Training: `training-examples/panpopan_2026-11-04.jsonl`.
- Export: `exports/PANPOPAN_PICKS_2026-11-04.txt`.


## TOKAREV (@bettingbmb)

- Read screenshots as bookmaker coupons: explicit «Одинар» is a single; «Экспресс» is one parent record with its ordered legs nested inside. Do not split express legs into separate singles.
- Capture only explicit statuses in the source post: ✅ = WIN; ❌ = LOSS; 🅾️ = LOSS, confirmed by user review. «Прогноз принят/заключён» means accepted, not settled.
- Ignore stakes, possible returns, winnings, and profit figures. With an explicit status, TXT contains only source URL, coefficient, and status. Without a status, retain coupon type, event, selection, and coefficient.
- Reviewed 33 saved posts (#13210–#13249). #13222 is a 9-leg express with all legs retained, including Liverpool–Villarreal, shots on target / P1 @1.23, and Porto individual total / over 1.5 @1.47; TXT must retain both market and selection, and #13222's latest reviewed training record overrides prior rebuilt fields and archived/gallery edits at the end of rebuild, Stuttgart–Atletico @2.03 and Roma–Slovan @1.12. Preserve the named team in individual totals and the statistic type in statistical markets. #13224 is WIN; #13228's 🅾️ is LOSS; #13249 is under 5.5 @1.65. No review flags remain.
- Training: `training-examples/tokarev_2026-11-04.jsonl`. Export: `exports/TOKAREV_2026-11-04.txt`.
- Follow-up review: 33 posts (#13250–#13292; 33 distinct post IDs) are represented in `training-examples/tokarev_2026-11-20.jsonl`: 25 singles and 8 express parents containing 16 ordered legs. Ticket statuses: 17 WIN, 5 LOSS, 11 unset. Only visible caption markers set status; accepted-ticket banners do not.
- The follow-up covers Fonbet coupon screenshots, abbreviated totals, handicaps, foul and penalty-count markets, and quarter totals. #13284's first-leg price is 1.73 (previously displayed as 1.75); the screenshot shows an express total of 2.68. #13292's displayed express total is 3.72; its caption has no status marker. Coupon legs remain nested and are not counted as separate bets; stake amounts are excluded.
- Reviewed examples are applied by Telegram post ID and matching media SHA-256. When a channel profile lists multiple training files, later files take precedence on duplicate IDs.

## Ставка на X (@drawxmaster)

- Use the Masterdraw format: preserve each express as a parent record and emit each ordered leg as a separate single record. Do not count an express leg as an originally published single. For settled legs, the TXT export contains only source, coefficient, and status; the detailed event and selection remain in the structured record.
- The attached tickets show X (draw) selections. Record the displayed leg odds and the printed coupon coefficient. No stake amount is included.
- Map the three caption markers to the three legs left to right only when counts match. Keep parent status empty because no independent parent marker is present; do not infer or externally verify outcomes.
- Reviewed nine saved posts (#142–#150; Telegram source IDs 185–193): nine three-leg expresses and 27 child singles. Eight displayed coupon coefficients match the products of the three leg odds. For #142, preserve the printed 15.9286 and separately record the visible-leg product 15.92865; never overwrite the printed value.
- Training: `training-examples/drawxmaster_2026-11-05.jsonl`. Export: `DRAWXMASTER_PICKS.txt`.



## KFLG | Кэфология

- One post is one single pick. The channel is collected from Telegram Saved Messages by peer ID `-1002221674905`; collection does not resolve or join the source channel.
- Prefer a coefficient explicitly written in the caption, including the decimal after the flat label when `Кф` is omitted. Do not use unrelated bookmaker prices from the attached screenshot when the caption identifies the odds.
- Map caption markers `✅` → WIN, `❌` → LOSS, and `🔄` → REFUND. If no explicit marker is present, preserve the full pick for review.
- Export only the source publication link, coefficient, and confirmed status. Never export the author's flat stake or profit amounts.
- Reviewed posts #1325–#1335 are 11 singles with no unresolved coefficient. The verified coefficients for #1332, #1333, and #1334 are 1.80, 1.93, and 2.29. The 🔄 markers on #1326, #1329, and #1331 are REFUND.
- Training data: `training-examples/kflg_kefology_2026-11-21.jsonl`. Older examples #1316–#1324 remain in `training-examples/kflg_kefology_2026-11-06.jsonl`.
- Correct public publication URLs are `https://t.me/kefolog/<Telegram post ID>`, for example #1334 → `https://t.me/kefolog/1334`.

Rebuild the saved posts locally without Telegram access or image downloads:

```sh
cd ~/TELEGA_CAPTURE/TELEGA_CAPTURE_GIT &&
. .venv/bin/activate &&
telega_out="$HOME/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/kflg-review" &&
python scripts/rebuild_saved_posts.py --source @kefolog \
  --input "$telega_out/saved_posts.json" \
  --previous "$telega_out/rebuilt.jsonl" \
  --review-state "$telega_out/review_state.json" \
  --output "$telega_out/recheck/rebuilt_trained.jsonl"
```


- SV bet parsing follows caption structure: coefficient-backed picks remain separate singles unless the caption explicitly labels an express; explicit express parents retain their own total coefficient/status and ordered legs. Market thresholds such as `Over 2.5` are not prices. Exact source coefficients stay in JSONL; display rounding applies only to TXT.


## Dodep BET — learned image-layout profile (2026-12-06)

- Status (2026-12-08): `ARCHIVE_TECHNICAL_PASS / CANONICAL_DEPLOYMENT_IMPORT_PASS_OWNER_REPORTED / NEW_DATA_UNVALIDATED`. PR79 merged at `8e4153917770358476300e72c2d6865592ae513c`; main CI passed. Final offline Termux rebuild matched 1112/1112 compared fields without reviewed-answer lookup. Canonical worktree cutover preserved local files and the existing collector lock; owner reported successful lock acquisition and import of the learned profile from that worktree. This is not a live collection or blind-data acceptance.
- Method: two right-column OCR passes; 18 aggregate digit prototypes from 405 glyphs on 43 archived coupons; 16 coupons excluded from fitting. Layout and text rules were tuned on the archive, so this is not a blind future-data test.
- Local archive regression without coupon-answer lookup: 59/59 coupon totals and structures, 146/146 leg odds, events, markets and statuses (normalized text); 24 records remain marked for review. Unknown data is not inferred.
- Default Dodep rebuild candidate path validates peer and media bytes, preserves existing reviewed/manual examples, and exports candidate-only diagnostics and explicit coverage. Candidate rows are excluded from compact settlement TXT; no TRACK authorization or collection is implied.
- Raw examples, fit manifest, source images and benchmark evidence stay in the private Drive archive. PR78 evidence-bound archive rebuild remains available separately. The 24 review flags have been dispositioned against preserved evidence: 21 tickets lack a confirmed author outcome, one has an unfinished leg in the screenshot, and two have grey leg status requiring qualification. The weak-digit warning on a reviewed card was checked against its image; the value was correct. Five unlinked ladder report lines have plausible manual associations supported by chronology and visible card amounts; no universal automatic linkage is established. Preserve all diagnostic flags and distinguish source status from independently settled results. No code, model, source archive or financial record is changed by this documentation update. A separately authorized new-data check is still required; do not claim operational acceptance or a new collection authorization.
