# PB-09A. Границы FastAPI backend

[PB-09 / #50](https://github.com/LunierVeil/Laterna-VTT/issues/50) · Срез master
`04e0780f7c473b213b98dc6506e4c4236421e63b`

## Исходные зависимости и ответственность PB-09A

| Граница | Точки входа и зависимости | Ответственность |
| --- | --- | --- |
| Auth | REST в `main.py` → `auth.py`, `roles.py`, `ratelimit.py`, запросы к `User` и `Invite` | `auth` хранит правила паролей, аккаунтов и приглашений. `roles` определяет `Actor` и читает ключ ГМ. `ratelimit` реализует счётчики, а `main` владеет их экземплярами, определением адреса клиента и HTTP-ответами. |
| Session | `main.session_actor` → `auth` → `sessions.py` для legacy, либо `recipient_projection.recipient` при экспериментальной видимости | `sessions` работает с переданной SQLAlchemy-сессией, хеширует токен и собирает `Actor`. HTTP-адаптер выставляет и удаляет cookie, logout закрывает сокеты этого входа. Legacy-проверка удаляет и коммитит просроченную сессию. Экспериментальная проверка читает свежие строки и отклоняет её без записи. |
| Campaign lookup | `auth`, `recipient_projection` → `campaign_lookup.py` → ORM. `main.get_campaign` по-прежнему обращается к ORM напрямую. | Поиск аккаунта ограничен ID кампании и точным именем. Запрос получателя выбирает первичную кампанию по `created_at, id` через некоррелированный подзапрос. `get_campaign` использует ту же сортировку только при экспериментальном флаге, в legacy сохраняет `LIMIT 1` без сортировки и поднимает `NoResultFound`, если кампаний нет. |
| Scene commands | `main.handle_raw` / `handle_campaign` → реестры `handlers.py` → модели, геометрия, FoW, кости и листы | Хендлеры применяют правила и проверяют права ГМ и владельцев. Диспетчер держит lock, управляет commit/rollback, `seq`, `cmd_id`, обработкой ошибок и публикацией после commit. Preview и ping живут вне `seq` и обработки обычной записи. |
| WebSocket transport | `main.scene_socket` → `hub.py` и `protocol.py` | `main` проверяет Origin/cookie, собирает snapshot и campaign view, отправляет их до join под lock сцены, ведёт receive/heartbeat и disconnect. `hub` держит комнаты и сериализацию операций через предоставляемые им locks. `protocol` задаёт входную команду и конструкторы исходящих сообщений. |
| Application lifecycle | `main.lifespan` → storage lock/preflight, `db.py`, `roles.py`, backup workers, preview expiry | Порядок допуска к хранилищу, ранний отказ, начальная сцена, ключ ГМ, фоновые задачи и остановка. Правки в этой области ведёт PB-08. |
| Persistence | `db.py` и `models.py` → `config.py`; прикладные операции получают `AsyncSession` | Engine, фабрика и выдача сессий, ORM и схема. Транзакции принадлежат текущим вызывающим участкам, включая существующие исключения вроде очистки истёкшей legacy-сессии. |
| Recipient projection | `main` и `media_access.py` → `recipient_projection.py` → ORM, видимость и FoW | Перепроверяет сессию, роль и принадлежность к первичной кампании, при необходимости ограничивает сцену. `main` собирает DTO и фильтрует отправку. `media_access` применяет тот же контекст к ссылкам на загрузки и сохраняет fail-closed с прежними статусами и заголовками. Hub вызывает установленную приложением проверку и не импортирует БД. |

## Независимая часть PB-09A

`auth` сохраняет существующие имена для вызовов из REST, WS, обработчиков и тестов.
`sessions` реализует операции над токеном и сессией. `campaign_lookup` реализует
поиск пользователя в переданной кампании и строит существующий подзапрос выбора
первичной кампании для свежей проверки получателя. Новые модули принимают контекст
от вызывающей стороны и зависят от существующих ORM-моделей, а сессии также от
`Actor`. Они не импортируют `main`, не открывают собственные транзакции или
соединения и не создают новое разделяемое состояние. Очистка истёкшей legacy-сессии
сохраняет собственный commit.

Экспериментальная ветка сохраняет один SELECT для проверки получателя, чтение
скалярных колонок в обход ORM identity map, блокировку отмены и опциональный
фильтр сцены. Characterization tests фиксируют область поиска и сортировку,
срок сессии и очистку записи, REST cookie и logout, WS 4401, сессию второго
входа и повторный snapshot. Существующие тесты команд и проекции покрывают
`seq`, `cmd_id`, права ГМ и игроков, видимость и `dnd5e`/`mob`.

## Согласованный план интеграции после PB-08

1. После завершения работы с `main.py` сверить мастер с итоговым PB-08 и проверить
   совместимость `Campaign`, `User`, `AuthSession` и вызывающего
   `AsyncSession`. Возможные точки пересечения составляют импорты моделей,
   фабрика DB-сессий и wiring приложения. PB-09A сохраняет производственный
   `main.py` целиком, включая lifespan и startup.
2. Перенести тело `main.get_campaign` в `campaign_lookup` и оставить имя
   `main.get_campaign` как совместимую точку импорта. Свести экспериментальную
   сортировку к одному правилу, сохранив legacy-запрос и `scalar_one()`,
   а также некоррелированный scalar subquery в проверке получателя. Рассматривать
   `campaign_users` как чтение, а `campaign_view` и публикацию как проекцию
   и orchestration.
3. Следующим отдельно проверяемым diff выделить HTTP-адаптер auth/session.
   Сохранить зависимости FastAPI, scopes транзакций и блокировок и порядок
   revoke → commit → уведомление/закрытие сокетов. Интеграцию с `hub` передавать
   через границу приложения, не импортировать `main` из адаптера.
4. Затем выделять команды сцены по связным группам, сохраняя реестры и
   `CommandError`. По отдельности проверить перенос диспетчера и транспортного
   wiring, включая lock → commit → publish, порядок snapshot → campaign → join,
   ошибки, reconnect и раздельные DTO. После каждого переноса прогонять
   characterization, затронутые REST/WS/media и весь backend.
5. Многокампанийный контекст остаётся отдельной работой PB-10. Хранилище и
   lifespan принадлежат PB-08, а переход к новому AccessPolicy и другие
   продуктовые изменения требуют своих задач.

## Завершение PB-09

Основание реализации — master `1ca9489c92699c92bc895c2527ea9ab96b12826a`
после завершения PB-08. Состояние — AS-IS / принято независимым review
HEAD `f68551dc38ecb29413f561d529a6c09b2271b3d4` и слито в
[PR #105](https://github.com/LunierVeil/Laterna-VTT/pull/105).
Merge SHA — `ba0209501a75445aec930d8a7792be97eccd0799`.
[Ready Full CI](https://github.com/LunierVeil/Laterna-VTT/actions/runs/46531443716)
проверил test merge `bd4449632f318e83bcdc7b8e3ae8216960a57090`.
[Post-merge Full CI](https://github.com/LunierVeil/Laterna-VTT/actions/runs/46532621226)
прошёл на указанном merge SHA master, включая CI required и семь групп Chromium.
Исторический срез PB-09A и исходный порядок интеграции выше сохранены.

| Граница | Реализация | Владение операциями |
| --- | --- | --- |
| Campaign lookup | `campaign_lookup.get_campaign`, совместимый импорт `main.get_campaign` | Legacy сохраняет `LIMIT 1` без сортировки и `scalar_one()`. Experimental использует общий порядок `created_at, id`, подзапрос получателя остаётся некоррелированным. |
| Auth/session HTTP | `auth_http.create_auth_router`, существующие `auth`, `sessions`, `roles`, `ratelimit` | Один набор limiter-экземпляров, те же Pydantic-модели, cookie и HTTP-ошибки. Router получает hub и callbacks публикации/закрытия от приложения. |
| Объекты сцены | `scene_objects` | Токены, стены, двери и настройки сцены, включая существующие права, видимость и HP экземпляров mob. |
| Каталог сцен | `scene_catalog` | Папки, порядок, создание, переименование, активация и удаление сцен в текущей единственной кампании. |
| Бой и туман | `scene_combat`, `scene_fog` | Прежние операции инициативы и тумана. История undo остаётся единственным существующим словарём процесса. |
| Общие проверки команд | `command_support` | Перенесённые валидаторы, единый `CommandError`, метки видимости и helpers NPC. |
| Диспетчер | `command_dispatch.create_command_dispatcher` | Сохранённые тела `handle_raw` и `handle_campaign` управляют авторизацией, locks, commit/rollback, seq и публикацией. |
| Wiring и проекции | `main` | Регистрация router, передача callbacks, WS handshake, snapshot → campaign → join, DTO и публикация получателям. |

`handlers.HANDLERS`, `CAMPAIGN_HANDLERS` и `EPHEMERAL` сохраняют все ключи
и имена обработчиков. Перенесённые функции и `CommandError` доступны через
прежний модуль. `main.session_actor`, `require_actor`, `client_ip` и limiter
экземпляры сохраняют совместимые импорты. Тестовые подмены конфигурации и limiter
теперь выполняются у владельца `auth_http`. Их assertions сохранены.

Прикладные операции используют переданную `AsyncSession` и возвращают прежние
имена событий и payload. Router сохраняет порядок revoke → commit →
уведомление/закрытие сокетов. Диспетчер сохраняет lock → commit → publish,
`seq/cmd_id/base_seq`, ошибки, preview вне seq и reconnect.
Callbacks связывают существующие функции приложения без импорта `main`
из выделенных модулей. Новое разделяемое состояние отсутствует.

### Проверки критериев Issue #50

| Критерий | Подтверждение |
| --- | --- |
| Исходное поведение master | До переноса полный backend дал 1123 passed, 2 skipped. |
| OpenAPI, REST/WS маршруты и реестры команд | `test_backend_contracts.py` фиксирует fingerprints исходного master. При включённом FastAPI router сравниваются эффективные маршруты с тем же ожидаемым fingerprint. |
| Campaign lookup и legacy/experimental sessions | `test_auth_session_boundary.py`, `test_backend_contracts.py` — 7 passed после первого переноса. |
| Cookie, роли, rate limiting, logout/revoke | Те же characterization и `test_handlers.py` — 70 passed после HTTP-переноса. |
| Команды сцен, D&D 5e/mob, стены, бой, FoW | `test_handlers.py`, `test_pb00_baseline.py`, `test_scene_sight.py`, реестры — 116 passed после переноса прикладных команд. |
| WS/media, projection, reconnect, отзыв и commit/publish | `test_handlers.py`, `test_auth_session_boundary.py`, `test_gameplay_projection.py`, `test_pb02_projection.py`, `test_drag_preview.py`, реестры — 121 passed после переноса диспетчера. |
| Полная регрессия | `python -m pytest server/tests -q -n 4 --dist loadfile` — 1126 passed, 2 skipped. |
| Служебные проверки | `python -m unittest discover -s scripts/tests` — 58 passed. |

Ожидаемые fingerprints OpenAPI и реестров получены до переноса на исходном master.
Структурное сравнение AST подтвердило сохранение 82 тел handlers/helpers,
обоих диспетчеров, шести auth endpoints, lifespan, seed и WS entrypoint.
Для перенесённых внутрь router endpoints учитывались только изменение
декоратора регистрации и отступ docstring.

Схема, Alembic, DataHome, backup/restore, PB-08C и игровые persisted-контракты
сохраняют реализацию исходного master. Проверки PB-08 входят в полный backend.
Повтор VM-квалификации для этой data-neutral задачи не требуется.
PB-10 и новые правила доступа ожидают отдельных заданий.
