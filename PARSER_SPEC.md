# TELEGA_CAPTURE — contract парсера ставок v0.1.1

## Назначение и границы

Парсер — отдельный read-only потребитель архива. Он не изменяет Telegram JSON, медиа, базу сборщика, checkpoint или результаты проверки. OCR остаётся внешним этапом: парсер принимает нативный текст Telegram и, если доступен, OCR-текст с provenance.

Один вход — одно сообщение Telegram с его message_id, датой, исходным текстом и ссылками на сохранённые медиа. Результат парсинга сохраняется отдельно и ссылается на исходное сообщение и SHA-256 медиа.

## Форматы, замеченные в примерах канала

1. **Карточка прогноза**: матч или спортсмен, соревнование, рынок и выбор, коэффициент; иногда статус, дата/время события, live-счёт и время матча, сумма и возможная выплата.
2. **Карточка букмекера**: одиночная ставка или экспресс. У экспресса несколько исходов, отдельный коэффициент на каждом исходе, общий коэффициент, сумма и возможная выплата.
3. **Текстовый список прогнозов**: один или несколько исходов в строках; часто указаны коэффициент и сумма, рядом могут быть комментарии и эмодзи.
4. **Отчёт или комментарий**: текст об уже опубликованных ставках или матче.
5. **Выкуп или удаление ставки**: отдельное событие с суммой выкупа или пометкой удаления. Кнопка «Выкупить» на снимке купона не подтверждает, что выкуп состоялся.
6. **Прогноз на игрока**: рынок может быть привязан к игроку, а не к паре команд.

UI Telegram — реакции, просмотры, комментарии, счётчик сообщений, имя канала и навигационные элементы — не являются ставочными полями.


`outcome_recap` — пост с явным результатом и одной ссылкой на сообщение этого канала. Он связывается с указанной ставкой по ID сообщения и не попадает в список новых ставок.

## Формат результата

Парсер выдаёт запись-кандидат с полями:

- `source_chat_id`, `source_message_id`, `source_revision_id`, `channel_rule_profile` (если найден профиль канала);
- `source_post_date` — дата публикации исходного сообщения; дата матча хранится отдельно в `legs[].event_date` и заполняется только по явно видимому тексту/OCR поста, иначе остаётся пустой; дата публикации не используется как дата матча;
- `record_type`: `tip_card`, `bookmaker_slip`, `text_list`, `recap`, `outcome_recap`, `cashout_or_removal`, `commentary` или `unknown`;
- `legs[]`: событие/участник, соревнование, рынок, выбор, коэффициент, индивидуальные сумма и выплата, prematch/live, дата события, счёт и игровое время, если они распознаны; сумма и выплата связываются с ногой только в локальном блоке карточки;
- `stake`, `possible_payout`, `total_odds`, `bookmaker`, `cashout_offer`, если распознаны;
- `reported_status`: единый явно указанный исход сообщения; при отсутствии или конфликте — `unknown`;
- `reported_outcomes[]`: маркеры исхода с привязкой к строке; у каждой ноги также есть `reported_status`;
- `evidence`: для каждого нормализованного поля — исходный текстовый фрагмент и источник (`telegram_text` или OCR);
- `ocr_engine`, `ocr_version`, `confidence`, когда использован OCR;
- `warnings[]` для неоднозначных или неполных полей.

Для неизвестных полей исходный текст и ссылка на оригинал сохраняются. Неуверенное значение не угадывается и остаётся пустым.

## Правила связки и статусов

- Рекомендация, скриншот купона букмекера и поздний отчёт — разные записи, даже если совпадают матч и рынок. Связь между ними допускается отдельно; автоматическое слияние запрещено.
- Повторное сообщение не считается новой ставкой только после явного подтверждения связи/дубликата по идентификаторам исходного сообщения и медиа.
- В тексте отчёта или строки прогноза маркеры исхода трактуются по заданной пользователем схеме:
  - `✅` или `🟩`, а также слово «выигрыш» (включая вариант «выйгрыш») → `WIN`;
  - `♻️` или слово «возврат» → `REFUND`;
  - `🚫`, `❌`, `❎` или слово «проигрыш» → `LOSS`.
- Исход привязывается к конкретной строке/исходу, рядом с которым стоит маркер или слово. Если OCR перенёс маркер на отдельную непосредственно предшествующую строку, он связывается только с ближайшей следующей строкой рынка до следующего маркера/исхода. Исходный маркер и фрагмент сохраняются в `evidence`. Противоречивые маркеры на одной строке дают `unknown` и warning.
- Фраза `Возможный выигрыш` или `Потенциальный выигрыш` обозначает расчётную выплату и не считается статусом `WIN`.
- Реакции Telegram не являются текстовыми маркерами исхода.
- `Не рассчитан` означает только явно показанный незавершённый статус.
- `Выкупить за …` — доступное действие, а не факт выкупа. Для подтверждённого выкупа требуется явное сообщение о выполнении.
- Live-счёт и время хранятся как наблюдение на момент публикации, отдельно от исхода ставки.
- Коэффициент, сумма и выплата сохраняются и как исходные строки, и как нормализованные числа; исходный коэффициент используется для идентификации записи и точных расчётов.
- Время нормализуется только при известном часовом поясе. Исходная строка времени всегда сохраняется.

## Ограничения версии v0.1.1

Автоматическое присвоение WIN/LOSS по результату матча, объединение записей из разных Telegram-сообщений, интерпретация Telegram-реакций, выбор ставки или изменение исходного архива.

## Формат выгрузки каналов

- Если статус явно виден, краткая строка содержит ссылку на пост, коэффициент и статус.
- Если статус отсутствует, строка сохраняет матч, рынок/выбор, период ставки и коэффициент; дата матча указывается отдельно, когда она явно присутствует в тексте или OCR. При отсутствии даты поле пустое.

## Текущая реализация

Чистая функция `telega_capture.parser.parse_message(message, source_chat_id=..., source_label=..., source_revision_id=..., ocr_blocks=...)` принимает Telethon JSON и OCR-блоки вида `{text, media_sha, engine, version, confidence}`. Для профилей каналов правила загружаются из `channel_rules.json`. Профиль @prognozysegodnya извлекает единственную заключительную рекомендацию и её коэффициент, очищает название матча от редакционного хвоста заголовка и оставляет статус пустым, как требует правило канала. Она возвращает кандидаты без записи в базу. Команда `parse-json` запускает её на одном архивном JSON-снимке и печатает результат в stdout:

```bash
telega-capture parse-json --input data/raw/ab/<sha256>
telega-capture parse-json --input data/raw/ab/<sha256> \
  --ocr-json ocr.json --source-chat-id=-1001326889073 \
  --source-label=@prognozysegodnya --source-revision-id=123
```

OCR-файл может быть JSONL (один объект на строку), JSON-массивом блоков или объектом вида `{"blocks": [...]}`. Команда `parse-json` не читает конфигурацию, SQLite и не подключается к Telegram.

Для пакетного разбора архива:

```bash
telega-capture parse-archive --data-dir data --chat-id=-1001326889073 --output parsed.jsonl
```

`parse-archive` читает схему 2 в режиме SQLite read-only, проверяет SHA-256 исходных JSON и записывает по одной строке JSONL на каждую содержательную редакцию сообщения. Метаданные, не меняющие `content_sha`, не дублируются. Файл результата создаётся только после успешного разбора всех выбранных редакций, должен находиться вне `data_dir` и не может перезаписать существующий файл. По умолчанию разбирается нативный текст. Команда `media-manifest` перечисляет уникальные сохранённые медиа и их относительные пути для внешнего OCR; `--ocr-json` принимает JSONL (по одному блоку на строку), JSON-массив или объект `{"blocks": [...]}` с блоками `{media_sha, text, engine, version, confidence}`. Блоки связываются с содержимым редакции по SHA-256 медиа. Для Termux добавлен `scripts/run_ocr_manifest.py`: запускает локальный Tesseract с `rus+eng`, проверяет SHA-256, пропускает неподдерживаемые медиа и создаёт sidecar без перезаписи.

Извлечение намеренно консервативно: неразобранные поля остаются пустыми; сумма и выплата связываются с ногой только в локальном блоке карточки, а сводные суммы купона остаются на уровне сообщения; неоднозначные значения получают warning.


## Bet-only archive output

The archive parser writes only revisions with one or more recognized bet legs.
Revisions without extracted legs are counted in the summary and omitted from the
JSONL output. The parser reports explicit status evidence only; it does not
calculate outcomes from scores or other context. Each explicitly marked leg
carries a display marker in `reported_status_marker` (✅, ♻️, or ❌). The
record-level status is set only when every extracted leg has the same explicit
status; otherwise it remains `unknown`. Unattached outcome text remains in
`reported_outcomes` as evidence and never labels a bet leg.



## Нормализация поля выбора по ручным исправлениям

Поле `selection` содержит только рынок и выбранный исход. Из него удаляются повтор названия матча, начальный маркер статуса, коэффициент, сумма и дата; исходные строки остаются в `evidence.market.text` и соответствующих evidence-полях. Поля `event`, `selection`, `odds` и `stake` остаются раздельными.

Формулировки по жёлтым карточкам сокращаются так:

- `Желтые карточки: Индивидуальный тотал 1-го: Больше (2)` → `ЖК ИТБ1 (2)`;
- `Желтые карточки: Индивидуальный тотал 2-го: Больше (1)` → `ЖК ИТБ2 (1)`;
- `Желтые карточки: Тотал: Больше (3.5)` → `Тотал ЖК >3,5`.

Команды/игроки и неразборчивые значения не восстанавливаются догадкой. Дата матча не включается в `selection`.

## Linked outcome recap posts

A message with an explicit outcome and a single same-channel Telegram post link
is treated as an outcome recap, not a new bet. The parser links its status to the
referenced bet record by message ID. The recap's embedded preview is excluded
from bet output to prevent duplication. Linked status evidence stays separate
from each market leg's direct status evidence. “Проход!” with a same-channel
link is WIN (✅); no result is calculated from scores.


## Bet source reference

Each exported bet record includes the channel label, original Telegram message
date, and a direct message URL so the receiving workflow can verify the source.
Linked outcome evidence includes the recap post URL as well.


## BIG WTA profile

For @bigwta, keep one accepted prediction card as one single unless the coupon visibly contains multiple ordered selections in one express. Preserve exact odds from the coupon when available. Do not export stake or possible payout. Terminal emoji in a pre-match prediction are observations only and never settle the bet; status remains unknown unless a separately reviewed recap establishes it. Recap/commentary posts are not new bets. `parse-archive --reviewed-json` accepts reviewed overrides with a channel-specific `channel_rule_profile`; recap-derived status evidence must be identified as review evidence and must not be represented as a marker on the original pre-match post.


## TOKAREV reviewed coupon follow-up (2026-11-20)

TOKAREV coupon corrections are held in a separate reviewed training file and loaded together with the earlier examples. A reviewed example applies only when both the Telegram post ID and the attached image SHA-256 match. Later-listed training files win if a reviewed post ID appears more than once.

For `tokarev_coupon`, map one explicit status marker in the Telegram caption (`✅` WIN, `❌`/`🅾️` LOSS) to the source post. Conflicting or missing markers stay unset. Do not treat «Прогноз принят» or «Прогноз заключён» as a result. Keep each Fonbet express as one parent with its ordered legs nested, keep a displayed total only, and preserve updated leg prices with the preceding visible price as evidence. Exclude stake and payout amounts, including OCR misreads of odds-change rows.

## User-excluded channels

Channels marked with `excluded_from_processing: true` in `channel_rules.json` are blocked from MTProto sync/audit, Saved Messages collection, archive parsing, saved-post rebuilds, and direct message parsing. The exclusion is checked before collection or review. A channel can be returned to processing only by removing its exclusion rule after the user asks.



## Единый формат коэффициентов в TXT

Исходные коэффициенты в JSONL, обучающих примерах, доказательствах и передаче TRACK не округляются. Только человекочитаемое отображение в TXT форматируется до сотых через `Decimal.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)` с удалением лишних конечных нулей. Примеры: `1.900 → 1.9`, `1.877 → 1.88`, `1.565 → 1.57`, `2.070 → 2.07`. Усечение и двоичный float запрещены. Правило применяется к одинарным ставкам, экспрессам и каждому плечу; исходный общий коэффициент экспресса не пересчитывается из плеч. Отсутствующий коэффициент остаётся отсутствующим. Если запись коэффициента изменилась при форматировании, TXT показывает точное исходное значение рядом.
