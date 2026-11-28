# TELEGA_CAPTURE

Отдельный сборщик исходников Telegram на Python для Android Termux.
Основной транспорт — MTProto (Telethon). Начало сбора по умолчанию:
**19.10.2026 00:00 Asia/Yekaterinburg**, включительно.

Первый модуль сохраняет сообщения, их наблюдаемые редакции, фотографии и документы,
включая архивы. Он проверяет дубли, подозрительные разрывы ID и целостность файлов.
OCR v0.8 остаётся резервным внешним этапом; в сборе не участвует.
Подробности: [ARCHITECTURE.md](ARCHITECTURE.md).

## Структура проекта TELEGA

Этот репозиторий — модуль CAPTURE в TELEGA; финансовый учёт остаётся за TRACK. Карта Drive, правила объединения и неактивный сводный реестр описаны в [черновике объединения TELEGA](docs/TELEGA_UNIFICATION_DRAFT.md).

## Установка в Termux

Понадобится актуальный Termux и Python 3.11+. Скопируйте проект во внутреннюю
папку Termux, например `~/TELEGA_CAPTURE`. Все команды ниже выполняйте в ней.

```bash
pkg update
pkg install python python-pip tzdata
python -m venv .venv
source .venv/bin/activate
python -m pip install -c constraints.txt -e .
cp config.example.json config.json
chmod 600 config.json
```

В `config.json` замените `@replace_with_channel` на нужные каналы/чаты, к которым
есть доступ. Секретов в JSON нет. Пути `data_dir` и `session` считаются относительно
конфигурации. Дата и часовой пояс заданы явно; если нужен другой часовой пояс,
измените его **до первого сбора**. Для другой даты после начала используйте новую
`data_dir`. Один и тот же session-файл также не используйте одновременно в разных
процессах. Приложение сериализует доступ к одному `data_dir`.

## Секреты и первый вход — только локально

Получите собственные API ID и API hash в `https://my.telegram.org`.
Не отправляйте их в чат. Введите в терминале Termux с отключённым отображением
ввода; значения не попадут в историю команд:

```bash
read -r -s -p 'Telegram API ID: ' TELEGRAM_API_ID; printf '\n'
read -r -s -p 'Telegram API hash: ' TELEGRAM_API_HASH; printf '\n'
export TELEGRAM_API_ID TELEGRAM_API_HASH
telega-capture --config config.json login
```

Телефон, код Telegram и пароль 2FA запрашиваются исключительно локально.
Сессия сохраняется в `data/telegram.session`; она предоставляет доступ к аккаунту,
поэтому не публикуйте весь каталог `data` и не добавляйте его в Git.
Пути конфигурации и сессии не переносятся: перед подключением файлы конфигурации
ограничиваются правами `0600`, каталог сессии — `0700`, а существующий файл сессии —
`0600`. Программа задаёт umask 077, поэтому новые локальные файлы закрыты для других
пользователей устройства. При следующем открытии терминала API-переменные нужно
задать снова; хранить их в исходниках не требуется.

## Сбор и проверки

```bash
telega-capture --config config.json sync
telega-capture --config config.json status
telega-capture --config config.json verify
```

`sync` забирает историю до вершины, известной в начале запуска, затем завершается.
Повторяйте команду для новых сообщений. Последние 200 ID перепроверяются для редакций;
глубина меняется через `overlap_ids`. Старые редакции требуют явного аудита.
`status` и `verify` работают без API-секретов и подключения к Telegram.

Если status показывает, например, `gap_candidates: [[120, 125]]`, запросите диапазон:

```bash
telega-capture --config config.json audit --source @your_channel --start 120 --end 125
```

`--source` должен точно совпадать с источником в конфигурации. Диапазон включительный,
не более 10000 ID за запуск. Аудит повторно скачает доступное и сохранит отметки
недоступности, но не сдвинет checkpoint. Разрыв ID сам по себе не означает потерю.
Удалённые на сервере сообщения, сохранённые ранее, остаются в локальном архиве.

Коды возврата: 0 — успех, 1 — ошибка/повреждение при verify, 130 — прерывание.
При ошибке выдаётся класс исключения без содержимого сообщений и секретов.
Проверьте локально конфигурацию, сеть, сессию, доступ к источнику и место на диске;
повторный запуск продолжит сбор с подтверждённого checkpoint.

Для длительной работы Android может потребовать отключить оптимизацию батареи
для Termux. При установленном Termux:API можно использовать `termux-wake-lock`.
Планировщик должен запускать sync последовательно и учитывать ненулевой код возврата.

## Хранилище и резервная копия

```text
data/
  capture.sqlite3          # каталог, редакции, checkpoint, результаты аудита
  capture.sqlite3-wal      # может присутствовать во время работы
  capture.lock             # блокировка процесса
  telegram.session         # секретная пользовательская сессия
  raw/ab/<sha256>          # полные JSON-снимки сообщений
  blobs/ab/<sha256>        # байты изображений/документов/архивов
  staging/                # временные загрузки
```

Исходное имя вложения хранится в SQLite, физическое имя — хеш. Архивы не
распаковываются. JSON содержит оригинальный текст и метаданные, а не только
извлечённую ставку. Для чтения текущих сообщений:

```sql
SELECT m.chat_id, m.message_id, r.raw_path, r.media_path, r.media_name
FROM messages m JOIN revisions r ON r.id = m.revision_id
ORDER BY m.chat_id, m.message_id;
```

Для резервной копии остановите процессы сбора и скопируйте весь `data_dir`,
включая WAL, если он остался. Храните копию с защитой, подходящей для сессии аккаунта.
Не копируйте только основной SQLite-файл во время записи. Проверка `verify` выявляет
повреждения, но не заменяет резервную копию и не ремонтирует файлы автоматически.

## Исправление роста редакций при повторном сборе

Редакция определяется содержанием сообщения отдельно от полного JSON. Изменения
просмотров, пересылок, реакций, счётчиков комментариев, числа участников опроса и токенов вложений больше
не создают новые редакции и raw-файлы при повторной проверке последних 200 ID.
Настоящие изменения текста, форматирования, медиа, имени файла, edit_date,
кнопок и неизвестных полей сохраняются полным оригинальным JSON.

При первом открытии после обновления база автоматически переходит на схему 2.
Все старые JSON и строки сохраняются; checkpoint и отметки недоступности остаются
на месте. Поэтому `status.revisions` может уменьшиться: это теперь содержательные
версии, а `raw_snapshots` показывает прежние физические снимки. Старые дубли
не удаляются. Дополнительные поля: `legacy_metadata_snapshots` и
`metadata_only_observations`. Существующая резервная копия нужна для возврата
на старую версию программы: она не поддерживает схему 2.

После обновления можно офлайн установить, какие поля давали лишние редакции:

```bash
telega-capture --config config.json status
telega-capture --config config.json revision-audit
telega-capture --config config.json verify
```

Эти команды не подключаются к Telegram и не требуют API-секретов. Первое открытие
выполняет описанную миграцию базы. `revision-audit` выводит только пути изменённых
полей и их частоты, без текста сообщений и значений токенов. Новые отдельные
JSON для изменений только метрик намеренно не сохраняются; полные оригиналы
содержательных версий остаются неизменными. Подробные правила — в ARCHITECTURE.md.

## Локальный разбор архивной записи

Парсер прогнозов работает отдельно от сбора. Чтобы получить JSON-кандидат из одного
сохранённого исходника, укажите его путь:

```bash
telega-capture parse-json --input data/raw/ab/<sha256>
```

Для OCR-текста передайте JSON с массивом блоков (или объектом `{"blocks": [...]}`):

```bash
telega-capture parse-json --input data/raw/ab/<sha256> \
  --ocr-json ocr.json --source-chat-id=-1001326889073 --source-revision-id=123
```

Команда печатает поля и фрагменты-основания в stdout; она не меняет архив, SQLite
или checkpoint и не подключается к Telegram. Формат и границы парсера описаны в
[PARSER_SPEC.md](PARSER_SPEC.md).

Для пакетного разбора всех содержательных редакций одного канала используйте:

```bash
telega-capture parse-archive --data-dir data --chat-id=-1001326889073 --output parsed.jsonl
```

Команда читает базу и исходные JSON в режиме только чтения, проверяет SHA-256,
сохраняет разные содержательные редакции отдельно и не перезаписывает существующий
файл результата. Выходной JSONL должен находиться вне `data_dir`. Для подготовки
OCR список сохранённых файлов можно получить так:

```bash
telega-capture media-manifest --data-dir data --chat-id=-1001326889073 --output media.jsonl
```

Внешний OCR обрабатывает файл по пути `data/<media_path>` и формирует sidecar JSONL: по одному
JSON-объекту на строку, например `{"media_sha":"<sha256>","text":"...","engine":"...","version":"...","confidence":0.9}`. Также принимаются JSON-массив и объект с полем `blocks`.
Затем передайте его в пакетный разбор:

```bash
telega-capture parse-archive --data-dir data --chat-id=-1001326889073 \
  --ocr-json ocr.json --output parsed-with-ocr.jsonl
```

Блоки связываются с редакциями по SHA-256 сохранённого медиа.

Чтобы автоматически создать такой sidecar в Termux, установите Tesseract и русскую
модель, затем запустите готовый скрипт:

```bash
set -e
pkg install tesseract curl
mkdir -p "$PREFIX/share/tessdata"
curl -fL https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/rus.traineddata \
  -o "$PREFIX/share/tessdata/rus.traineddata"
tesseract --list-langs
python scripts/run_ocr_manifest.py --data-dir data \
  --manifest media.jsonl --output ocr.json
```

Скрипт пропускает не-изображения, проверяет SHA-256, показывает ход обработки и
не перезаписывает существующий sidecar. Tesseract использует локальную модель
`rus+eng`; результаты сложных bookmaker-карточек требуют визуальной проверки.

## Просмотр скриншотов и исключение из OCR

Откройте сохранённые изображения рядом с OCR-текстом, ставочными полями и ссылками на исходные посты:

```bash
python scripts/review_media.py --data-dir data \
  --manifest media.jsonl --ocr-json ocr.json --parsed parsed.jsonl --open
```

Оставьте команду работающей в Termux; остановка — Ctrl+C. В поле OCR можно поправить текст и сохранить исправление. Правки сохраняются отдельно в `~/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/ocr-corrections.json`; они подменяют OCR-текст этого скриншота при следующем разборе. Кнопка «Не распознавать OCR» сохраняет SHA-256 скриншота в `ocr-excluded.json`; «Вернуть в OCR» снимает отметку. Галерея не меняет архив, базу, checkpoint или исходный OCR sidecar.

Чтобы исключённые изображения не попадали в следующий OCR sidecar:

```bash
python scripts/run_ocr_manifest.py --data-dir data \
  --manifest media.jsonl --exclude-json ~/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/ocr-excluded.json \
  --corrections-json ~/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/ocr-corrections.json \
  --output ocr-filtered.json
```

Отметки также исключают уже сохранённые OCR-блоки при пакетном разборе:

```bash
telega-capture parse-archive --data-dir data --chat-id=-1001326889073 \
  --ocr-json ocr.json --exclude-json ~/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/ocr-excluded.json \
  --corrections-json ~/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/ocr-corrections.json \
  --output parsed-filtered.jsonl
```

## Сбор ставок из сохранённых постов Олега Соловьёва

Сборщик читает пересланные посты `@solovyev_project` из Telegram «Избранного», объединяет альбомы, сохраняет изображения и выполняет OCR. После сбора он пересобирает ставки и открывает в браузере только карточки с пропущенными или конфликтующими полями. Каждая карточка показывается целиком со всеми вложениями; отметка «Проверено» и исправленный OCR сохраняются локально.

```bash
python scripts/review_saved_posts.py --config config.json --source @solovyev_project
```

Правки JSONL можно добавить к встроенным подтверждённым правкам, повторив `--corrections` для каждого файла:

```bash
python scripts/review_saved_posts.py --config config.json --source @solovyev_project \
  --corrections ~/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/telega-capture-corrections.jsonl
```

Чтобы снова открыть сохранённый набор без входа в Telegram, используйте `--serve-only`. По умолчанию результат пересборки хранится рядом с `saved_posts.json` в `rebuilt.jsonl`; при необходимости его путь можно задать через `--parsed`. `--previous` указывает предыдущий JSONL, из которого разрешено сохранять только ранее проверенные поля.

```bash
python scripts/review_saved_posts.py --serve-only \
  --output ~/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/saved-review
```

Для явного повторного пересбора из уже сохранённых постов (без подключения к Telegram)
с применением пользовательских и дополнительных проверенных исправлений:

```bash
python scripts/rebuild_saved_posts.py \\
  --input ~/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/saved-review/saved_posts.json \\
  --output ~/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/rebuilt.jsonl \\
  --previous ~/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/saved-review/rebuilt.jsonl \\
  --review-state ~/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/saved-review/review_state.json \\
  --corrections reviewed-corrections/solovyev_project.jsonl \\
  --corrections reviewed-corrections/solovyev_project_audit.jsonl \\
  --source @solovyev_project
```

### Повторная сборка @prognozysegodnya

Из сохранённого `saved_posts.json` в Termux:

```bash
cd "$HOME/TELEGA_CAPTURE/TELEGA_CAPTURE_GIT" &&
git pull --ff-only &&
telega_out="$HOME/storage/shared/Download/TELEGA_CAPTURE_MTPROTO/prognozysegodnya-review" &&
python scripts/rebuild_saved_posts.py --source @prognozysegodnya \
  --input "$telega_out/saved_posts.json" \
  --output "$telega_out/recheck/rebuilt.jsonl"
```

В `recheck/PROGNOZYSEGODNYA_PICKS.txt` сохраняются ссылка на пост, матч, выбор,
дата матча в формате ISO, время из заголовка и коэффициент. Коэффициент может
быть целым. Статус остаётся пустым в JSONL и не выводится в TXT. Галочки в
аналитических абзацах не считаются результатом. Для даты и времени используется
заголовок, при пропуске этих полей запись отмечается для проверки. Команда читает
локальный экспорт и не скачивает публикации.

Контрольный набор за 1–12 ноября 2026 года содержит 45 постов, 45 одинаров
и 0 неоднозначных записей. [Обучающие примеры](training-examples/prognozysegodnya_match_date_2026-11-01_2026-11-12.jsonl)
содержат заголовки, строки ставок и ожидаемые поля для регрессионного теста.

В JSONL у каждой записи указывается структура купона: одиночная ставка,
несколько самостоятельных одинаров или экспресс. Сумма экспресса относится только
к родительскому купону; плечи не получают повторные суммы. Неустановленная структура
и незаполненные обязательные поля остаются в `review_needed_fields`, даже если
карточка ранее помечена проверенной. Для текстовой выгрузки используйте:

```bash
python scripts/export_oleg_audited.py --input rebuilt.jsonl --output oleg-bets.txt
```

Выгрузка включает ID исходного поста и SHA-256 изображения для каждой позиции;
сумма возможного выигрыша не выводится.

## Тесты

Основные тесты не требуют Telethon, сети, аккаунта или секретов:

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```

Проверены: точная граница даты, дубли и редакции, независимость каналов,
возобновление после обрыва, ошибки и усечённые вложения, транзакционный откат,
переиспользование архивов, безопасные имена, аудит пропусков, SHA-256,
блокировка процесса и запрет незаметной смены границы сбора.

При установленном Telethon дополнительно запускаются проверки настоящих
TL-объектов документа/фотографии и сохранности JSON; без библиотеки они пропускаются.
Проверенная версия Telethon — 1.45.0, версии зависимостей зафиксированы в constraints.txt.

Полный проверочный запуск после установки зависимостей:

```bash
python scripts/run_tests.py
python -m pip check
```

Этот запуск блокирует сетевые соединения, требует установленный Telethon и
завершается ошибкой при любом пропущенном тесте. Включены 63 теста: прежние 60 и 3 проверки счётчика участников опроса,
его отличия от содержательных изменений и повторной миграции существующей базы. Локальный отчёт —
[TESTING.md](TESTING.md).

GitHub Actions автоматически запускает этот набор для PR в `main` на Python
3.11, 3.12, 3.13 и 3.14. Workflow не запускает сбор, не обращается к Telegram
и не использует пользовательские секреты. Права — `contents: read`, действия
закреплены SHA-коммитами, сохранение Git-учётных данных выключено.

Реальный сбор требует вашего локального входа. Тестирование Android и
подключение к реальному аккаунту в этой среде не выполняются.


## Категории источников

`source_categories.json` ведёт отдельный реестр подтверждённо закрытых каналов. Их архивы хранятся отдельно под `data/closed/<source>_<since>` и собираются только с Telegram-аккаунта, у которого есть доступ. Файлы сессий и секреты API в репозиторий не добавляются. Реестр доступа не подменяет индивидуальные правила извлечения: профиль нового канала создаётся после проверки его постов.


## Excluded channels

The user exclusion flag in `channel_rules.json` prevents matching channels from being collected or parsed through the regular sync, Saved Messages, archive, and review entry points. Do not bypass the flag by calling a lower-level workflow.
