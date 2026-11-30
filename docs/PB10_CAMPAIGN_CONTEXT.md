# PB-10 — сохранённые кампании и доверенный контекст

**DRAFT для независимого scope review.** Реализация PB-10 и миграция данных
ожидают согласования этого проекта и решений владельца в разделе 12.
[Issue #51](https://github.com/LunierVeil/Laterna-VTT/issues/51) ·
[PB-11 / #52](https://github.com/LunierVeil/Laterna-VTT/issues/52) ·
[PB-12 / #53](https://github.com/LunierVeil/Laterna-VTT/issues/53).

Основание аудита — master `ba0209501a75445aec930d8a7792be97eccd0799` после слияния
[PB-09 / PR #105](https://github.com/LunierVeil/Laterna-VTT/pull/105).
Проверенный production HEAD PB-09 — `f68551dc38ecb29413f561d529a6c09b2271b3d4`.
Ссылки на код ниже относятся к этому дереву. AS-IS отделён от предложений
DRAFT и решений OPEN. Критерии будущих тестов обозначены как плановые.

## 1. Подтверждённое состояние и источники

[ROADMAP](ROADMAP.md), [LTR-DEC-001 и G1](BETA_DECISIONS.md),
[границы PB-09](PB09A_BACKEND_MODULARITY.md),
[PB-05 DataHome](PB05_DATAHOME.md), [PB-06 backup/restore](PB06_BACKUP.md),
[PB-07 snapshot/gates](PB07_AUTOMATIC_BACKUP.md), [PB-08A/B](PB08_ALEMBIC.md),
[PB-08C и Windows PERSIST](PB08C_OFFLINE_ACTIVATION.md) и
[квалификация PB-08](PB08C_QUALIFICATION_EVIDENCE.md) задают действующие гарантии.
Исторические закрытые Windows gates в ранних разделах PB-08A/B читаются
с актуальным контрактом PB-08C.

APPROVED владельцем — один DataHome, одна SQLite, несколько сохранённых
кампаний одного мастера и одна активная игровая партия на экземпляр.
Сервер определяет кампанию, пользователя и роль.
Membership, управление неактивными кампаниями и точный lifecycle остаются OPEN.

AS-IS в [models.py](../server/app/models.py):

- Campaign содержит active_scene_id, а Scene, SceneFolder, User, Character,
  Invite и Message содержат campaign_id. Token и Wall связаны через scene_id.
- User является аккаунтом внутри одной кампании. Уникальна пара
  campaign_id/name. AuthSession ссылается на User, хранит хеш токена и срок.
  Отдельных глобальных аккаунтов, membership-таблицы и instance-owner роли нет.
- active_scene_id не имеет FK. Существующие FK owner_id, character_id и folder_id
  не доказывают совпадение кампаний. JSON боя хранит ссылки на токены.
- [campaign_lookup](../server/app/campaign_lookup.py) выбирает первую кампанию.
  Legacy использует LIMIT 1 без сортировки, experimental — created_at/id.
  Сохранённого указателя активной кампании экземпляра нет.
- Внешние REST и WS передают actor из cookie. Legacy Actor не содержит кампанию.
  Experimental recipient возвращает Actor, campaign_id и active_scene_id
  после свежего JOIN, ограниченного первичной кампанией.
- Публичного create/list/select для сохранённых кампаний нет.
  Текущий клиент хранит activeSceneId, а не серверный CampaignContext.
- Известная Beta-ревизия — 0001_alpha_baseline. Классификатор сверяет точный
  каталог; обычный startup не выполняет новые Alembic revisions.

## 2. Аудит путей и архитектурные риски

Модель доступа — недоверенный HTTP/WS-клиент, в том числе вошедший игрок или GM.
Идентификатор из URL/payload выбирает объект, но не выдаёт полномочия.
Рабочая SQLite и ключи принадлежат оператору экземпляра по прежнему PB-08.

В таблице «риск» обозначает условие, требующее изменения до предоставления
многокампанийного API. Подтверждённые динамические наблюдения выделены отдельно.
Наличие db.get() само по себе не объявляется уязвимостью.

| Путь и источник контекста AS-IS | Проверка и риск при нескольких кампаниях | Изменение PB-10 |
| --- | --- | --- |
| [campaign_lookup](../server/app/campaign_lookup.py), get_campaign и experimental_primary_campaign_id | Первичная строка вместо серверного выбора; два режима выбирают её по разным правилам | Читать singleton active_campaign_id, общий resolver для обоих режимов |
| [sessions](../server/app/sessions.py), session_user/actor_of | Сессия → User, срок и роль; legacy не сверяет активную кампанию | Свежий JOIN session/user/active state, membership до создания игрового контекста |
| [auth_http](../server/app/auth_http.py), login/gm_login | Имя ищется в текущем get_campaign; ключ ГМ даёт вход в GM этой кампании | Явно определить игровой login и полномочие instance management, сохранять rate limiting и cookie |
| auth_http invite_info/invite_accept; [auth](../server/app/auth.py), find_invite/accept_invite | Accept проверяет invite.campaign_id, info работает по bearer-токену, reset читает User по ID | Контекст приглашения проверять отдельно, сверять кампанию reset target; поведение неактивной ссылки OPEN |
| [main](../server/app/main.py), GET campaign/scenes/characters | Выборка фильтруется первичной кампанией; legacy Actor может происходить из другой | Resolver до SQL; списки ограничивать ctx.campaign_id и ролью |
| main get_scene, can_see, _materialize_snapshot | can_see пропускает любого GM, материализация ищет Scene.id; legacy зависит от singleton | Сначала Scene.id AND campaign_id=ctx, затем правила видимости |
| main scene_preview | Уже проверяет scene.campaign_id == get_campaign.id; это полезный локальный guard | Сохранить 404 и private cache, заменить первичную кампанию на ctx |
| main scene_socket/send_initial | Cookie, Origin, snapshot → campaign → join, lock по scene_id | Сохранить порядок; привязать соединение к серверным campaign/generation и перепроверять перед join |
| [command_dispatch](../server/app/command_dispatch.py), handle_campaign | Один lock "campaign", первичный Campaign, actor из соединения | Свежий ctx после lifecycle admission и до handler; передавать ctx явно |
| command_dispatch handle_raw, ping и scene.visuals | Scene по ID, experimental recipient; legacy полагается на handshake и actor | Guard active generation + membership для каждого пути, включая ephemeral и временный свет |
| [command_support](../server/app/command_support.py), _campaign_user/_linked_character/_campaign_scene | Уже проверяют campaign_id перед использованием owner/character/scene | Сохранить сравнения с ctx, исключить неявный выбор кампании |
| [scene_objects](../server/app/scene_objects.py), token/wall mutations | Token/Wall сверяются с scene.id; linked Character/owner проверяются частично через helpers | Авторизовать саму Scene по ctx и сохранять дочерние guards |
| [scene_catalog](../server/app/scene_catalog.py), folder/move/activate/delete | Проверки принадлежности SceneFolder/Scene к переданной Campaign уже есть | Передавать только Campaign из доверенного ctx, выборка siblings только в ней |
| [handlers](../server/app/handlers.py), _own_character и character operations | Лист проверяется по campaign_id и владельцу; массовый detach Token по character_id | Сохранить guards; обновления ссылок ограничить join к сценам ctx, проверять повреждённые связи |
| handlers player_delete/invite_* | Игрок/Invite проверяются по Campaign; перенос ownership Token/Wall/Character идёт по owner_id глобально | Scope массовых UPDATE/DELETE, отдельно lifetime сессии и membership; не переносить чужой объект через повреждённую ссылку |
| [scene_combat](../server/app/scene_combat.py), _refresh_entries/_entry_token_owner | Создание участника проверяет сцену, чтение существующей JSON-ссылки делает db.get(Token) | Валидировать принадлежность токена текущей сцене и ctx также при refresh/owner checks |
| [recipient_projection](../server/app/recipient_projection.py) | Свежий JOIN и fail-closed, но primary subquery и experimental flag | Обязательная campaign isolation в обоих режимах; LOS остаётся отдельным экспериментальным вычислением |
| [gameplay_visibility](../server/app/gameplay_visibility.py), capture_scene | Выборка Scene/Token/Wall по scene ID; Character дополнительно сверяется по campaign, caller владеет ACL | Передавать/проверять ctx на внешней границе; контекст и generation сопровождать отложенный результат |
| [scene_sight](../server/app/scene_sight.py) | Scene+Wall snapshot по scene_id, чистая геометрия без ACL и глобального cache | Авторизованный caller; результат геометрии не заменяет проверку ctx |
| [media_access](../server/app/media_access.py), RecipientUploads | Legacy выдаёт обычный StaticFiles; experimental требует recipient/reference либо pending grant | Campaign media guard обязателен в обоих режимах до открытия multicampaign API |
| media_access allowed_upload/attachment_allowed | Reference-проверки учитывают campaign, исходные scans глобальны; previous target читается по ID | Scope SQL до LIMIT и JSON scan, проверка target через ctx; private/no-store/Vary, отрицательный 404 |
| [main](../server/app/main.py), upload; media_access _pending | Экспериментальный pending grant привязан к actor/session/campaign/TTL; legacy grant не создаётся | Scoped pending grant для обоих режимов, generation либо очистка старых grants при смене |
| [hub](../server/app/hub.py), users/connections/broadcast_all | Комнаты по scene UUID, presence/fanout глобальны, send guard включён логикой experimental | Связать комнаты/соединения с ctx; обязательный guard перед send, фильтровать campaign-wide fanout и presence |
| [drag_preview](../server/app/drag_preview.py) | Stream содержит actor/scene и base_seq, epoch по scene; некоторые проверки после await уже есть | Добавить campaign generation к admission/delivery, очистить старые streams/readers при переключении |
| [scene_fog](../server/app/scene_fog.py), visual_lighting, hub published_* | FoW сохранён в Scene; undo и временный свет/выданные DTO в памяти по scene/socket | Сохранять FoW данных каждой сцены; transient state не выдавать без ctx; правила сохранения временного света OPEN |
| [schema_catalog](../server/app/schema_catalog.py), storage_preflight | Ровно известный каталог; has_active_campaign_scene ищет любую подходящую пару | Новые каталоги по ревизиям, ровно один instance-state и сцена именно выбранной кампании |
| [backup_control](../server/app/backup_control.py) | Локальные запросы оператора через защищённый control directory, весь DataHome | Сохранить локальный owner boundary; будущий HTTP backup не выдаёт весь instance любому GM-local |
| [instance_backup](../server/app/instance_backup.py), instance_restore/automatic_backup | Снимок всей SQLite плюс immutable uploads/ключ, ограничения catalog/manifest | Проверять все кампании и active pointer в одном снимке, поддержать согласованные версии каталога/restore |
| [offline_cutover](../server/app/offline_cutover.py), alpha_upgrade/schema_migrations | Recovery/rebind распознают известный CURRENT, foundation только initial revision | Добавить версию PB-10 в существующий gate и recovery, использовать прежние копирование/verify/activation гарантии |
| [SceneSocket](../web/src/shared/api/scene-socket.ts) и [useSceneConnection](../web/src/app/session/useSceneConnection.ts) | URL содержит только scene_id; повтор через snapshot; нет campaign generation; буфер опирается на sessionEpoch | Пересоздавать transport и буферы при изменении серверного ctx, отклонять старые ответы |
| [useCampaignScene](../web/src/app/session/useCampaignScene.ts), state session/campaign | /api/campaign + /characters; lanterna.gmScene глобален, beginScene сохраняет campaign context | Серверный bootstrap ctx, локальный выбор сцены по campaign ID, атомарный reset при смене кампании даже при прежнем user ID |

### Проверенные условные сценарии

На принятом production HEAD PB-09 выполнен временный TestClient-стенд.
Он использовал только tests.conftest TemporaryDirectory, синтетические кампании
A/B/C и сессии, без пользовательского DataHome. A получила более ранний created_at.
Были созданы GM-A, GM-B и Scene B с именем PRIVATE-B.

| Сценарий | Legacy | Experimental |
| --- | --- | --- |
| Сессия GM-B → GET /api/campaign | 200, roster первичной A содержит GM-A | 401 |
| Сессия GM-A → GET /api/scenes/UUID-B | 200, PRIVATE-B | 404 |
| Сессия GM-A → WS /ws/scene/UUID-B | snapshot PRIVATE-B | campaign redirect, close 4000, без snapshot B |
| Та же WS после snapshot/campaign/presence → scene.update width=777 | scene.updated, новая DB-сессия прочитала B.width=777 | До обработчика команды соединение не допущено |
| Сессия GM-A → preview UUID-B с настоящим PNG background B | 404 | 404 |
| Без cookie → GET background B по /uploads/*.png | 200 | 404 |
| Без cookie → GET существующего unlinked uploads/*.png | 200 | 404 |

Для preview создан настоящий локальный PNG и ссылка на него в Scene B.
Отказ preview тем самым проверен отдельно от наличия background.
Отдельные GET исходного изображения и unlinked файла подтверждают
различие legacy/experimental media. Статический код preview guard также проверен.

Предпосылка первых четырёх строк — несколько Campaign в одной синтетической БД,
чего текущий публичный API не создаёт. Это воспроизводимый блокер безопасного
введения PB-10 поверх legacy. Эксплуатируемость из поддерживаемого singleton
экземпляра без этой предпосылки данным аудитом не заявляется.
Стандартные дочерние checks Token/Wall/Character не заменяют авторизацию
родительской сцены и membership самого Actor.

Отдельно остаются плановыми проверки гонок switch/fanout и повреждённых FK/JSON.
Публичного switch пока нет; подтверждённая эксплуатация этих гонок не заявляется.

## 3. Предлагаемая модель данных

Следующие решения DRAFT. Рекомендуется минимальный вариант M1 из раздела 12.

| Сущность | Предложение |
| --- | --- |
| Campaign | Сохранить UUID, имя, created_at и active_scene_id каждой кампании. Создание новой кампании вместе с первой сценой — одна транзакция. |
| InstanceState | Одна строка id=1 с CHECK id=1, active_campaign_id NOT NULL FK campaigns.id и generation >= 0. Одно место истины для активной кампании. |
| User | M1 сохраняет campaign_id, пароль, is_gm и уникальность campaign_id/name. Membership пока равен принадлежности аккаунта кампании. |
| AuthSession | Сохранить токены и связь с User. Игровой ctx выводится свежим JOIN, отдельный клиентский campaign_id в cookie не является полномочием. Конкретное представление instance-management полномочий OPEN. |
| Scene/Folder/Character/Invite/Message | Сохранить campaign_id и UUID. Область внешнего чтения/изменения всегда ограничена ctx. |
| Token/Wall | Сохранить связь через Scene. Внешние запросы выполняют join/проверку parent campaign; owner/character/folder/JSON ссылки дополнительно проверяются. |

В M1 User.campaign_id не меняется при select. Для новой кампании создаётся
отдельный аккаунт только по согласованному правилу назначения GM/игроков.
Сессии A сохраняют принадлежность A; выбор B не превращает их в сессии B.
Перенос существующего аккаунта между кампаниями не является операцией select.

Единственная строка InstanceState обеспечивает at-most-one, а startup проверяет
exactly-one и валидность active FK. Пустой DataHome создаёт Campaign, Scene,
InstanceState и ревизию атомарно под существующим storage ownership.
Существующий DataHome проходит отдельную миграцию.

Generation увеличивается при каждой успешной смене A→B и B→A. Он не равен
scene.seq, client sessionEpoch или PB-08 activation ID. PB-08 выбирает DataHome;
его activation.json не становится источником campaign context.
Название новой Alembic revision и точный DDL уточняются после scope review.

## 4. Доверенный серверный CampaignContext

Рекомендуется небольшой неизменяемый объект с actor, campaign_id и generation.
Он строится сервером из действующей сессии, User/membership и InstanceState
в согласованной DB-сессии, затем проверяется на admission операции.
Он не десериализуется из команды клиента и не живёт как глобальная переменная
с выбранным последним пользователем.

- Для игрового контекста User.campaign_id должен совпадать с active_campaign_id.
  is_gm учитывается только внутри этой принадлежности.
- Selector UUID в URL или payload после parsing обязан пройти lookup под ctx.
  Переданное user_id или is_gm не меняет principal.
- WS получает серверную binding actor/session/campaign/generation на handshake.
  Перед каждой командой и отправкой проверяется её актуальность.
- REST разрешает объект через id AND campaign_id, либо через Scene join для
  Token/Wall. Чужой и отсутствующий объект имеют одинаковый отказ.
- Существующий db.get() с проверкой campaign/parent до выдачи и изменения
  может сохраняться. Сам факт PK lookup не требует нового repository-слоя.
  Обязательны trusted ctx и отсутствие наблюдаемого использования до guard.
- После await/LOS/worker result или ожидания lock полномочие перепроверяется.
  Результат, захваченный до смены generation, не выдаётся новому контексту.
- Instance management использует отдельно проверенное полномочие.
  Actor.is_gm кампании сам по себе не выдаёт доступ к остальным кампаниям.

Порядок схемы ctx → SQL → object permissions обязателен и для legacy-режима.
EXPERIMENTAL_VISIBILITY продолжает управлять LOS, но не изоляцией кампаний.
Полная политика материалов G2 относится к PB-12.

## 5. Границы модулей

Рекомендуется переиспользовать campaign_lookup, auth/sessions/auth_http,
command_dispatch, существующие scene modules и hub.

- campaign_lookup получает запрос active state и scoped object lookups.
- Узкий campaign_context строит ctx и проверяет принадлежность.
  Это прикладной resolver, универсальный язык политик ему не нужен.
- Campaign service/router содержит create/list/select и одну транзакцию операции.
  HTTP связывается с resolver через существующую FastAPI dependency.
- command_dispatch получает ctx до handler; handlers сохраняют CommandError,
  переданную DB-сессию и commit у диспетчера.
- main сохраняет composition root, WS bootstrap и lifecycle binding.
- recipient_projection/media_access используют тот же campaign resolver.
  LOS, геометрия и рендер не принимают решений о membership.
- Persisted singleton state и существующий in-process coordinator обслуживают
  один worker. DataHome storage locks и installation lease остаются на lifespan.

## 6. Проект REST и WS контрактов

Это DRAFT контракты после согласования owner/membership модели.

| Вход | Полномочие и поведение |
| --- | --- |
| GET /api/campaigns | Только подтверждённое управление экземпляром либо собственные memberships после выбора модели. Имена чужих/неактивных кампаний игрокам не перечисляются. |
| POST /api/campaigns | Instance-management principal; имя валидируется, новый UUID выдаёт сервер. Начальная сцена и назначение GM создаются в одной транзакции. Активная партия от create не меняется. |
| POST /api/campaigns/{id}/select | Доверенное полномочие, проверка target и текущей generation, затем согласованный fence из раздела 11. Повтор выбора уже активной кампании идемпотентен. |
| GET /api/campaign | Существующий игровой endpoint, campaign_id и generation добавляются в ответ из серверного ctx. |
| GET /api/me | Существующие поля пользователя; bootstrap получает ctx отдельными согласованными полями. Login scopes и управление неактивной кампанией OPEN. |
| Игровые REST endpoints | Cookie → ctx → scoped lookup, 401 для недействительной игровой сессии и 404 для недоступного объекта. |
| WS /ws/scene/{scene_id} | Адрес может сохраняться. Сервер bind к ctx; snapshot/campaign содержат campaign_id и generation как метаданные. |

Origin, cookie attributes, ограничения login/invite и отзыв сессии сохраняются.
Параметры campaign_id/user_id/role, неожиданные в старом контракте, не
переопределяют ctx. Selector передаёт намерение, но не полномочие.
Неверная generation означает stale context и отказ, а не автоматическую смену.
Для busy/stale select предлагается 409 с безопасным сообщением без чужих имён.

Envelope команд, seq сцены и cmd_id сохраняются. Существующий base_seq
используется в drag preview; generation добавляет независимую границу.
Snapshot → campaign → join и проверка членства сохраняют порядок.
Ни одно игровое соединение не переносится на новую кампанию автоматически.

## 7. План миграции и сохранности

AS-IS фундамент знает точный Alpha-каталог и 0001_alpha_baseline.
initialize_empty_database/stamp_alpha_staging обслуживают только начальную ревизию.
Перед PB-10 требуется расширить поддерживаемые каталоги и переходы согласованно
с startup, backup/restore, pre-upgrade и recovery. Просто добавить таблицу
через create_all либо запустить Alembic над рабочей SQLite недостаточно.

1. Под прежними storage locks проверить известную исходную ревизию/каталог,
   integrity/FK, ссылки scene→campaign и owner/character/folder, место и sidecars.
   Непонятные связи сохранить для диагностики, не перепривязывать молча.
2. Получить проверенный instance backup с restore-доказательством.
   Сохранить исходный Alpha и прежние backup/receipt/fences.
3. Рекомендуется явный переход 0001→новая revision на остановленной частной
   копии. Alpha сначала проходит принятый PB-08 путь к 0001 с сохранением
   оригинала, затем тот же переход Beta. Новая revision расширяет известный
   граф, immutable 0001 сохраняется. Source/target catalog и revision фиксируются.
   Сегодня run_pre_upgrade содержит Alpha SOURCE_REVISION/catalog, его fence
   остаётся после apply. Alpha prepare проверяет исторические entrypoints,
   recovery/rebind требуют известный CURRENT и проверенные digest/backup.
   Эти операции не являются готовым upgrade произвольной Beta.
   В PB-10 требуется узкая поддержка конкретного перехода 0001→новая revision
   в существующих receipt/fence/activation/recovery проверках. Переиспользуются
   locks, snapshot, private staging, проверка identity и единственная запись
   активации. Сравнение сохранённых таблиц и UUID до/после дополняет новый
   ожидаемый каталог/InstanceState; старые проверки same-revision recovery
   сохраняются. Новый независимый источник разрешения активации не вводится.
4. Для единственной исходной Campaign сохранить её UUID и все связанные UUID,
   User/is_gm/password hashes, session/invite hashes, active_scene_id, seq,
   dnd5e/mob JSON, instance HP, media и ключ ГМ. Записать InstanceState
   с этой кампанией и начальной generation в одной транзакции с revision.
5. Если исходных Campaign несколько, legacy LIMIT 1 не определяет стабильное
   пользовательское намерение. Остановить автоматический выбор и потребовать
   явного offline выбора владельца с отображением только ему. Нулевой или
   повреждённый каталог не превращать в пустой стол.
6. Проверить destination catalog, foreign keys, exactly-one active state и
   соответствие active_scene_id кампании. Повторно проверить восстановление
   копии и startup, затем явная активация по PB-08.
7. При сбое, повторе или unknown/newer revision действуют прежние HOLD и
   recovery. Восстанавливается тот же проверенный DataHome/state, без fallback
   к устаревшей Alpha и без destructive downgrade.

До runtime подтвердить работу принятого PERSIST + EXTRA на новой ревизии,
сохранить cold/hot journal preflight и recovery. Точная совместимость
добавленной revision с receipt/recovery catalog входит в PB-10, новая
архитектура cutover ему не требуется.

Instance backup по-прежнему содержит все кампании, singleton active state,
общие immutable media и ключи. Online SQLite snapshot атомарно захватывает
active pointer и generation вместе с данными. Restore всей инсталляции
восстанавливает тот же выбор кампании. Старый backup сначала проверяется
по своему известному каталогу, затем проходит утверждённый переход на копии.
Экспорт одной кампании и перенос её между экземплярами остаются отдельными задачами.

## 8. План реализации после scope review

| Итерация | Состав и проверяемый выход |
| --- | --- |
| I | Согласовать OPEN-решения M1/M2, instance management и fence. Зафиксировать переход существующего DataHome. |
| II | Новая revision, поддерживаемые каталоги, singleton active state, resolver и миграционные fixtures A/B/C. Новые внешние multicampaign endpoints пока не публикуются. |
| III | Scoped SQL во всех REST/WS/scene/campaign/media путях и обязательные guards обоих режимов. Проверить чужие UUID, сессии, ссылки и отрицательные ответы. |
| IV | Create/list/select, выбранная GM/membership модель и минимальный fence. Подключить frontend bootstrap/reset, восстановление после restart. |
| V | Полная матрица security/migration/backup/WS и существующие dnd5e/mob/seq тесты; независимая приёмка точного HEAD. |

Это связанные итерации, а не требование пяти PR или пяти ревью.
PB-10 считается готовым только после совместного безопасного подключения
контекста и доступных пользователям операций.

## 9. Критерии Issue #51

| Критерий Issue | Предлагаемая приёмка | Состояние |
| --- | --- | --- |
| Create/list/select A, B, C | Создать три кампании, перечитать после restart, выбирать каждую с единственным active pointer | План |
| Принадлежность GM/players | Чужая local account/session не получает роль GM выбранной кампании; права owner-management согласованы отдельно | OPEN M1/M2 |
| SQL isolation | Все пути таблицы аудита проходят ctx и scoped lookup, включая joins, bulk updates и JSON refs | План |
| Не доверять ID запроса | Forged campaign/user/role и чужой UUID отвергаются без данных и изменения БД | План |
| Одна активная партия | Сериализованный select, concurrent select/retry, рестарт и backup дают единственную валидную active state | План |
| Server-bound context | REST dependency и WS binding выводят ctx из серверной сессии/состояния и проверяют generation | План |
| Зависимости PB-08/PB-09 | Миграция/restore с прежними gates, модульные границы PB-09 сохранены | PB-08/PB-09 приняты; новая совместимость плановая |

## 10. Матрица тестов

Все PB10-T тесты ниже запланированы. Имена групп задают трассировку требований,
а не номера новых PB. Негативные/security проверки отмечены NEG.

| ID | Вид | Сценарий | Обязательный исход |
| --- | --- | --- | --- |
| T01 | Функция | Create A/B/C, Unicode/пустое/слишком длинное имя, ошибка до commit | Серверные разные UUID, валидные начальные сцены, корректная валидация; нет частично созданной кампании |
| T02 | Функция | List как instance owner, GM-local и player | Только явно разрешённый список, без чужих названий |
| T03 | Функция | Select A→B→C и повтор select C | Единственный active pointer, generation меняется только при реальном переключении |
| T04 | NEG | Два concurrent select со старой generation | Одно согласованное решение, второму stale/busy; без смешения кампаний |
| T05 | NEG | Forged campaign_id/user_id/is_gm в query, body и WS payload | Контекст не изменён, обход права отклонён |
| T06 | NEG | Прямые GET сцены/preview/character/media B с сессией A | Одинаковый 404 для отсутствующего/чужого объекта, private/no-store и отсутствие содержимого B |
| T07 | NEG | Session User B при active A, expired/revoked/removed User | Отказ до SQL выдачи и mutation; новый scope роли не наследуется |
| T08 | NEG | Token/Wall B по UUID, ссылка на Character/owner/folder другой кампании | Отказ, прежние UUID/data/seq сохранены |
| T09 | NEG | JSON combat token B в scene A, damaged cross references | Не раскрываются name/HP/owner B, операция fail-closed |
| T10 | NEG | Bulk player_delete/character_delete в A | B не меняется, включая ownership, token links, sessions и invites |
| T11 | NEG | Invite/reset/shared link B при active A | Поведение по согласованному правилу inactive links, без изменения membership и утечки reset name |
| T12 | NEG | WS handshake в B как GM-A и player-A, оба режима | Нет snapshot B, отсутствие join/fanout B, согласованный отказ |
| T13 | NEG | Все campaign/scene/ephemeral commands после switch | Старый binding не пишет и не читает новый контекст, seq новой сцены не меняется |
| T14 | NEG | Pause перед lock, commit, snapshot→join и перед network send, затем select | Либо старая операция завершена до select, либо отказ; нет новых неавторизованных кадров |
| T15 | NEG | A→B→A, старый socket/result/grant A | Generation отклоняет старый binding даже при тех же scene_id/seq |
| T16 | NEG | Задержанный recipient/LOS/projection result и fanout iterator | Перед выдачей повторно проверен ctx, результат не выдаётся другой кампании |
| T17 | NEG | Медленный клиент/HTTP upload/media response при select | Сохраняется безопасный fence; select ждёт или отказывает busy, без обхода deadline |
| T18 | NEG | Неавторизованный original/preview, unlinked pending upload, чужая reference | Закрытый путь в legacy и experimental, grant привязан к ctx; новая ссылка не создаёт права |
| T19 | Функция | FoW сцен A/B/C, mob HP, временные previews | Сохранённый FoW и HP независимы, старые ghosts/readers/presence не видны новой кампании |
| T20 | Миграция | Alpha и 0001 Beta с единственной кампанией | Restore-доказательство, те же UUID/сцены/листы/ключ/медиа, выбран прежний стол |
| T21 | NEG | Unknown/newer/drift/corrupt schema; несколько старых кампаний без выбора | HOLD до записи, сохранены исходники; неоднозначный выбор требует владельца |
| T22 | Миграция | Failures/ENOSPC/restart между backup, DDL, revision и activation | Согласованный старый либо новый комплект, явный recovery; нет пустого стола |
| T23 | Restart | Процесс перезапущен после create/select и после commit state | Та же active кампания/generation, членство перечитано, новые sockets проходят handshake |
| T24 | Backup | Online instance snapshot при select и restore в отдельный DataHome | Все A/B/C + state в одной SQLite, исходный backup валиден, корректный активный стол |
| T25 | Регрессия | dnd5e/mob, seq/cmd_id, rollback, base_seq preview и reconnect | Прежняя игровая семантика в каждой разрешённой кампании |
| T26 | CI | Полный backend/frontend, typecheck/build, семь Chromium групп и Windows candidate при изменении gates | Точные SHA, прежний CI required; независимое review перед merge |

Существующие test_auth_session_boundary, test_handlers, test_gameplay_projection,
test_pb02_projection, test_drag_preview, test_storage_preflight, test_pre_upgrade,
test_schema_migrations, test_instance_backup/restore и test_offline_cutover
переиспользуются как регрессии. Новые security tests проверяют итоговую выдачу,
DB snapshot до/после, seq и отправки получателям, а не только status code.

Динамический аудит AS-IS выполнил только сценарии таблицы раздела 2.
Полная будущая матрица и power-loss новой схемы этим документом не объявляются пройденными.

## 11. Граница PB-10, PB-11 и PB-12

Минимальная campaign isolation нужна в PB-10 до открытия create/list/select.
Причина воспроизводима — legacy допускает стороннего GM к Scene другой кампании.
Одного UI selector или смены global campaign_id недостаточно.

Рекомендуемый DRAFT fence использует один локальный coordinator для одной партии,
с согласованным порядком lifecycle → scene lock → DB transaction → commit → publish.
Рекомендуется переиспользовать hub.lock("campaign") как внешний барьер,
проверив auth callbacks и handshake на повторное получение и обратный порядок
locks. Отдельная универсальная инфраструктура блокировок не нужна.
Операция, уже допущенная к старой generation, заканчивается до публикации нового
active state. Новые операции на время select получают busy/stale.
Ожидание scene lock не является разрешением после switch.
Повторное получение того же невозвратного lock внутри callback запрещено
структурой вызовов — один владелец передаёт контекст операции дальше.

Порядок select предлагается следующий:

1. Проверить полномочие instance management и target, захватить coordinator.
2. Прекратить admission старой generation и завершить либо безопасно отклонить
   старые DB операции и отправки. Streamed HTTP/media/upload также входят
   в in-flight учёт до окончания ASGI response body; одного ws.close недостаточно.
   Подтверждение нового active state не обгоняет уже допущенную отправку.
3. Очистить old previews/readers/pending grants, исключить старые sockets
   из получателей и закрыть их с прежними безопасными сообщениями.
4. В одной транзакции записать active_campaign_id и generation.
   При ошибке оставить прежний указатель; возобновлять старую игру только
   после повторной авторизации. Клиентский transport уже может быть закрыт.
5. Разрешить новую generation; выдать контекст/новый snapshot только после
   авторизации членства. Потеря сети после commit исправляется чтением state.

Hub.send обязан проверять binding и перед фактической отправкой, включая
broadcast_all, presence, character updates, ping и preview. Уже захваченный
список recipients не является правом. AS-IS fanout последовательно обходит
сохранённый список соединений и ожидает hub.send; это также источник задержки
между захватом recipients и фактической отправкой. Существующие send deadlines сохраняются.
Кадр, уже переданный транспорту до barrier, может прибыть позже. Клиентская
проверка server generation и reset буферов отбрасывает такой старый кадр;
серверный fence запрещает новую выдачу от старого binding после смены state.
Простой fence может ждать медленного клиента или отказывать в select как busy;
оптимизация fanout и UX медленных клиентов относится к PB-11.

Это минимальная часть lifecycle, необходимая для безопасности PB-10, и
**требует согласования границы с владельцем**. Альтернатива — PB-10 допускает
смену только при остановленной игре/в согласованном maintenance режиме,
а online select подключается совместно с PB-11. Выбор альтернативы меняет
пользовательский select и не принимается молча.

PB-11 завершает lifecycle UI, reconnect/presence, управляемый queued fanout,
сценарии slow clients и удобство переключения. Между PB-10 и PB-11 не
допускается игровое API с открытым cross-campaign доступом.
PB-12 добавляет единую объектную AccessPolicy и GM/all/selected материалы,
поиск/title/snippet и отзыв. Обязательную campaign/media isolation PB-10
нельзя откладывать до PB-12. Полные материалы и ACL inheritance здесь не реализуются.

## 12. Открытые решения владельцу

| Решение | Варианты и стоимость | Рекомендация DRAFT |
| --- | --- | --- |
| M1/M2 аккаунты и membership | M1 сохраняет User внутри кампании, минимум миграции, отдельные логины одного человека. M2 вводит global account + memberships, удобнее один вход, но меняет session, роли, ownership и преобразование старых аккаунтов. | M1 для PB-10; не объединять одинаковые имена/пароли и UUID автоматически. |
| Instance management | GM любой кампании автоматически управляет всем экземпляром либо отдельное право владельца, подтверждённое ключом ГМ. Первый вариант расширяет власть аккаунтов; второй требует явного owner session/scope. | Отдельно подтверждённое право управления, переиспользовать проверку ключа, limiter и session primitives. Конкретная схема owner session/продления требует решения до DDL/API. |
| Назначение GM новой кампании | Новый локальный GM с явными credentials либо копирование/связывание текущего аккаунта | Явное создание аккаунта в новой кампании; перенос credentials/связь аккаунтов только по отдельному выбору владельца. |
| Неактивные кампании | Только owner metadata/list/select либо полноценное редактирование неактивных миров | Только metadata и select для PB-10. Полноценное редактирование требует отдельного scope. |
| Switch в PB-10 | Минимальный online fence сейчас либо maintenance-only и совместная интеграция с PB-11 | Минимальный локальный fence из раздела 11, согласовать перенос этой части PB-11 до реализации. |
| Старые несколько Campaign | Детерминированный выбор первой либо явный выбор владельца | Явный offline выбор, исключить молчаливое назначение по legacy LIMIT 1. |
| Inactive invite/login | Показывать/принимать приглашения неактивной кампании либо ждать её активации | До активации безопасный ограниченный ответ без чужих имён и без игровой сессии. Окончательный UX согласовать. |
| Временный свет и undo | Сохранять ephemeral состояние при возвращении в кампанию либо очищать при switch | Сохраняемый FoW оставить в Scene, остальные transient state правила согласовать без введения новой persisted exploration модели. |

Все эти предложения остаются OPEN до решения владельца.
Дополнительная таблица membership, перенос существующих accounts и разрешение
редактирования неактивной кампании этим документом не утверждаются.

## 13. Затрагиваемые файлы будущей реализации

Предполагаемые production файлы — models, campaign_lookup, sessions/auth/auth_http,
command_dispatch, command_support, scene_objects/catalog/combat, handlers, main,
recipient_projection, media_access, hub, drag_preview, gameplay_visibility,
schema_catalog/schema_migrations и новая Alembic revision.
Возможны небольшие campaign_context и campaign service/router.

Для version compatibility затрагиваются storage_preflight, alpha_upgrade,
offline_cutover, instance_backup/restore и соответствующие fixtures.
Объём ограничен поддержкой новой ревизии и инвариантов state.

Frontend — shared/api/protocol и scene-socket, app/session/useCampaignScene
и useSceneConnection, state session/campaign/model через public/bridge.
Существующий один Zustand store сохраняется.

В текущем документационном PR production-файлы, DDL и пользовательские данные
не меняются. Issue #51 остаётся открытым.

## 14. Риски и меры против регрессий

| Риск | Проверяемая мера |
| --- | --- |
| Смешение root-owner и GM-local | Отдельное подтверждённое полномочие и негативные тесты GM чужой кампании |
| Guard только на UI или experimental пути | Общий resolver и отрицательные REST/WS/media тесты обоих режимов |
| Объект другого campaign через UUID/JSON/FK | Scoped parent lookup и повторные проверки связей, сравнение DB до/после |
| Проверка до ожидания lock или отложенного compute | Admission после lock и generation на выдаче результата/перед send |
| Гонка A→B→A или reuse socket | Серверная generation независимо от scene.seq |
| Изменение active_scene_id не той кампании | Транзакционная проверка принадлежности и startup preflight |
| Несогласованная новая схема с backup/recovery | Каталоги по ревизиям и сквозные migration/restore fixtures до runtime |
| Старый клиент применяет поздний ответ | Reset session/campaign epoch, закрытие retry timers и сброс Pixi buffer |
| Медленный клиент задерживает switch | Безопасный busy/wait и прежние send deadlines, дальнейшая оптимизация PB-11 |
| Расширение задачи до PB-12 или global IAM | Scope review этого проекта, отдельные OPEN-решения и проверяемые критерии #51 |

Архитектурный проект готов к независимому scope review. Доказательство полноты
реализации PB-10 будет получено только отдельной реализацией и её приёмкой.

## Приложение — воспроизведение AS-IS аудита

Сохранить код ниже во временный файл /tmp/pb10-audit-probe.py и выполнить
из корня принятой ревизии в Python-окружении с server/requirements.txt.
Команды `python /tmp/pb10-audit-probe.py legacy` и
`python /tmp/pb10-audit-probe.py experimental` запускаются отдельными
процессами. Строка AUDIT_RESULT сравнивается с таблицей раздела 2.
Токены не печатаются. tests.conftest создаёт и удаляет отдельный temporary
DataHome каждого процесса. Прямое заполнение тестовой БД создаёт предпосылку
нескольких кампаний; запросы и mutation проходят настоящие REST/WS handlers.

```python
"""Synthetic multi-campaign probe, never opens the checkout's DataHome."""
import sys, json
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / 'server'))
import tests.conftest
from fastapi.testclient import TestClient
from sqlalchemy import select
from PIL import Image
from app import main, config, auth
from app.db import SessionLocal
from app.models import Campaign, Scene, User, Character
from starlette.websockets import WebSocketDisconnect
experimental = sys.argv[1] == 'experimental'
config.EXPERIMENTAL_VISIBILITY = experimental
with TestClient(main.app) as client:

    async def seed():
        async with SessionLocal() as db:
            a = (await db.scalars(select(Campaign))).first()
            a.created_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
            b = Campaign(name='B', created_at=datetime(2021, 1, 1, tzinfo=timezone.utc))
            c = Campaign(name='C', created_at=datetime(2022, 1, 1, tzinfo=timezone.utc))
            db.add_all([b, c])
            await db.flush()
            scene_b = Scene(campaign_id=b.id, name='PRIVATE-B', background_url='/uploads/' + 'e' * 32 + '.png')
            db.add(scene_b)
            await db.flush()
            b.active_scene_id = scene_b.id
            scene_c = Scene(campaign_id=c.id, name='PRIVATE-C')
            db.add(scene_c)
            await db.flush()
            c.active_scene_id = scene_c.id
            ga = User(campaign_id=a.id, name='GM-A', password_hash='unused', is_gm=True)
            gb = User(campaign_id=b.id, name='GM-B', password_hash='unused', is_gm=True)
            db.add_all([ga, gb])
            await db.flush()
            ta = await auth.create_session(db, ga)
            tb = await auth.create_session(db, gb)
            await db.commit()
            return (a.id, b.id, scene_b.id, ta, tb)
    a, b, sb, ta, tb = client.portal.call(seed)
    Image.new('RGB', (1, 1)).save(config.UPLOAD_DIR / ('e' * 32 + '.png'))
    ha = {'cookie': f'{auth.SESSION_COOKIE}={ta}'}
    hb = {'cookie': f'{auth.SESSION_COOKIE}={tb}'}
    result = {'mode': sys.argv[1]}
    r = client.get('/api/campaign', headers=hb)
    result['foreign_GM_reads_primary'] = {'status': r.status_code, 'primary_users': r.status_code == 200 and any((u['name'] == 'GM-A' for u in r.json()['users']))}
    r = client.get('/api/scenes/' + sb, headers=ha)
    result['primary_GM_reads_B_scene'] = {'status': r.status_code, 'name': r.json().get('name') if r.status_code == 200 else None}
    r = client.get('/api/scenes/' + sb + '/preview', headers=ha)
    result['primary_GM_B_preview'] = r.status_code
    result['unauth_B_background'] = client.get('/uploads/' + 'e' * 32 + '.png').status_code
    file = 'f' * 32 + '.png'
    Image.new('RGB', (1, 1)).save(config.UPLOAD_DIR / file)
    result['unauth_unlinked_upload'] = client.get('/uploads/' + file).status_code
    try:
        with client.websocket_connect('/ws/scene/' + sb, headers=ha) as ws:
            msg = ws.receive_json()
            result['primary_GM_B_WS_first_message'] = msg['type']
            if msg['type'] == 'snapshot':
                result['primary_GM_B_WS_scene_name'] = msg['scene']['name']
                ws.receive_json()
                ws.receive_json()
                ws.send_json({'type': 'cmd', 'id': 'audit-cross-write', 'name': 'scene.update', 'payload': {'width': 777}})
                reply = ws.receive_json()
                result['primary_GM_B_WS_write'] = reply.get('name')

                async def width():
                    async with SessionLocal() as db:
                        return (await db.get(Scene, sb)).width
                result['B_width_after_command'] = client.portal.call(width)
            else:
                try:
                    ws.receive_json()
                except WebSocketDisconnect as exc:
                    result['WS_close'] = exc.code
    except WebSocketDisconnect as exc:
        result['WS_close'] = exc.code
    print('AUDIT_RESULT ' + json.dumps(result, sort_keys=True))

```
