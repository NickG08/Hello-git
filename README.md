# KZ Bond Monitor

Валютные облигации на KASE и AIX на одной странице: единая таблица с YTM,
дюрацией, купонами и рейтингами, карточка каждой бумаги, автоматический сбор
данных по расписанию торгового дня и «Записка» с топом доходностей.

Сайт: https://kazbonds-monitor.msk1.amvera.tech/

## Архитектура

```
kzbonds/
  sources/kase.py      # сбор + расчёты KASE
  sources/aix.py       # сбор + расчёты AIX
  normalize.py         # единая схема полей + флаг price_quality
  db.py                # хранение снапшотов (SQLite по умолчанию, через SQLAlchemy)
  coupons.py           # графики купонов и сообщения о выплатах KASE
  ratings.py           # кредитные рейтинги (данные — ratings.json)
  prospectus.py        # недостающие условия выпусков KASE из проспектов
  aix_docs.py          # то же для AIX
  analysis.py          # «Записка» (markdown)
  pipeline.py          # оркестрация: fetch -> normalize -> save -> note
  site.py              # сборка страницы из site_template.html
  scheduler.py         # прогоны по расписанию торгового дня
  serve.py             # веб-сервер: страница, превью ссылки, адрес для резервной копии
scripts/run_pipeline.py    # один прогон вручную
scripts/restore_backup.py  # сборка базы из резервной копии
Dockerfile, amvera.yaml    # контейнер сайта
.github/workflows/db-backup.yml  # ежедневная резервная копия (работает из ветки main)
```

Каждый прогон пайплайна пишет **новый снапшот** (не перезаписывает старый),
с `run_id`/`fetched_at`. Это даёт историю по времени и позволяет спокойно
добавлять новые поля позже — старые снапшоты просто читаются с NULL в
новых колонках.

### Единая схема и флаг качества цены

`kzbonds/normalize.py` — единственное место, где меняется набор полей и
логика `price_quality`. Сейчас: `OK`, `STALE_OR_ESTIMATED` (фоллбэк:
HTML-парсинг, кэш профиля, купон из текста), `ILLIQUID` (нет цены/сделок
сегодня), `NO_PRICE`, `NO_YTM`, `CAPITALIZING` (капитализация купона,
YTM не считается), `FLOATING` (плавающая ставка, ставка неизвестна).
Набор полей расширяется через `UNIFIED_COLUMNS` и словарь
`_FLAG_TO_QUALITY` там же.

### «Записка»

`kzbonds/analysis.py::generate_note` — топ доходностей по валютам среди бумаг,
у которых YTM показан в таблице (сделка не старше 30 дней); бумаги, до
погашения которых меньше 90 дней, в топ не идут.

## Быстрый старт (локально)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp env.example .env

python scripts/run_pipeline.py                       # один сбор данных (несколько минут)
python -m kzbonds.site --mode site --out site.html   # собрать страницу
python -m kzbonds.serve                              # или весь сервис: расписание + страница (порт PORT, по умолчанию 80)
```

## Размещение

Сайт работает на Amvera и собирается из ветки `site` по корневому `Dockerfile`.
Подойдёт любой Docker-хостинг с постоянным диском (от 1 ГБ памяти):
примонтировать диск в `/data`, открыть порт 80 (или задать `PORT`) и задать
переменные `KZBONDS_METRIKA_ID`, `KZBONDS_SITE_URL` и `KZBONDS_BACKUP_KEY`.
Без базы сервер сам соберёт данные при первом запуске; историю снапшотов
переносят из резервной копии.

### Резервная копия базы

По будням вечером GitHub Actions (`.github/workflows/db-backup.yml`) забирает с
сайта снапшоты, сохранённые после прошлого раза, и кладёт их файлом в ветку
`backup` (`snapshots/*.jsonl.gz`). Адрес `/backup/snapshots` открыт только с
ключом `KZBONDS_BACKUP_KEY`; тот же ключ — в секретах репозитория.

Восстановить базу:

```bash
git fetch origin backup && git worktree add ../kzbonds-backup origin/backup
python scripts/restore_backup.py --out data/kzbonds.db ../kzbonds-backup/snapshots/*.jsonl.gz
# с базой, скачанной вручную: добавить --base путь/к/kzbonds.db
```

## Тесты

```bash
pytest tests/ -q
```

Сетевой слой (`sources/kase.py`, `sources/aix.py`) не мокается тестами — это
живые скраперы сторонних API без официального SLA; проверяйте их реальным
прогоном `python scripts/run_pipeline.py` перед релизом.
