# Проверка TELEGA_CAPTURE для PR №1

## TOKAREV coupon retraining (2026-11-20)

Checked all 33 saved posts, their caption text, and attached screenshots from the user-provided review archive. The rebuilt output contains 33 parent records: 25 singles and 8 expresses with 16 ordered legs. Status counts are 17 WIN, 5 LOSS, and 11 unset. No express leg singles were emitted; no stake or payout fields were retained.

Post #13284 was checked against the screenshot: first leg 1.75 → 1.73, second leg 1.55, displayed express total 2.68. Post #13292 has no displayed express total and remains unset.

Regression checks: `python scripts/run_tests.py` — 82 tests passed on Python 3.12.14 / Telethon 1.45.0. The repeat-build command is:

```sh
python scripts/rebuild_saved_posts.py --input saved_posts.json --output rebuilt.jsonl --review-state review_state.json --source @bettingbmb
```

For verification, the review archive must include the media directory and the TOKAREV rule must list both reviewed training files. The output TXT contains one line per source post; the legs of an express remain together.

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
установить по одним счётчикам 437/635/14. Для него предусмотрена офла�