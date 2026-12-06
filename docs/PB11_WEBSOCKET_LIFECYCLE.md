# PB-11 — AS-IS и решение о границе WS-доставки

Статус: кандидат для Draft PR; независимая приёмка ещё не выполнена.
База: `57c168ca17588f9ecc1777ac7dca19b64da8dc21`.
Задача: [Issue #52](https://github.com/LunierVeil/Laterna-VTT/issues/52).
PB-11 не принят и не завершён. Этот документ не заменяет независимое review.

## 1. Существующие гарантии

Источники: [PB-10 lifecycle и решения](PB10_CAMPAIGN_CONTEXT.md),
[реализация и регрессии PB-10](PB10_IMPLEMENTATION.md),
[архитектура](ARCHITECTURE.md), [разработка](DEVELOPMENT.md),
[правила участия](../CONTRIBUTING.md).

| Контракт | AS-IS на указанной базе |
| --- | --- |
| Владение admission | `campaign_lifecycle.operation()` владеет общим `hub.lock("campaign")`. `nested()` наследует admission только в той же asyncio task; дочерняя task не получает полномочие родителя |
| Порядок | lifecycle → scene при необходимости → DB → fresh authorization → commit → fresh recipient check → завершение публикации → release |
| Бюджеты | ordinary admission 2 s, ожидание select 5 s; operation 30 s, select 10 s; отдельные send 5 s и close 2 s внутри общего бюджета |
| Inbound authorization | Production dispatcher проверяет зарегистрированность точной пары socket/scene/actor и `current(db, actor, scene_id)` под admission до mutation |
| Retirement | `main.kick()` исключает всех выбранных peers до первого network await, затем очищает transient state и выполняет bounded send/close. Физически открытый retired socket не получает прежнее право выполнять команды |
| Outbound authorization | `Hub.send()` повторно проверяет recipient перед фактическим send. `recipient_current()` проверяет актуальный principal и Witnessed projection там, где такая проекция сформирована |
| Приватная проекция | Experimental publication зависит от действительно доставленных `published_tokens` / `published_visuals`; snapshot обновляет эти caches после успешного send |
| Bootstrap | Под admission и scene lock выполняются snapshot, campaign, регистрация в hub, presence; события зарегистрированного соединения не опережают начальный snapshot |
| Frontend | Campaign binding, transport/session epoch и очистка auth context защищают от старых DTO, retry и rollback; owner context остаётся отдельным от игровой авторизации |
| Shutdown / tasks | Нет отдельного постоянного writer и очереди для каждого peer. Inline sends принадлежат вызывающей операции |

Это рабочие гарантии PB-10. Их наличие не означает, что queued delivery уже
реализована, или что все legacy payloads имеют Witnessed projection stamp.

## 2. Воспроизводимый пробел PB-11

`Hub.broadcast*()` последовательно ожидает `send()` каждого получателя.
Production command держит lifecycle admission до завершения этой рассылки.
Зависшая отправка первому peer задерживает выдачу здоровому peer и admission
следующей команды здорового peer. Individual timeout ограничивает задержку,
но не обеспечивает независимость получателей.

Добавлены два теста в
[test_pb11_delivery.py](../server/tests/test_pb11_delivery.py), каждый исполняется
в legacy и experimental режиме. Используются временные игровые миры,
настоящие авторизованные WS handshake, production dispatcher/hub/lifecycle
и повторная проверка действительной сессии. Actor с заведомо недействительной
сессией не используется.

Первый transport останавливается на `asyncio.Event` при отправке `chat`, уже
после commit настоящей команды. Второй peer должен получить сообщение или
выполнить собственную настоящую команду до освобождения первого transport.
Observation timeout 1 s обнаруживает блокировку; production timeouts не меняются.
Произвольных sleep нет. В `finally` barrier освобождается, обе задачи ожидаются.

| Проверка | Результат на базе, без production-изменений |
| --- | --- |
| Новый slow-peer delivery regression | RED: legacy + experimental, 2 ожидаемых AssertionError |
| Новый slow-peer command regression | RED: legacy + experimental, 2 ожидаемых AssertionError |
| Отмена/deadline committed chat до fanout | RED: legacy + experimental, 4 ожидаемых AssertionError; подтверждено также на исходном master |
| `test_campaign_lifecycle.py` + `test_campaign_retired_socket.py` | GREEN: 29 passed |
| `campaign-context.test.ts` + `socket.test.ts` | GREEN: 2 test files passed |

Команды воспроизведения из корня:

```sh
server/.venv/bin/python -m pytest server/tests/test_pb11_delivery.py -q --tb=short
server/.venv/bin/python -m pytest server/tests/test_campaign_lifecycle.py server/tests/test_campaign_retired_socket.py -q --tb=short
node --test web/tests/campaign-context.test.ts web/tests/socket.test.ts
```

Локальная среда: Python 3.14.10, Node 24.22.3. Это не доказательство CI на
поддерживаемом Python 3.12. Pytest выдал один существующий Starlette TestClient
deprecation warning. Эти результаты относятся к исходному AS-IS этапу;
результаты реализации и полных suites приведены ниже отдельно.

## 3. PB11-D01 — уточнение D05 для WS, APPROVED

Владелец 06.12.2026 явно разрешил уточнение D05 только для WS и продолжение
реализации PB-11. Приведённое ниже сравнение объясняет принятое решение;
оно не является новым запросом разрешения.

Утверждённый D05, §11.1 PB-10, прямо требует:

> До release завершаются ASGI body/stream/upload и все вложенные sends, не только handler.

Тот же раздел относит queued fanout и улучшение slow-client UX к PB-11.
Для освобождения admission производителя до завершения WS send требуется
явно уточнить именно приведённое условие. Передать задачу writer и считать
enqueue завершённой публикацией без такого решения нельзя.

| Вариант | Следствие |
| --- | --- |
| Родитель держит admission и ждёт writer, writer запрашивает тот же lock | Взаимное ожидание; child task не наследует admission |
| Writer сам держит общий lock до завершения transport send | Slow peer продолжает блокировать остальные команды и writers |
| Конкурентный inline fanout под исходным admission | Помогает доставке текущей рассылки; следующая команда всё ещё ждёт slow peer |
| Owned delivery вне admission производителя с отдельным delivery/revocation fence | Устраняет показанную блокировку; требует узкого изменения условия D05 и новых доказательств безопасности |

**Принятое решение:** только для WS разрешена передача committed publication
в bounded per-connection delivery, которой явно владеет существующий hub/lifespan.
До release производителя завершается принятие публикации либо безопасный отказ
конкретного peer. Actual send имеет собственную проверку authorization и
контролируемый delivery lease. Revocation/retirement и изменение приватной
проекции не могут стать действующими поверх незавершённой несовместимой delivery:
такую delivery необходимо остановить и дождаться её завершения, иначе fail closed
в существующем общем deadline. Enqueue не объявляется actual delivery.

HTTP body/stream/upload fence, порядок lifecycle → scene → DB → commit → publish,
select/send/close budgets, session/campaign/generation/scene checks, точная
регистрация socket и независимость OwnerSession сохраняются. Новые таблицы,
protocol, Redis, отдельный connection manager или RW-lock не предлагаются.
Требования секретности и сохранности PB-10 не ослабляются; изменение их
механизма исполнения требует новых regressions и независимого review.

### Ограничения механизма

- Состояния соединения: initializing → active → retired → closed. Initializing
  не публикуется как active presence и не принимает gameplay mutations.
- Один владелец FIFO writer на соединение и не более одной actual-send task.
  Для ожидающих в очереди events tasks не создаются.
  Порядок snapshot/campaign и последующих state events сохраняется. Простой
  enqueue не обновляет caches действительно доставленной проекции.
- Очередь ограничивается количеством элементов и учитываемой памятью. Политика
  overflow — retire только данного transport и явный reconnect/resync, без
  молчаливой потери обязательного seq и без отзыва здоровых игровых сессий.
- Limits: 64 frames вместе с in-flight; target 8 MiB сериализованного UTF-8
  payload вместе с in-flight. Один oversized frame допускается только в полностью
  пустой delivery; за ним нельзя накапливать очередь сверх target. Это ограничение
  буфера, а не новый предел размера persisted сцены. 8 MiB не абсолютный предел
  RSS: один существующий большой frame и Python object overhead учитываются отдельно.
  Coalescing state events и replay не вводятся.
- Writer заново проверяет точный binding и свежие права перед send. Одной
  валидности session недостаточно для ранее спроецированного private payload:
  требуется актуальность проекции или безопасный отказ/resync. Это относится
  и к legacy paths, где нет общего Witnessed stamp.
- Fence должен охватывать revoke/logout commit и transient изменения проекции;
  только pre-commit hook недостаточен, например для `scene.visuals`.
- Retirement синхронно исключает peer из inbound admission, recipients и
  presence до network await. Задачи send/close отменяются и ожидаются в пределах
  прежнего общего бюджета; worker cleanup не запрашивает lock снизу во время
  join, когда вызывающая операция уже владеет lifecycle.
- Неопределённый commit/незавершённая delivery не превращаются в утверждение
  об успешном rollback. Используется безопасный отказ/HOLD. Уже подтверждённые
  записи сохраняются.
- Кадр, уже переданный transport до barrier, может прибыть позднее, как описано
  в PB-10. Server fence запрещает новую выдачу старого binding, а клиент
  отбрасывает старые generation/epoch. Отозвать уже отправленные байты нельзя.
- Lifespan владеет остановкой всех writers; retirement и shutdown оставляют
  ноль orphan tasks при завершившемся shutdown. Если transport не подчиняется
  bounded cancellation, включается HOLD; task остаётся owned до реального
  завершения. В таком исходе успешный shutdown и zero tasks не заявляются.
  Cancellation чужой рассылки не отзывает здоровую session.

Initializing transports входят в provisional recipients, но не в presence или
inbound membership. Их state/chat events ожидают после bootstrap snapshot и
campaign в том же FIFO. Это исключает потерю chat, который не меняет scene.seq.
Join выполняется под свежим admission после actual delivery обоих bootstrap frames.

Перед новой операцией уже принятые active publications получают fresh guard
через тот же lifecycle lock; ожидание writer.started происходит после release
и входит в общий admission budget 2 s. Writer и select не ждут сами себя;
initializing исключён из этого ожидания.

Barrier даёт уже авторизованным actual sends один concurrent grace 50 ms,
затем останавливает оставшиеся managed sends до commit; transient preview invalidation останавливает затронутые preview sends.
Healthy sessions не отзываются. Stale private projection требует resync (1013),
потеря principal — auth_required/4401. Истёкший preview допустимо отбросить как
ephemeral; обязательный state event молча не пропускается. Presence пересобирается
из актуального hub membership перед actual send.

## 4. Трассировка обязательных сценариев

Проверки используют действительные sessions, production dispatcher/router/hub
и управляемые events. Каждый новый backend сценарий выполняется в legacy и
experimental режимах; исходные security assertions сохраняются.

| № | Сценарий | Доказательство в реализации |
| --- | --- | --- |
| 1 | A→B | `test_switch_discards_queued_generation_and_does_not_revive_aba`, campaign isolation и browser auth |
| 2 | A→B→A | Тот же queued regression: старый cookie не оживает, новый явный login успешен |
| 3 | Физически открытый retired socket | F03 `test_retired_real_socket_cannot_mutate_after_failed_select` и новый `test_failed_select_drains_owned_queue_and_rejects_retired_inbound` |
| 4 | Delayed fanout после generation change | Switch regression исключает queued старый private ID и replays |
| 5 | Queued send после revoke/logout | `test_logout_cancels_inflight_and_discards_queued_private_dto`; fresh current guard и auth boundary |
| 6 | Slow + healthy peers | Две исходные behavioral regressions, по два режима; `test_managed_send_timeout_reaps_writer_and_keeps_healthy_session`; concurrent handlers |
| 7 | Queue overflow | `test_overflow_retires_only_its_transport_without_revoking_session`, отдельно frame/byte budgets |
| 8 | Cancellation/deadline до commit | Новый failed-select с active writer, queued frame и зависшим close; DB dump/seq/pointer остаются прежними |
| 9 | Отказ/отмена switch | Тот же regression и существующие known rollback/uncertain commit HOLD/lost response tests |
| 10 | Snapshot/event ordering и reconnect | `test_bootstrap_orders_queued_chat_after_campaign_before_presence`; bootstrap capture→hide regression; browser network/scenes |
| 11 | Presence без ghosts | `test_queued_presence_is_rebuilt_without_ghost_names`; post-guard retirement и реальное hub membership |
| 12 | Остановка фоновых задач | `test_shutdown_reaps_inflight_queue_and_all_writer_tasks`; failed select; cancel-resistant HOLD и cleanup при занятом fresh-read admission |
| 13 | Нет replay старых команд | Retired inbound + A→B→A + frontend epoch/socket; cmd_id/base_seq/seq остаются прежними |
| 14 | GM-only/private isolation | Queued unlinked sheet/current owner; coherent legacy/experimental initial witness; preview UUID collision и stream-incarnation expiry/resume; PB-02 suites |

Отдельный behavioral RED подтверждает отмену committed chat до fanout: без
resync peers оставались подключёнными с незаметным пропуском (chat вне scene.seq).
Admission отмечает intent публикации до commit и подтверждённый исход commit.
Cancel/deadline/exception незавершённой committed publication синхронно retire
managed transports для resync, сохраняя cookies и подтверждённые записи. Logout
или потеря principal не подменяются этим resync. Owner/login HTTP без intent
публикации не прерывают игровые transports из-за потери своего ответа.

Отдельный RED→GREEN (два режима) проверяет initial send timeout: остановка
writer в handler cleanup не должна терять terminal close. Handler сохраняет
notification/close outcome и завершает bounded control/close после join writer,
если клиент ещё не отключился. Detached terminal tasks не создаются.

Scene snapshot не содержит каталог листов. После первого snapshot каждого
transport app/session выполняет authoritative GET `/api/characters`, сохраняя
identity и drafts оставшихся листов. Удалённый лист закрывается. Cleanup,
disconnect, session/campaign epoch и новый read отвергают поздний HTTP response.
Live character/deletion IDs имеют приоритет над captured list, включая ABA
absent→create→delete. Обычные projection snapshots того же transport не запускают
повторные GET; mutation не переигрывается. Active read failure использует
существующий read-only reconnect. Новых DTO и Zustand fields нет.

Для этой границы подтверждены RED→GREEN: четыре same-epoch catalog regression
на исходном frontend с действительной A7-привязкой и отдельный ABA regression.
Целевой session/socket/loading набор: 33 PASS. B06 дополнительно проверяет
реально пропущенные private update/delete при удержанном reconnect transport,
сохраняет sessionEpoch и открытый существующий лист, затем закрывает удалённый.

В backend изменены две подготовки существующих тестов: F03 явно дожидается actual
delivery preview до начала наблюдения retirement; custom auth-boundary lifespan
проверяет отсутствие оставшихся transports и создаёт locks для своего нового
TestClient event loop, как production startup. Assertions не удалены и не ослаблены.
Frontend harness удерживает несвязанный catalog I/O в старых transport-сценариях;
новые catalog-сценарии задают ответы явно. B06 усилен, testcase identity и
Chromium inventory не изменены.

## 5. Проверки исходного кандидата

Этот раздел относится к reviewed HEAD `cc4a443eff0eb5442fe749f3870558f09c0c7f68`.
Его Windows failure и последующее исправление описаны в разделе 6; прежние
зелёные результаты не подменяют проверку нового HEAD.

Точные HEAD/base, PR и CI run IDs фиксируются в PR body. Полный backend:
1245 passed, 2 skipped, включая 46 новых PB-11 cases; frontend: 154 tests
passed; typecheck/build PASS; Python→TypeScript SRD contract: 1 PASS.
Chromium: 39/39 из основного inventory и 8/8 HTTP UUID, без skipped/disabled.
Служебные проверки: 52 PASS; source-only manifest: 411 файлов с совпадающими
SHA-256/modes; независимый публичный Git checkout: 52 PASS и 534 Markdown links.
Рабочая копия: 670 Markdown links PASS и whitespace checks PASS.

Два backend skip относятся к реальному mount/durability: файловая система
локального окружения не поддерживает требуемый gate. Это не waiver Windows
или storage qualification. Существующие Starlette/sqlite datetime deprecations
и Vite chunk-size warning не скрываются.

Начальные промежуточные ошибки сохранены: healthy peers получали лишний 1013
при опережении delivery новым commit; исправлено fair admission + concurrent
grace. Alt ping timeout также сохранён для диагностики: baseline UI на исходном
master и отдельный candidate UI прошли 3/3, проверки/timeouts не изменялись.
Промежуточные results не выдаются за финальную квалификацию.

### Сохранение PB-10

Исходная [матрица T01–T36](PB10_IMPLEMENTATION.md#трассировка-приёмки-t01t36)
остаётся без изменений. Повторно исполняются все её backend/frontend tests;
Chromium проверяет клиентские состояния по действующему inventory.

| Критерии | Сохранённые проверки / дополнение PB-11 |
| --- | --- |
| T01, T02, T03, T04 | campaign management/context и concurrent select |
| T05, T06, T07, T08, T09, T10, T11, T12 | isolation/handlers/auth/PB-02; новый queued sheet и coherent bootstrap witness |
| T13, T14, T15, T16, T17, T18, T19 | lifecycle, media/projection, frontend context и browser auth/network; owned delivery barrier |
| T20, T21, T22, T23, T24 | upgrade/preflight/backup/restore/cutover suites; storage/runtime authority не изменены |
| T25, T26 | полный backend/frontend, SRD contract, typecheck/build, Chromium inventory, точный Fast CI |
| T27, T28, T29, T30 | management/restore/Origin/CSRF/current generation; queued logout и cookie-preserving resync |
| T31, T32, T33, T34 | прежние lock/deadline/HOLD/upgrade проверки; bounded owned I/O и failed-select queue cleanup |
| T35, T36 | frontend epoch/context/socket + browser owner/player; transport changes не меняют клиентский протокол |

D01–D04, D06–D10 сохраняются. D05 имеет только явно разрешённое WS-уточнение
раздела 3. F01 остаётся в frontend context/session и browser auth regressions;
F02 — individual close/select deadlines; F03 — registered/current до mutation,
включая физически открытые retired WS и отменённый select.

### §7.2 и платформенные гарантии

Новых schema/table/migration, SQLite/Python/VFS dependencies, journal/synchronous,
NTFS publication/flush/rename, storage locks/lease, sidecar checks и
receipt/fence/activation/recovery/rebind изменений нет. `commit()` добавляет
WS barrier до существующего flush/commit и памяти publication marker после
подтверждения; сам путь SQLite commit, uncertainty handling и durability не меняется.
Lifespan добавляет join WS tasks до прежнего transient cleanup/engine.dispose;
порядок storage ownership и durable публикации не меняется.

Следовательно, новые reboot/hypervisor power-loss qualification не требуются
по фактическому diff: таких gates и crash/power-loss гарантий PB-11 не меняет.
Исторические испытания не заявляются новыми. Windows packaging продолжает
включать `server/app` рекурсивно. В ZIP добавлена эта документация (на неё теперь
ссылается packaged PB-10); package smoke дополнительно требует её и
`ws_delivery.py`. Для проверки именно packaging запускается Windows candidate
точного HEAD с `publish=false`, без повторного opt-in NTFS qualification.
Source export исключает локальные приватные инструкции. Вывод по §7.2
подлежит независимой приёмке вместе с кодом, а не заменяет её.

Один связанный Draft PR создаётся после реализации и необходимых локальных
проверок. До независимой приёмки Issue #52 остаётся OPEN, PB-11 не получает DONE,
merge и следующие PB не выполняются. Polling CI не используется.

## 6. Independent review remediation F01–F02

Исправление остаётся в [Draft PR #111](https://github.com/LunierVeil/Laterna-VTT/pull/111).
Issue #52 остаётся OPEN; новая независимая приёмка обязательна. Ниже описана
реализация remediation, а не заявление о закрытии замечаний reviewer.

### Windows evidence и воспроизведение

[Windows candidate 47670946883](https://github.com/LunierVeil/Laterna-VTT/actions/runs/47670946883),
job `146150949016`: portable ZIP собран; packaged smoke падает в исходном
`server/smoke_test.py:253`, `token.add` combat sequence, с close 4000.
Прочитаны полный job log и оба серверных лога artifact
`windows-smoke-diagnostics` (`15997031730`, 973 bytes, SHA-256
`c4c545543d1331072df70ae56cd097b8aeea071e24d572fc539a5120416bdad9`).
Сцена: `147c70f4-c9d8-45f6-b2e2-23002560e851`; campaign
`98964355-a7a6-4d32-9c7a-216126d4fd5e`, generation 0. Последние подключения:
GM `127.0.0.1:65207`, player `127.0.0.1:65210`. Логи не содержат cmd_id
упавшей итерации: исторические `b1` и `b2` различить по ним нельзя.

F02 подтверждён на неизменённом reviewed runtime в legacy и experimental:
после capture игрока настоящий GM выполняет `b1: token.add`; principal,
campaign/generation и доступ к сцене игрока сохраняются. Старый witness
отклоняется, но `send_initial` ошибочно выбирает campaign redirect + 4000.
Raw sequence с немедленным `b2: token.add` воспроизводит тот же отказ, что
Windows call site. Это доказательство механизма и воспроизведения smoke
sequence; оно не восстанавливает отсутствующий cmd_id исторического run.
Инфраструктурный flake не заявляется. Исходный smoke не изменён.

### Freshness и порядок bootstrap

- Устаревший **ещё не отправленный initial snapshot** допускает не более двух
  read-only recaptures на transport суммарно для capture→enqueue и writer
  guard. Principal, session, campaign/generation и scene membership проверяются
  заново под существующим lifecycle admission. Новый snapshot создаётся целиком
  с новым witness; старый DTO не подписывается свежим stamp.
- Capture/rebase/enqueue либо writer replacement выполняются под admission;
  scene lock и coherent read охватывают подготовку. Physical send остаётся вне
  общего lock. После guard сохраняется retirement/registry fence и прежний
  mutation delivery barrier. Ни одна gameplay mutation не повторяется.
- Fresh snapshot поглощает provisional scene events/snapshots только с
  `seq <= snapshot.seq`; chat поглощается только по IDs, действительно вошедшим
  в snapshot. Остальные chat остаются FIFO. История snapshot сохраняет прежнее
  окно 100 сообщений; DB history и queue budgets не меняются. Удалённый frame
  получает receipt=false, поскольку физически он не доставлен.
- Покрытые campaign metadata, token refresh и ephemeral preview/ping не
  воспроизводятся поверх свежей проекции. `character`, `character_deleted` и
  `reply` не удаляются: unlinked sheets отсутствуют в scene snapshot и сохраняют
  отдельный fresh owner guard. Projection caches actual delivery обновляются
  только после успешной отправки; queued projection пересчитывается отдельно.
- Initial campaign строится заново после snapshot delivery под admission и
  поглощает предыдущие provisional campaign metadata. Порядок остаётся
  snapshot → initial campaign → live FIFO; initializing не создаёт presence
  и не принимает команды до join.

| Причина отказа | Безопасный исход |
| --- | --- |
| Session/principal утрачен | auth_required + 4401 |
| Campaign/generation изменились | auth_required + 4409 либо уже выполненный select/kick close; старый transport не оживает |
| Доступ к сцене утрачен | До enqueue — свежий campaign redirect + 4000; writer guard — 1013 read-only reconnect, без старого snapshot |
| Только witness устарел, права сохранены | Bounded recapture; при исчерпании — 1013, без auth_required и ложного scene redirect |
| Transport retired/удалён из hub | Сохранённый transport reference и registry identity запрещают raw-send fallback и повторный enqueue |
| Admission/operation/bootstrap deadline | Существующий fail-closed deadline path; бюджеты не увеличены |

Короткие bootstrap SQL reads завершают cursor под AnyIO cancellation shield;
закрытие DB session остаётся owned/shielded. Network и bounded LOS CPU не
включаются в этот shield. Initializing writer при отказе оставляет terminal
metadata до `scene_socket.finally`: handler reap-ит writer и единолично завершает
bounded terminal close. Иначе отмена writer могла пометить ASGI socket закрытым
до фактической доставки close frame. Новых detached tasks или registry нет.

### RED → GREEN и security assertions

Новые regressions: [test_pb11_bootstrap.py](../server/tests/test_pb11_bootstrap.py),
34 cases, оба режима, временные DB, действительные sessions, production
dispatcher/hub и `asyncio.Event` barriers; произвольных sleep нет.

| Требование | Проверка |
| --- | --- |
| R01 capture→enqueue | Same-scene mutation: свежий snapshot, seq 18, immediate b2 проходит с seq 19; b1 event не применяется повторно |
| R02 enqueue→writer guard | Та же mutation после enqueue, до получения writer admission; fresh recapture вместо отказа |
| R03 hide/geometry | Старые тесты capture-witness и закрытия двери сохранены: hidden token/DTO отсутствуют. Изменён только успешный исход на целиком пересозданный snapshot вместо ложного campaign redirect |
| R04 chat вне seq | Два committed chat до recapture входят в snapshot ровно по одному разу; chat после recapture приходит после initial campaign, без потери/дубликатов |
| R05 switch/revoke | A→B, A→B→A, logout, revoke и retirement на capture/writer границах; нет snapshot/event/private DTO, revival и ghost presence |
| R06 raw combat smoke | Два WS, immediate b1/b2, combat add/set/roll/next/end и private guards; оба transport остаются рабочими |
| Bound/cleanup | Две реальные mutations при test cap=1: 1013, writer/task/bytes очищены, DB seq подтверждён, cookie действительна, новое подключение успешно |
| Campaign ordering | Два rename до initial campaign: отправляется только актуальная metadata, без возврата к прежнему имени |

На isolated reviewed source capture regressions дали два явных RED с
`close=4000`; raw combat — ещё два RED с WebSocketDisconnect. Writer-boundary
probe дал два RED: за прежний send budget 5 s не было ни свежего snapshot,
ни terminal frame; его teardown дополнительно выявил два cancellation errors.
Это промежуточное evidence сохранено, а не выдано за чистый successful run.
После исправления все 34 новых cases GREEN, включая terminal frame/cleanup.
Существующие security assertions не удалялись. Internal bounded self-check
не заменяет независимое production review.

### Проверки и границы

Полный backend: **1279 passed, 2 skipped**; frontend: **154 passed**;
typecheck/build PASS; service checks **52 PASS**; SRD contract **1 PASS**.
Целевые context/session/catalog/socket: **47 PASS**. Chromium inventory:
**39/39 PASS**, включая полный неизменённый `smoke_test.py`; HTTP UUID:
**8/8 PASS** отдельной группой. Source export: **412 файлов**, SHA-256/Git modes совпадают,
приватные инструкции отсутствуют; независимый публичный checkout: **52 PASS**.
Markdown: **671** local links в рабочей копии, **535** в source export; diff check
PASS. Полный HEAD и новые CI run IDs фиксируются в PR body.
Старый Windows failure не
считается исправленным только на основании локального GREEN: необходим новый
Windows candidate `publish=false` с исходным полным packaged smoke.

PB-10 T01–T36 и D01–D10 сохраняются с ранее разрешённым только WS уточнением
D05. В remediation нет storage/schema/migration, backup/restore, activation,
durability, dependency, packaging workflow или CI gate изменений. Вывод §7.2
остаётся прежним: историческая power-loss qualification не повторяется;
проверяется новый Windows package точного HEAD. Polling CI не используется.

## 7. Post-merge qualification recovery

PB-11 был объединён через [PR #111](https://github.com/LunierVeil/Laterna-VTT/pull/111)
в master `af2e735c88b5690805c222627faa90b5f82d9737`. Его дерево совпадает с
принятым test merge. Pre-merge Full CI 47677148847 и Windows candidate
47675468181 успешны; это не подменяет post-merge квалификацию.

[Post-merge Full CI 47680711603](https://github.com/LunierVeil/Laterna-VTT/actions/runs/47680711603)
завершился FAILURE. [Backend job 146180888054](https://github.com/LunierVeil/Laterna-VTT/actions/runs/47680711603/job/146180888054):
1278 passed, 1 failed, 2 skipped. Единственный отказ:
`test_retired_real_socket_cannot_mutate_after_failed_select[legacy-character.create-payload1-cancelled]`,
ожидание `entered.wait()` на прежней строке 124, TimeoutError.
Изучены полный job log и `backend-diagnostics` artifact `16000847996`
(26142 bytes; заявленный GitHub SHA-256
`3ecf7648e10df7a2d54f5797fc324904e3770cbeb74569db9c798ba57696104b`),
включая failure в backend.xml. Исторический CI не сохранял response/task state
и фазу до close; конкретное место расходования бюджета из него не восстановить.

### Причина и контролируемое воспроизведение

F03-тест сокращал весь select до 150 ms также для варианта внешней отмены.
Этот deadline начинался до HTTP authorization, DB-prefetch, retirement,
delivery barrier, transient cleanup и writer reaping. Он мог штатно завершить
запрос раньше `hung_close`, тогда событие `entered` никогда не устанавливалось,
а observation timeout 2 s выдавал вторичную ошибку.

На неизменённом runtime master обычный прогон дал 10/10, соседний параллельный
набор с четырьмя workers — 75/75. Это не доказательство отсутствия гонки.
Контролируемый probe удержал настоящий prefetch на asyncio.Event, не добавляя
sleep: реальный сокращённый select deadline завершил ASGI request с 409;
оба зарегистрированных авторизованных сокета сохранились, close не был достигнут.
После этого исходный тест воспроизвёл тот же TimeoutError в legacy и experimental
(2 RED). Таким образом доказан ложный отказ теста на корректном early-expiry
пути. Infrastructure flake и нарушение production retirement fence не заявляются;
нагрузка и точная фаза исходного CI остаются неизвестны.

### Изменение только тестовой синхронизации

- В F03 scenario сохранён original production operation с общим select budget
  10 s. Observation timeout 2 s и individual close timeout 2 s не изменены.
- Внутри original operation используется test-owned `asyncio.timeout(None)`;
  до наблюдаемого входа в зависший close он не активен. Для deadline-варианта
  после `entered` вызывается `reschedule(loop.time())`: expiry распространяется
  через close и обрабатывается прежним production TimeoutError → 409 path.
- Cancelled-вариант отменяет реальную ASGI task после того же barrier;
  дополнительный assertion подтверждает, что это внешняя отмена, не expiry.
- Все прежние DB/seq, ACL, retirement, transient cleanup, session и fresh
  connection assertions сохранены. Новый regression отдельно проверяет реальный
  early deadline до retirement: 409, отсутствие close, сохранённые registration,
  active pointer/generation, DB, pending grants и действительная сессия.
- Числовой select budget и реальный global expiry остаются в неизменённых
  `test_campaign_lifecycle.py` tests. F03 scenario проверяет отказ именно после
  retirement, а не скорость подготовки окружения.

Финальные проверки: retirement suite serial — **12/12 PASS**; вместе с неизменёнными
lifecycle/delivery tests, `-n 4 --dist load` — **77/77 PASS**, оба visibility modes.
Markdown links и `git diff --check` PASS. Точный recovery HEAD и новые CI runs
фиксируются в Draft PR.
Runtime, workflows, dependencies, timeouts production и критерии приёмки не меняются.
Поэтому принятые frontend/build/Chromium/Windows/storage проверки локально повторно
не запускаются. Новый Fast CI относится к recovery HEAD; завершение PB-11 требует
независимого review recovery и последующей успешной квалификации master.
Issue #52 остаётся OPEN, Roadmap не получает DONE. PB-20 не начинается.
