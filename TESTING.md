# Проверка TELEGA_CAPTURE для PR №1

## TOKAREV coupon retraining (2026-11-20)

Checked all 33 saved posts, their caption text, and attached screenshots from the user-provided review archive. The rebuilt output contains 33 parent records: 25 singles and 8 expresses with 16 ordered legs. Status counts are 17 WIN, 5 LOSS, and 11 unset. No express leg singles were emitted; no stake or payout fields were retained.

Post #13284 was checked against the screenshot: first leg 1.75 → 1.73, second leg 1.55, displayed express total 2.68. Post #13292 has no displayed express total and remains unset.

Regression checks: `python scripts/run_tests.py` — 82 tests passed on Python 3.12.14 / Telethon 1.45.0. The repeat-build command is:

```sh
python scripts/rebuild_saved_posts.py --input saved_posts.json --output rebuilt.jsonl --review-state review_state.json --source @bettingbmb
```

For verification, the review archive must include the media directory and the TOKAREV rule must list both reviewed training files. The output TXT contains one line per source post; the legs of an express remain together.

## TOKAREV correction follow-up (2026-11-20)

The screenshot for post #13292 visibly shows express total `3.72`; the reviewed example now stores it, with status left unset. The summary's former zero could mask unresolved review fields because the counter only read profile-specific `missing_or_ambiguous_field_count` values, which most profiles do not populate. It now falls back to distinct `review_needed_fields`; unparsed source posts remain separately visible in `source_posts_without_bets`.

Дата: 26.10.2026, Asia/Yekaterinburg. Исходный коммит текущего исправления:
`4c2c506c28e63f2a7b6a2fb9178a7e290576a4e4`.

## Дополнительное исправление: обновления числа участников опроса

По локальному revision-audit: 437 сообщений, 635 исходных JSON,
197 служебных переходов и 1 переход, затронувший только
`media.results.total_voters` вместе со служебными счётчиками.
Исключён исключительно `PollResults.total_voters` из версии содержания;
все исходные JSON, содержимое опроса и голоса по отдельным ответам сохранены.

Отпечаток обновлён с `telegram-content-v1` до `telegram-content-v2`.
Уже мигрировавшая пользовательская база обновляется повторно атомарно
по SHA-256-проверенным исходным JSON, без удаления файлов, смены checkpoint
или перезаписи первоначального содержимого. Проверены три новых сценария:
динамический счётчик без новых редакций, содержательные изменения опроса,
переход ранее мигрировавшей базы v1 -> v2 без потерь.

Итого **63 теста**, GitHub Actions **4/4 PASS** на Python 3.11–3.14.
Реальная база пользователя не открывалась и результат её миграции не утверждается.

## Предыдущий результат: исправление роста редакций

**60 тестов, 0 ошибок, 0 сбоев, 0 пропусков**, с заблокированными сетевыми
соединениями. Сохранены прежние 40 тестов и добавлены 20 регрессионных.
Использована установленная Telethon 1.45.0 на Python 3.12.14; сохранено исправление
зависимости tzdata для Termux из исходного коммита PR.

До исправления тест воспроизвёл результат: 436 сообщений, обновление views у 198
сообщений из повторно проверяемых 200 ID, добавление одного сообщения —
`new_revisions: 199`. После исправления — `new_revisions: 1`, 437 сообщений,
437 содержательных редакций и 437 raw-файлов. Это подтверждение механизма в коде,
а не анализ недоступной здесь пользовательской базы.

Отдельная тестовая база схемы 1 содержит 437 сообщений, 635 исходных JSON и
14 отметок unavailable. Миграция сохраняет все 635 файлов и строк, их хеши,
ID, указатели messages, checkpoint=437 и все 14 отметок. Логический счётчик
редакций показывает 437, а raw_snapshots остаётся 635; verify проходит.
Это синтетические данные со 198 заранее известными служебными дублями; реальное
число содержательных версий в пользовательской базе вычислит миграция.

Дополнительно проверены:

* 100 изменений просмотров не добавляют ни одной строки revisions или raw-файла;
  таблица observations остаётся одной строкой на сообщение.
* Просмотры, пересылки, реакции, счётчики комментариев и обновления токенов
  вложений не меняют fingerprint; оригинальный JSON не изменяется.
* Сохраняются текст, entities, edit_date, reply, медиа, имя файла, кнопки,
  альбом и неизвестные поля; изменения текста и возврат к старому тексту
  с новой edit_date сохраняются как отдельные реальные редакции.
* На настоящих TL-объектах Telethon обновление file_reference/access_hash/views
  не меняет fingerprint, а переименование документа меняет.
* Офлайн revision-audit выдаёт имена изменённых полей раздельно для служебных
  и содержательных изменений, без текста сообщения или значений токенов.
* Повреждённый оригинал останавливает миграцию с откатом схемы и освобождением
  блокировки; повтор после восстановления файла проходит.
* Отсутствующий оригинал не подменяется другим JSON с новыми метриками;
  verify обнаруживает неправильный content_sha, а сохранение не подавляет
  настоящее изменение по повреждённому индексу.

Точный перечень полей, породивших 199 редакций в реальном архиве, нельзя
установить по одним счётчикам 437/635/14. Для него предусмотрена офлайн-команда
`telega-capture --config config.json revision-audit`. При первом открытии после
обновления выполняется миграция схемы 1 -> 2; она не удаляет старые оригиналы.
Пользовательская база и резервная копия в этой среде не открывались и не менялись.
Новые снимки только исключённых метрик намеренно не архивируются; полные JSON
первого наблюдения каждого нового содержания и все прежние оригиналы сохраняются.

GitHub Actions проверяет весь набор на Python 3.11/3.12/3.13/3.14; результаты
конкретного коммита — в [Checks PR №1](https://github.com/i09038111-cyber/TELEGA_CAPTURE/pull/1/checks).
Реальный сбор, Telegram-секреты и OCR при исправлении не использовались.

## Предыдущая проверка: 40 тестов

Исходные **18 тестов заново запущены и прошли**. После проверки пограничных
сценариев добавлены 22 регрессионных теста. Первые расширенные проверки воспроизвели
ошибки повреждённого кэша/JSON, валидации конфигурации, путей, внешних ключей и
версии схемы. Отдельно воспроизведено сохранение старого имени при переименовании
вложения без изменения его байтов. Ошибки исправлены.

На предыдущем этапе: **40 тестов, 0 ошибок, 0 сбоев, 0 пропусков**.
Среда: Linux, Python 3.12.14, Telethon 1.45.0; новое виртуальное окружение
с зависимостями из `constraints.txt`. Проверки `pip check`, компиляция исходников
и запуск справки установленной CLI также прошли.

Полный набор запускается так:

```bash
python -m pip install -c constraints.txt -e .
python scripts/run_tests.py
python -m pip check
python -m compileall -q src tests scripts
telega-capture --help
```

`run_tests.py` запрещает socket connect/connect_ex/create_connection/getaddrinfo
и считает любой пропуск теста ошибкой. Настоящие TL-объекты Telethon используются
только для сериализации фото и документов. В тестах CLI онлайн-функция подменена;
TelegramClient не авторизуется и реальный сбор не выполняется. Подпроцесс
аварийного теста работает только с локальным Store.

## Проверенные сценарии

| Область | Проверка и результат |
|---|---|
| Архивы | Настоящий ZIP больше 3 МиБ с небезопасным именем члена сохраняется побайтно; не распаковывается; SHA-256 совпадает |
| Дубли | Повторный JSON не создаёт редакцию; каналы независимы; одинаковые байты разных сообщений имеют один blob |
| Редакции | Старый JSON остаётся доступен; актуальное имя вложения принадлежит своей редакции; повторная загрузка неизменных байтов не требуется |
| Повреждения | SHA-256 проверяется при использовании кэша; повреждённый blob повторно загружается; JSON восстанавливается при повторном наблюдении |
| Пропуски | Интервалы ID без материализации миллионов значений; аудит 205 ID в пакетах 100/100/5; аудит не продвигает checkpoint |
| Ошибка аудита | Ошибка транспорта не превращается в ложные отметки unavailable; сохранённые удалённые сообщения не стираются |
| Сбои загрузки | Ошибка диска и усечённый документ не сохраняют редакцию и не продвигают checkpoint |
| Сбои файлов | Ошибка rename и ошибка fsync после публикации blob допускают безопасный повторный запуск |
| Сбой SQL | Ошибка внутри транзакции откатывает каталог и checkpoint |
| Авария процесса | Настоящий os._exit(77) в SQL-триггере: после нового открытия SQLite виден только подтверждённый checkpoint; повторная запись завершается успешно |
| Пути | Имена ../../ остаются метаданными; неожиданный путь транспорта и symlink отвергаются; verify не читает произвольный путь из каталога |
| SQLite | Проверяются integrity_check и foreign_key_check; неизвестная версия схемы не понижается; блокировка освобождается при ошибке инициализации |
| Конфигурация | Отвергаются строка/словарь вместо списка источников, пустые имена и нецелая/логическая глубина перепроверки |
| Конфиденциальность | Исключение с контрольной строкой не раскрывает её в stderr; status/verify работают с пустым окружением и без онлайн-клиента |
| Права | Каталог данных 0700, новые объекты и база 0600; один процесс на каталог; локальная config.json исключена из Git |

## Проверка зависимостей и CI

На предыдущем этапе `pip-audit 2.10.1` проверил четыре закреплённые зависимости через
сервис PyPI: Telethon 1.45.0, pyaes 1.6.1, rsa 4.9.1, pyasn1 0.6.4.
**Известных уязвимостей на момент проверки не обнаружено.** Проверка выполнялась
отдельно от тестового окружения; pip-audit не добавлен в зависимости приложения.
Она предшествовала добавлению tzdata в PR и не является новым аудитом всех текущих зависимостей.

Workflow `.github/workflows/tests.yml` запускает полный набор для PR в main
на Python 3.11/3.12/3.13/3.14. Права `contents: read`, нет pull_request_target,
действия закреплены SHA, сохранение Git-учётных данных выключено. Пользовательские
секреты workflow не запрашивает. Синтаксис YAML, матрица, SHA действий и ограничения
прав проверены локально. Фактические результаты GitHub Actions доступны в
[Checks PR №1](https://github.com/i09038111-cyber/TELEGA_CAPTURE/pull/1/checks).

## Границы проверки

Реальный сбор, вход в аккаунт и использование Telegram API-секретов не выполнялись.
Android/Termux на устройстве и реальный отказ питания не проверялись: аварийный
тест подтверждает восстановление после завершения процесса, а не гарантии
контроллера накопителя. Проверка зависимостей отражает опубликованные сведения
на дату проверки. Разрывы ID не доказывают потерю сообщения; verify не доказывает
полноту удалённой истории и самостоятельно ничего не загружает.

OCR v0.8 не запускался и не изменялся. main и другие проекты не изменялись;
объединение PR не выполнялось.

## SV bet caption coefficients and shared TXT display (2026-11-28)

Rebuilt the provided SV bet archive offline (2 saved posts, 2 images, 2 singles). The stable profile pattern now extracts the coefficient immediately before the bracketed flat count and visible result marker, for example `1.900 [5 флетов]❌`; caption values outrank screenshot OCR. The rebuilt JSONL keeps `1.900` and `1.877` exactly, records the Telegram caption line as coefficient evidence, and reports 0 missing or ambiguous fields.

The shared TXT writer formats labeled odds with `Decimal.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)`, trims trailing zeros, and adds the original value beside any changed display. Express totals remain source values and are not recalculated from rounded legs. Exact JSONL values and calculation paths are unchanged.

Regression coverage checks SV bet posts #2232/#2233, a new unseen caption, the ten-example training file (eight retained plus two additions), the required rounding examples and exact-value handoff. Full offline suite: `python scripts/run_tests.py` — 129 tests passed on Python 3.12.14; network access is blocked by the runner.

Rebuild command from the repository root (after extracting the supplied archive into `saved_posts.json`, `review_state.json`, and `media/`):

```sh
python scripts/rebuild_saved_posts.py --input saved_posts.json --output rebuilt.jsonl --review-state review_state.json --source @SVBet_Esports
```

This archive-only rebuild performs no Telegram collection. It produces `SV_BET_STATUS_ODDS.txt` beside the JSONL output. Operational acceptance remains pending a Termux rebuild and review in the main TELEGA chat.

