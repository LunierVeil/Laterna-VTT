# Локальная разработка и Pull Request

Публичный checkout самодостаточен: отдельные закрытые репозитории, private credentials
и локальные инструкции не нужны для установки, tests/build/CI или Windows packaging.
Frontend использует один Zustand store и FSD; backend/DataHome/Alembic/campaign lifecycle
реализованы в объёме профильных контрактов. Beta 0.5 ещё не выпущена.

## Окружение

Python **3.12** ([.python-version](../.python-version)), Node **24** ([.nvmrc](../.nvmrc)),
npm ci по lockfile. Node 20 не подходит для прямых TypeScript-тестов.
Windows ZIP включает embedded Python; игроку Node не требуется. Для browser fixture
с POSIX server/.venv/bin используйте Linux/WSL; ZIP отдельно проверяется в Windows Actions.

Из корня свежей копии:

```bash
python3.12 -m venv server/.venv
server/.venv/bin/python -m pip install -r server/requirements.txt
npm --prefix web ci
./dev.sh
```

Vite — http://localhost:5173, API — http://127.0.0.1:8000.
`./dev.sh` запускает оба процесса; Ctrl+C останавливает их. `./dev.sh check` требует
живой **тестовый** сервер и не заменяет build/Chromium. `dev.sh reset` — разрушительный
режим, не использовать для проверки пользовательской кампании.
`.env.example` — пример, не автоматически загружаемый конфиг; секреты не в Git.

## Игровой, ручной и Docker-запуск

Linux: `./laterna.sh`, `./laterna.sh porthole`, `./laterna.sh gm`, `PORT=9000 ./laterna.sh`.
Windows: laterna.bat из проверенного распакованного ZIP; исходный
[windows/laterna.bat](../windows/laterna.bat) требует embedded Python и собранный frontend
рядом. LAN/Porthole — [README](../README.md), [FIRST_SESSION](FIRST_SESSION.md).

Ручной backend, после создания venv выше:

```bash
cd server
.venv/bin/python -m uvicorn app.main:app --reload --port 8000 --no-proxy-headers
```

Frontend в другом терминале из корня:

```bash
npm --prefix web ci
npm --prefix web run dev
```

SQLite DATABASE_URL по умолчанию относителен cwd; скрипты запуска используют server.
UPLOAD_DIR и GM_KEY_FILE в Linux dev по умолчанию указывают в server.
Выбор DataHome и диагностика startup описаны в [PB05_DATAHOME](PB05_DATAHOME.md).
При отказе preflight сохраните исходную SQLite, её журналы, uploads и ключ ГМ.

Dev Compose (существующая PostgreSQL-альтернатива):

```bash
docker compose up --build
```

Vite :5173, API :8000; тестовые credentials и bind mounts. Это не production
и не утверждённая topology Beta (цель G1 — SQLite/DataHome). `docker compose down`
сохраняет volume pgdata; `down -v` и volume prune запрещены для пользовательских данных.
`make clean` удаляет только web/dist; не путать с dev.sh reset.

## Экспериментальные подключения

Сохранённые рабочие режимы кода, **не официальное обещание поддержки Beta**:

```bash
./laterna.sh tunnel
TUNNEL_VIA=ssh ./laterna.sh tunnel
```

Первый требует cloudflared, аккаунт Cloudflare для quick tunnel не нужен; второй
использует ssh/localhost.run. PUBLIC_URL попадает в приглашения, вывод — в
server/tunnel.log. URL может меняться при перезапуске. При TLS/порт-7844 ошибке
проверьте доступность провайдера; SSH — существующая альтернатива. Региональные
блокировки/VPN/виртуальная LAN могут влиять на доступность; работоспособность
не гарантируется. Не выставляйте обычный HTTP-порт публично; нужны корректный
HTTPS-прокси, сессионные настройки и стойкие пароли. Меню/скрипты DOCS-00 не меняет.

## Backend

- Основные точки входа в `server/app` — `main.py` и `handlers.py` с доменными
  helpers. Развивать модульный монолит постепенно.
- Для путей DataHome и startup preflight читать [PB-05](PB05_DATAHOME.md).
  Для backup/restore — [PB-06](PB06_BACKUP.md). Для автоматических копий
  и retention — [PB-07 B](PB07_AUTOMATIC_BACKUP.md). Для предобновительного
  gate и upgrade — [PB-07 C](PB07_AUTOMATIC_BACKUP.md#pb-07-c--предобновительный-gate).
- Для миграций дополнительно сверять [решения Beta](BETA_DECISIONS.md#архитектурные-инварианты-и-порядок)
  с ограничениями [реализации gate](../server/app/pre_upgrade.py). При разрешённой миграции
  перед любым изменением данных соблюдать pre-upgrade gate. Windows upgrade
  запрещён до подтверждения контракта долговечной публикации.

## Frontend

- Композиция в `app` → `pages` / `widgets` / `features` → `entities` / `shared`.
  `systems/dnd5e` предоставляет projections и UI slots. Статические bindings находятся в `app`.
- Один плоский Zustand store с областями Session/Campaign/Gameplay/UI. UI использует
  `state/public`, `app/session` — ограниченный `state/bridge`.
  `entities`, `shared` и `systems` не импортируют store.
- PixiJS рисует сцену. Границу безопасности определяет сервер. Высокочастотные
  координаты и drag-preview остаются вне Zustand.

Для изменений границ или lifecycle см. [FSD](FSD_SYSTEM_BOUNDARIES.md)
и [матрицу состояния](STATE_LIFECYCLE.md).

## Все проверки

Используйте только изолированные временные DB/uploads/keys. Из корня:

```bash
server/.venv/bin/python -m pip install -r server/requirements.txt -r server/requirements-ci.txt
server/.venv/bin/python -m unittest discover -s scripts/tests -v
server/.venv/bin/python -m pytest server/tests -q -n 4 --dist loadfile
python3 scripts/check-doc-links.py
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build
PYTHON="$PWD/server/.venv/bin/python" node --test web/tests/srd-npc-adapter.contract.mjs
```

Для contract test задайте PYTHON абсолютным путём к venv, если запускаете из другого
cwd; fixtures обычных тестов не должны подключаться к пользовательскому серверу.
smoke_test.py меняет сущности, не направляйте его вручную на живую кампанию.

### Изолированные Chromium suites

Установите pinned Playwright Chromium и выполните из web `npm run test:browser`.
Фактические группы/testcase identities задаёт [inventory.json](../web/tests/browser/inventory.json),
а не исторические counts в отчётах. Группы: sheets, sheet-layout, tokens, scenes,
interaction, auth; HTTP UUID cases проверяются отдельной группой http-uuid в Full CI.
Fixtures создают собственные данные/порты и очищают процессы. Проверки/timeouts
не ослабляются; [CI gate](../scripts/ci_gate.py) проверяет SHA/run/attempt и инвентарь.
Подробнее — [CI/CD](CI_CD.md).

## Работа через PR и CI

[Публичные правила](../CONTRIBUTING.md#git-workflow) и [CI/CD](CI_CD.md) задают требования
к точному HEAD/base/test merge. Fast CI не разрешает merge. Неизвестные или
пропущенные обязательные jobs не равны SUCCESS. Независимое review и branch
protection сохраняются. Исторические evidence относятся только к своей ревизии.

## Обновление и сохранность данных

Реализованы DataHome/startup preflight/ownership, проверяемые manual/automatic и
pre-upgrade backups, Alembic lifecycle, offline activation и campaign context.
Перед upgrade следуйте [PB-08](PB08_ALEMBIC.md) и [offline activation](PB08C_OFFLINE_ACTIVATION.md).
Сохраняйте исходную Alpha, БД вместе с нужными журналами, uploads и GM keys;
проверяйте backup/restore до перехода. Не делайте автоматический fallback после
активации новой версии и не запускайте старый reader на новой схеме.

[Recovery runbook](PB07_RECOVERY_RUNBOOK.md), [backup CLI](PB06_BACKUP.md),
[платформенные гарантии](PB10_QUALIFICATION_EVIDENCE.md). Изменение runtime durability
требует соответствующей повторной qualification; документационная чистка сама
по себе не подтверждает новые FS/OS гарантии.

## Локальные необязательные инструменты

Локальные подсказки/config не входят в product build и не должны попадать в Git,
source snapshots или release artifacts. Публичные технические правила остаются в
[Технические правила](../CONTRIBUTING.md#контракты-и-безопасность), [web](DEVELOPMENT.md#frontend) и [server](DEVELOPMENT.md#backend).
