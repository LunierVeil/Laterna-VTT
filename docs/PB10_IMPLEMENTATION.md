# PB-10 — реализация и приёмка

**Кандидат в Draft PR #106; production review reviewed HEAD — CHANGES REQUIRED.** Issue #51
остаётся OPEN. PB-11 и PB-12 не входят в изменение.
Повторный review `2a2a263cf4adf8c3c3e994774251cefee59a966a`: F01 и первоначальный
F02 закрыты; требуется F03. Дополнительные изменения migrations/public restore
по результатам этого review не требуются.

Основание: [утверждённая спецификация](PB10_CAMPAIGN_CONTEXT.md),
[Issue #51](https://github.com/LunierVeil/Laterna-VTT/issues/51),
master `ba0209501a75445aec930d8a7792be97eccd0799`.
В задании владельца принято независимое scope review точного HEAD
`d6b64ac0260ad80e3c2bbca242558cb32d377a15`: R01–R05 закрыты на уровне проекта,
разрешены итерации II–V. Это одобрение проекта, а не новых production-изменений.

## Решения владельца при реализации

| ID | Статус и источник | Контракт |
| --- | --- | --- |
| D01–D08 | APPROVED, 01.12.2026; сохранены в разделе 12 спецификации | Campaign-local User, отдельное owner-полномочие, явный GM новой кампании, metadata/list/select неактивных кампаний, bounded online fence, offline выбор, безопасный inactive login/invite, persisted FoW и очистка transient |
| D09 | APPROVED, явный ответ владельца: «Привязать AuthSession к generation, сохранить хеши» | Новое nullable поле только в дочерней revision. Старый bearer не оживает при A→B→A даже с узнанной текущей generation; для игры нужен новый вход |
| D10 | APPROVED, явный ответ владельца: «Да, отзывать сессии при явном restore» | Public restore сохраняет хеши и игровые данные, обнуляет AuthSession.generation и завершает OwnerSession. В Alpha/0001 без generation истекает существующий срок сессии. Внутренние crash recovery/rebind/upgrade копии остаются точными |

OPEN-решения будущих PB не повышаются до APPROVED. Числа deadlines, код
и реализация миграционного перехода являются проверяемым кандидатом этого PR.

## Изменённые контракты

- `0002_campaign_context` — единственная дочерняя revision неизменённой
  `0001_alpha_baseline`. Singleton InstanceState хранит выбранную кампанию и
  generation; OwnerSession независима от игровых User. Session.generation
  привязывает игровой вход к конкретной активации кампании.
- Resolver перечитывает session/user/membership/active state/generation.
  Проверки обязательны в legacy и experimental. Родительские UUID, ownership,
  folder/character/token и JSON combat references не дают доступа к другой кампании.
- `/api/bootstrap` возвращает только opaque campaign UUID, generation и
  сессионный CSRF nonce. Это precondition, не полномочие. Защищённые REST/media
  требуют `X-Laterna-Campaign-Id` + `X-Laterna-Campaign-Generation` или query
  `campaign_id` + `generation` для загрузчиков медиа. Отсутствие — 428,
  stale при актуальном membership — 409; недействительный principal отклоняется
  прежде сравнения клиентского значения.
- Изменяющий HTTP требует разрешённый Origin и CSRF. Preauth login/invite
  использует JSON + `X-Laterna-Request: 1`. Owner использует отдельный nonce,
  host-only HttpOnly SameSite=Strict cookie, Secure при HTTPS; срок 1800 секунд,
  серверные expiry, rotation, logout и revoke. Cookie/клиентский флаг GM не
  повышают полномочия. Лимит перебора ключа общий с прежним входом по ключу ГМ.
- Owner API: `/api/instance/session`, `/login`, `/logout`, `/revoke`;
  `/api/campaigns` list/create и `/{id}/select`. Create атомарно создаёт
  кампанию, сцену и явно заданного GM. Owner видит только metadata неактивных
  кампаний, не их игровой контент.
- WS handshake несёт ожидаемую пару в query. Сервер заново проверяет её после
  admission. Только snapshot/campaign получают дополнительные campaign metadata;
  прежние команды, события, seq/cmd_id/base_seq, D&D 2014/mob сохранены.
- Один существующий campaign lock: lifecycle → scene → DB → commit → publish.
  Внутренний nested вызов использует admission только своего asyncio task;
  публичный reentry отвергается. Суммарное ожидание обычных locks — 2 секунды,
  select admission — 5; операция — 30 секунд, select — 10, send — прежние 5.
  HTTP admission охватывает body/stream/upload. Cancellation не оставляет
  разрешённый detached commit. Неопределённое подтверждение commit закрывает
  admission состоянием HOLD до остановки и проверки экземпляра.
- Switch закрывает старые sockets, очищает pending uploads, preview/readers,
  temporary light и undo, затем атомарно меняет pointer/generation. SQLite FoW,
  сцены, листы и instance HP сохраняются. При потерянном HTTP-ответе UI заново
  читает metadata; изменение не повторяется автоматически.
- Клиент использует единственный Zustand store. Смена identity/pair атомарно
  сбрасывает приватную проекцию; синхронный epoch отменяет fetch, retry, старые
  frames и optimistic rollback до React cleanup. Snapshot сохраняет проверенную
  pair identity. GM scene key разделён по campaign UUID. Pixi владеет ресурсами
  конкретного stage, прекращает старые callbacks и выгружает завершённые загрузки
  при уничтожении. Owner context хранится отдельно; новый игровой вход явный.

## Offline переход и восстановление

Не запускать команды над живым сервером. В рамках разработки используются
только изолированные synthetic fixtures. Следующие команды описывают
разрешённый владельцу эксплуатационный путь, а не автоматически выполненную
миграцию пользовательского стола.

Alpha по-прежнему проходит прежний copy upgrade → `0001`, с сохранением Alpha
и явной activation. PB-10 runtime не запускает игру над Alpha либо `0001`.
После остановки `0001` выполняется конкретный переход на новую копию:

```bash
python -m app.migration_cli prepare-beta --source /absolute/Beta0001 --destination /absolute/PB10
python -m app.migration_cli status
python -m app.migration_cli activate
python -m app.migration_cli select
```

На Linux команды выше запускаются из `server` Python-интерпретатором этой
установки. На Windows embedded Python использует изолированный `._pth`;
из корня распакованного ZIP явно подключить `server`:

```powershell
$Entry = "import sys; sys.path.insert(0, 'server'); from app.migration_cli import main; raise SystemExit(main())"
& .\python\python.exe -X utf8 -c $Entry prepare-beta --source 'C:\Beta0001' --destination 'C:\PB10Data'
& .\python\python.exe -X utf8 -c $Entry status
& .\python\python.exe -X utf8 -c $Entry activate
& .\python\python.exe -X utf8 -c $Entry select
```

Указать реальные абсолютные пути, остановить прежний runtime и сохранить
внешнюю регистрацию установки. Не удалять её ради запуска нового ZIP.
Инструкции PB-10 включены в Windows ZIP и проверяются package smoke.

При нескольких старых Campaign первая команда отказывает до fence/копирования
и показывает локальному оператору только UUID/имена. Повторить с явным
`--campaign UUID`. Не выбирать стол через SQL LIMIT 1.

Сохраняются проверяемый backup, receipt/fence, identity/lock проверки,
private staging и **тот же единственный `activation.json`**. Parent evidence
предыдущего Alpha→0001 сохраняет его retirement; не разрешает runtime и не
заменяет текущую activation. Нет отдельного cutover либо обхода lost-registration
HOLD. Отказ/ENOSPC оставляет исходник; повтор использует проверенную отмену
и новую цель. Старые схемы backup проверяются по собственному точному каталогу,
а не по новой ORM. Новые known catalog и active state проверяются до seed.

Public restore D10 выполняет отзыв внутри staging до публикации и повторно
проверяет защищённые данные. После воспроизведённой потери каталога restore
при hard power-off добавлены существующие PB-08 file/directory barriers для
скопированных файлов и целевого parent; повтор на ext4/Btrfs/XFS — PASS. Backup/источник неизменны. Selected campaign/gen,
User/password/token hashes, UUID, листы, HP, FoW, медиа и ключ сохраняются.
При exact recovery/rebind сессии не переписываются. Нельзя подменять recovery
публичным restore, поскольку их утверждённые правила сессий различаются.

Windows сохраняет runtime **PERSIST + EXTRA**, cold/hot sidecar preflight и
прежние directory barriers. Инициализация новой SQLite теперь использует
атомарный seed/revision writer также на Windows с PERSIST + EXTRA.
Полная матрица PB-08 не повторяется автоматически; целевые повторы описаны ниже.

## Трассировка приёмки T01–T36

Нумерация и исходные критерии [раздела 9 спецификации](PB10_CAMPAIGN_CONTEXT.md#10-матрица-тестов)
сохраняются. Здесь перечислены исполняемые проверки; suite результат относится
к проверенному дереву, а CI — только к точному SHA своего run.

| ID | Исполняемые проверки и наблюдаемые гарантии |
| --- | --- |
| T01 | [management](../server/tests/test_campaign_management.py): Unicode/валидация create, отдельный GM и rollback после flush при ошибке аккаунта |
| T02 | management + [isolation](../server/tests/test_campaign_isolation.py): list только owner, обычный GM не перечисляет кампании |
| T03 | management/context/isolation: A/B/C, singleton pointer, no-op select без лишней generation |
| T04 | management concurrent select: два HTTP со старой парой; один success, другой stale, один новый pointer/gen |
| T05 | context + isolation + прежние [handlers](../server/tests/test_handlers.py): подставленные ID/роль не создают authority |
| T06 | isolation + [PB-02](../server/tests/test_pb02_projection.py): чужие сцена/preview/media — 404, private/no-store, отсутствие содержимого B |
| T07 | context + [auth boundary](../server/tests/test_auth_session_boundary.py) + PB-02: inactive, expiry/revoke/removed principal и свежая роль |
| T08 | isolation + handlers: foreign token/wall/folder/character/owner, включая повреждённые Character.owner_id, active_scene_id и foreign folder/reset-user UUID в каталоге; нет DTO и изменения DB/seq |
| T09 | isolation: foreign combat token JSON даёт fail-closed, без name/HP B |
| T10 | isolation + handlers: scoped bulk detach и отказ при повреждённых cross references; B и seq неизменны |
| T11 | isolation + [invites](../server/tests/test_handlers.py): inactive invite/info/reset и отсутствие membership/data leak |
| T12 | isolation + PB-02 в обоих режимах: чужой handshake без snapshot/join/fanout |
| T13 | isolation + handlers: закрытие реальных WS после switch, прежний binding не пишет новую кампанию |
| T14 | [lifecycle](../server/tests/test_campaign_lifecycle.py) + PB-02 публикационные barriers: serialization lock/commit/send, проверки до отправки |
| T15 | context/isolation + [frontend context](../web/tests/campaign-context.test.ts): A→B→A cookie/hash, delayed handshake, DTO и retry |
| T16 | [gameplay projection](../server/tests/test_gameplay_projection.py) + PB-02: delayed LOS/recipient/projection и fresh publication |
| T17 | lifecycle: stalled HTTP/media/upload против select, bounded admission и отсутствие detached write |
| T18 | isolation + PB-02/media regressions: original/preview/pending/grant и безопасные attachment references в обоих режимах |
| T19 | isolation + handlers + [browser auth](../web/tests/browser/auth.test.mjs): persisted сцены/листы/HP/FoW, transient cleanup и новый вход |
| T20 | [upgrade](../server/tests/test_campaign_upgrade.py) + [Alpha](../server/tests/test_alpha_upgrade.py) + qualification harness: Alpha→0001→PB10, UUID/данные/ключ/медиа и retained sources |
| T21 | context/upgrade + [preflight](../server/tests/test_storage_preflight.py): unknown/drift/corrupt HOLD, неоднозначность до fence, explicit UUID |
| T22 | upgrade + [gate](../server/tests/test_pre_upgrade.py)/[cutover](../server/tests/test_offline_cutover.py) + VM checkpoints: отказ staging/публикации/activation, исходники сохранены |
| T23 | context/isolation + qualification restart: persisted pointer/gen после запуска, новый handshake |
| T24 | [backup](../server/tests/test_instance_backup.py), [restore](../server/tests/test_campaign_restore.py), harness: атомарный snapshot, selected state, сохранность и D10 |
| T25 | полный backend + [socket](../web/tests/socket.test.ts) + Chromium: D&D/mob/seq/cmd_id/base_seq/reconnect |
| T26 | backend/frontend/typecheck/build, Chromium inventory, Fast CI и Windows candidate; точные SHA фиксируются в PR и evidence |
| T27 | management/restore: owner expiry/rotation/logout/replay, retained hashes при restore |
| T28 | management/isolation + browser auth: GM-to-owner escalation/owner-to-gameplay запрещены, Origin/CSRF проверены |
| T29 | isolation + lifecycle + frontend context: missing/stale precondition и delayed A→B→A, без DTO/write/публикации |
| T30 | lifecycle + PB-02 + auth boundary: revoke/logout и publication порядок, отсутствие выдачи после revoke commit |
| T31 | lifecycle: public reentry, обратный lock order, nested внутри одного task, bounded scene lock |
| T32 | lifecycle + socket: stalled body/upload/media/send, deadline/cancellation и отсутствие старого retry |
| T33 | upgrade/restore/preflight + VM evidence: child revision, прежняя 0001, known catalog, PERSIST + EXTRA, recovery/rebind |
| T34 | lifecycle + browser owner UI: известный rollback после disconnect, uncertain commit HOLD, lost successful response через metadata |
| T35 | frontend context/session-loading/socket + browser owner: нет старого Zustand/cached DTO/rollback/retry/Pixi, campaign-specific storage keys |
| T36 | context/upgrade/isolation + browser owner: explicit offline выбор, безопасные inactive входы, сохранение игровых данных при возврате |

## Проверки и платформенные доказательства

Локальный immutable baseline принятого `d6b64ac…`: 1126 passed, 2 skipped.
Red исходного Campaign Lookup подтверждён на отдельной копии этого дерева.
Новые Red дополнительно воспроизвели старый WS retry после epoch и выдачу
foreign owner UUID из повреждённого Character; соответствующие Green пройдены.

В рабочем дереве подтверждены backend 1181 passed / 2 skipped (xdist loadfile,
4 workers), frontend 143 passed, typecheck/build, 39 основных Chromium cases
и восемь HTTP UUID cases, 58 служебных unittest. Browser inventory увеличен
на один owner/campaign testcase; прежние 38 и восемь HTTP проверок сохранены.
Добавлено 55 backend case, 7 frontend unit cases и один Chromium case;
прежние проверки сохранены. T19/T24 дополнительно проверяют непустой FoW,
whole-instance A/B/C restore и реально загруженную/уничтоженную GPU texture.
[Fast CI60205dd](https://github.com/LunierVeil/Laterna-VTT/actions/runs/46605916738)
и [Windows candidate60205dd](https://github.com/LunierVeil/Laterna-VTT/actions/runs/46605979712)
успешны: Full CI required, package smoke и standard-user NTFS qualification,
publish=false. Проверки последнего HEAD публикуются в описании PR;
исторический run не выдаётся за CI нового SHA.

[PB-10 qualification harness](../scripts/pb10-qualification.py) переиспользует
[PB-08 harness](../scripts/pb08c-qualification.py), не добавляет production hooks.
[VM controller](../scripts/pb10-vm-matrix.py) автоматизирует существующие KVM ВМ.
Требуются фиксированный NTFS, standard user, Profile/Portable; Ubuntu ext4,
Btrfs и XFS. Reboot — реальный reboot гостя с новым boot ID, power-off — QMP
stop/quit гипервизора с новым запуском. SIGKILL backend не считается power loss.

Windows: source fence, child DDL/revision, до/после target publication,
до/после activation, confirmed-write, recovery, после explicit restore;
reboot + power-off, ещё два независимых confirmed-write hard-off на каждый
режим. Linux: DDL, target publication, activation, confirmed-write, recovery,
explicit restore; reboot + power-off на каждой из трёх FS.

Confirmed-write checkpoint находится сразу после успешного production
`campaign_lifecycle.commit(SessionLocal)` при живом lifespan. В одной транзакции
подтверждаются игровая запись, Session.generation и singleton generation.
Восстановление проверяет record/hash/gen, UUID/scene/sheet/media/key, integrity/FK,
исходники и отсутствие seed/fallback. Для restore отдельно проверяются сохранённые
hashes и отозванные права; backup не изменён.

Матрица завершена: Windows Profile22 + Portable22, Linux36 и шесть целевых
Portable повторов настоящего CI ZIP — PASS. Разные source snapshots, их точный
diff, boot IDs, source hashes и исходные Red/незавершённые попытки сохранены в
[обезличенном evidence](PB10_QUALIFICATION_EVIDENCE.md).
Source qualification применяется к совпадающим storage/commit files.
После неё отдельно закрыт T08 parent guard (S5): восемь Red→Green сценариев
запрещают foreign active_scene_id перед DTO/login/select и foreign parent UUID
в каталоге. Изменены
только read/parent checks; storage, lifespan, схема и commit неизменны.
Полный backend 1181/2, профильный Chromium auth/network/smoke — 4 passed;
новый exact-HEAD CI указан в PR. Повтор VM по неизменным инвариантам не требуется.
Проверки production-кода не являются независимым APPROVED. До такого review
PR остаётся Draft; Ready/merge/закрытие #51 запрещены текущим заданием.


## Production review remediation F01–F02 — 05.12.2026

Исправления относительно reviewed HEAD
`d70d331964b2af38e060d70164e3ea27bb8aa9b8`, base
`ba0209501a75445aec930d8a7792be97eccd0799`. D01–D10 и исходная матрица
T01–T36 не изменены. Ниже — проверки remediation дерева; результаты выше
относятся к предыдущим срезам. Полный SHA опубликованного кандидата, новые
Fast CI/Windows run IDs, attempt, event и результаты фиксируются в
[описании PR #106](https://github.com/LunierVeil/Laterna-VTT/pull/106).

**F01.** Актуальный `auth_required` сбрасывает CampaignContext до повторного
входа и очищает private projection через существующий bridge/reset.
`409 stale_context` обрабатывается также для login/GM/invite/info/accept;
password 401 остаётся обычным отказом preauth и не сбрасывает свежие metadata.
Ни login, ни invite/reset, ни mutation автоматически не повторяются. Следующая
явная попытка получает bootstrap. После чтения тела 409 epoch проверяется
повторно; GM login проверяет transport epoch после чтения собственного DTO.
`Login.post` уже содержит такой guard и сохранён. Owner cookie/CSRF и owner UI
не зависят от gameplay reset; серверные guards не менялись.

**F02.** Все сетевые close в main/hub используют inline `Hub.close` с
индивидуальным timeout 2 секунды. Прямые `auth_required` sends используют
существующий bounded hub send. `kick` снимает всех выбранных получателей с
fanout до первого await. Отмена вызывающей задачи распространяется и завершает
send inline; она сама по себе не отзывает другого авторизованного получателя.
Guard denial, ошибка транспорта и собственный send timeout продолжают удалять
peer и published caches. Общий select budget остаётся 10 секунд; нет
create_task/shield для send/close/commit. Прежние commit/uncertain/HOLD,
известный rollback и lost-response recovery сохранены.

### Red → Green и трассировка

Red воспроизведён до правок production-кода, а окончательные unit/backend
регрессии дополнительно выполнены на изолированной `git archive` копии reviewed
SHA с новыми тестами. Исправление отмены чужого fanout дополнительно имеет
отдельный Red на промежуточном remediation SHA `532415185f19e1fd3ba11bdc364706fc3824354d`. Использовались только синтетические DB/uploads/ключи.

| Проверка | Red на reviewed SHA | Green remediation | Критерии |
| --- | --- | --- | --- |
| `node web/tests/campaign-context.test.ts` | 5 failures: четыре stale preauth сохраняют A7, поздний stale body не отвергается | 10 passed; без replay, password distinction, новый epoch сохранён | T15, T35–T36 |
| `node web/tests/session-connection.test.ts` | auth_required оставляет старый context | 8 passed; Zustand и transport очищены | T15, T35 |
| `node web/tests/session-access.test.ts` | поздний GM setup callback применён после transport invalidation | 4 passed; callback/session не применяются | T35 |
| `pytest server/tests/test_campaign_lifecycle.py -k 'kick_' -q` | 6 failures в legacy/experimental: select busy вместо success и оставшийся peer после deadline/cancel | 6 passed; два зависших close завершаются примерно за 4 секунды, select commit успешен; отмена/deadline до commit сохраняет pointer/gen/seq | T14, T17, T30–T32, T34 |
| `pytest server/tests/test_campaign_lifecycle.py -k cancelled_fanout -q` | 2 failures на `5324151`: отмена чужого presence fanout ошибочно отзывает живого peer | 2 passed; propagation/inline completion, peer/caches сохранены, следующий chat проходит свежий production guard | T30–T32 |
| `npm --prefix web run test:browser -- --suite auth` | 1 passed / 1 failed: отдельный player получил auth_required, но transport context не очищен | 2 passed; сохранены все прежние assertions | T15, T19, T24, T35–T36 |

Chromium использует независимые owner/GM и player contexts с разными cookie jars.
A→B, явный игровой вход в B без reload, B→C→A, отказ старой B-сессии и новый
явный вход в A проверены. Между C→A игрок уже находится на login screen со
старой metadata: первая попытка получает 409, без replay, следующая — 200.
Проверены пустой Zustand/transport, уничтоженный Pixi/media, отсутствие owner
эскалации. Реальный ответ A удержан после завершения HTTP и освобождён после
входа B с игнорированием abort; его DTO отвергнут epoch guard. Для старого
SceneSocket удержана optimistic command и запланирован retry; поздние error/
character frames реального app socket и отдельного transport не применяются,
rollback не вызывается, новый socket после B не создаётся старым retry.

Полный backend: **1189 passed, 2 skipped** (`-n 4 --dist loadfile`);
frontend: **149 passed**; `npm --prefix web run build` (включая typecheck) PASS;
scripts unittest: **58 passed**. Полный локальный Chromium: **39 passed**,
HTTP UUID: **8 passed**; окончательный усиленный auth: **2 passed**.
Изменён существующий PB10 testcase, inventory/counts/gates не ослаблены.
Результаты групп точного опубликованного HEAD приведены в PR вместе с CI.
Markdown links: 727 PASS; fences, исходная T01–T36, inventory и
`git diff --check` PASS. На этапе F01–F02 изменено 11 файлов remediation; PR inventory до F03 — 99:

```text
docs/PB10_IMPLEMENTATION.md
server/app/hub.py
server/app/main.py
server/tests/test_campaign_lifecycle.py
web/src/app/session/access.ts
web/src/app/session/useSceneConnection.ts
web/src/shared/api/campaign-context.ts
web/tests/browser/auth.test.mjs
web/tests/campaign-context.test.ts
web/tests/session-access.test.ts
web/tests/session-connection.test.ts
```

Первый exact-HEAD CI выявил регрессию промежуточного `5324151`:
[Windows candidate47454821508](https://github.com/LunierVeil/Laterna-VTT/actions/runs/47454821508),
attempt 1: 1188 passed / 1 failed / 2 skipped; `test_dice_menu_results_two_clients_and_history[12]`
не получил player chat после закрытия соседнего сокета. Семь Chromium groups
прошли, но gate failed, package/native qualification skipped.
[Fast push47454791086](https://github.com/LunierVeil/Laterna-VTT/actions/runs/47454791086)
отменён по 15-минутному deadline backend; он не считается success.
Диагноз: добавленный cleanup при произвольном `CancelledError` принимал отмену
задачи чужого presence fanout за отказ получателя. Механизм подтверждён
детерминированной регрессией; точный исходный CI interleaving локально не
воспроизведён. Этот cleanup удалён;
существующие dice assertions и все семь параметров сохранены. Детерминированная
регрессия использует реальный actor/recipient guard и проверяет следующую выдачу.
После исправления lifecycle/hub/handlers — 83 passed, включая все семь dice
параметров без изменения assertions; полный backend повторён — 1189 passed /
2 skipped; Chromium auth/network/smoke повторён — 4 passed. Первичный отказ
сохраняется как evidence, новый полный CI запускается отдельно.

Внутренние `backend_review`, `frontend_review`, `architecture` проверили diff;
найденные пробелы закрыты тестами caller cancellation и Chromium late DTO/rollback/retry.
Итоговые отчёты и привязка к опубликованному HEAD передаются вместе с PR.
Они не заменяют независимое production review.

### Qualification и stop gate

По §7.2 повтор VM reboot/hard power-off для этого diff не требуется:
SQLite/Python/VFS, journal/synchronous, flush/commit/HOLD, lifespan,
storage locks/lease, NTFS publication, sidecar preflight, receipt/fence/
activation/recovery/rebind не менялись. Изменены только frontend epoch/reset и
ожидания сетевого send/close/очистка recipients. Историческая S1–S5 VM evidence
сохраняет свои source hashes и не объявляется новым VM прогоном. Новый Windows
candidate запускается на полном новом HEAD с `publish=false` и
`pb08c_qualification=true`, включая native Profile/Portable synthetic qualification.

PR #106 остаётся Draft, Issue #51 OPEN, master не изменяется; Ready/merge,
PB-11/PB-12 не выполняются. Следующий шаг — повторное независимое production
review нового полного HEAD.

## Targeted production remediation F03 — 05.12.2026

Reviewed HEAD: `2a2a263cf4adf8c3c3e994774251cefee59a966a`, base master
`ba0209501a75445aec930d8a7792be97eccd0799`. Независимый verdict — CHANGES REQUIRED.
F01 и первоначальный F02 закрыты повторным review. D01–D10 и исходные T01–T36
не меняются. Полный новый HEAD, exact-HEAD CI run IDs/attempt/event и итоговые
результаты записаны в [PR #106](https://github.com/LunierVeil/Laterna-VTT/pull/106).

### Воспроизведение и минимальное исправление

На reviewed HEAD после failed select A→B прежняя cookie/session остаётся
действительной в A7. `kick` снимает два реальных WebSocket с hub, но первый
close зависает; deadline/cancellation до commit оставляет второй физически
открытым. Production `handle_raw` принимал от него `scene.update` (включая seq)
и `character.create`. Нарушение подтверждено DB dump diff в legacy и experimental,
с настоящими server WebSocket/Actor из production handshake и действительной
сессией, а не заведомо невалидным Actor.

В существующий Hub добавлен только read-предикат регистрации точной пары
socket/scene/actor. `handle_raw` проверяет его под существующим lifecycle admission
до parsing/dispatch/mutation вместе с прежним `current(db, actor, scene_id)`.
Проверки session/campaign/generation/scene и проверки перед commit остаются.
Retired transport получает canonical auth_required и bounded close, но cookie не
отзывается глобально: новая авторизованная transport connection в прежней A
работает после failed select. Отмена чужого fanout не исключает здорового peer.
Все оставшиеся прямые network send/close в `command_dispatch.py` заменены
существующими hub helpers: send 5s, close 2s, общий select 10s сохранён.

Для select используется узкий `before_close` callback существующего `kick`:
**prefetch scene IDs → retire всех → clear transient → send/close → прежний commit**.
Тот же чистый SQL read перенесён из cleanup в router до retirement, под тем же
admission и на уже открытом session. После retirement в cleanup нет DB read;
preview-end для снятых readers отвергается `hub.send` до guard/network await.
Остальные preview maps, fog undo, временный свет и pending grants очищаются
синхронно. Это свойство конкретного production callback, не гарантия для любых
асинхронных callbacks. Отмена prefetch происходит до retirement и сохраняет
работающие connections/transient; отмена первого close видит уже завершённый
cleanup. Новых connection managers, queues, таблиц или протоколов нет.

### RED → GREEN, проверки и T01–T36

[Новая интеграционная регрессия](../server/tests/test_campaign_retired_socket.py)
использует real TestClient WebSocket handshakes и production ASGI select/router,
production dispatcher и recipient guards. Исходные данные полностью synthetic.

| Сценарий | Red | Green / гарантия | Трассировка |
| --- | --- | --- | --- |
| Два авторизованных WS в A; hung first close; deadline/cancel до commit; retired second отправляет scene/campaign mutation | 8 failures на reviewed SHA: DB/seq либо character table изменились | 8 passed: исходный DB dump/seq/A7 сохранены, session current=True, mutation отвергнута, private fanout отсутствует, fresh registered connection выполняет scene.update | T14, T17, T30–T32, T34–T36 |
| Transient cleanup после retirement | После одного inbound guard те же 8 cases всё ещё RED на retained preview maps | GREEN после retire→cleanup→close: previews/latest/last/closed, fog undo, visual settings и campaign pending grants пусты при отменённом select | T32, T34–T36 |
| Отмена реального prefetch await | 2 failures на reviewed SHA: retirement уже произошёл | 2 passed: peer зарегистрирован, DB/pointer/gen/pending unchanged, production DB dependency close завершён; дальнейшая команда того же WS успешна | T17, T31–T32, T34 |

Команды и состояния:

- Red: `server/.venv/bin/python -m pytest server/tests/test_campaign_retired_socket.py -q`
  на reviewed production code + новые tests: 8 поведенческих failures.
- Повтор Red окончательных 10 cases: `git archive` reviewed SHA в отдельную
  временную копию + новый test file; Python 3.12 pytest — 10 failures. Рабочий
  production diff при этом не откатывался.
- Green F03 + management + F02 lifecycle: 34 passed до дополнительных двух
  prefetch cases. Финальный F03 + gameplay-projection: 22 passed.
- Полный backend Python 3.12: **1199 passed / 2 skipped**; 10 новых cases.
  Frontend: **149 passed**; typecheck/production build PASS; scripts **58 passed**.
- Обязательный Chromium inventory — прежние **39 + 8 HTTP UUID**, без новых
  counts/gates. Финальный локальный полный повтор — **39 passed + 8 passed**;
  результаты exact-HEAD candidate публикуются отдельно в PR.
- Первичный Chromium full: 38 passed / 1 failed — `Alpha tools` desktop Alt-ping;
  отдельный неизменённый UI repeat: 3 passed. Исходный отказ не засчитывается
  как success; итоговый полный повтор и CI фиксируются отдельно в PR.
- Предварительные диагностические прогоны задерживались в TestClient shutdown
  после prefetch-cancellation: они не засчитываются как PASS. Стек указывает на
  `asyncio.runners._cancel_all_tasks` / blocking portal teardown. Production DB
  dependency close отдельно отслеживается assertion и завершается. Новые fixtures
  ждут полного окончания admitted publication после scene event перед teardown;
  ASGI receive выдаёт одно тело, затем отменяемое ожидание. Принудительный close
  чужой DB-сессии, sleeps, ослабление assertions или изменения runtime/storage
  не добавлены. Финальные полные backend repeats Python 3.12 и Python 3.14 —
  **1199 passed / 2 skipped** в каждом; candidate использует Python 3.12.

Два прежних fixture адаптированы к production contract без ослабления assertions:
management callback вызывает cleanup и проверяет непустые trusted scene IDs;
post-scene-lock auth test теперь регистрирует свой synthetic transport с
действительным actor и снимает его в finally. Все прежние checks/call counts
сохранены. F01 browser A→B→C→A и F02 caller-fanout cancellation остаются в
обязательных suites. Полная исходная матрица T01–T36 сохранена побайтно;
новые cases дополняют указанные критерии, не заменяют их.

F03 меняет 8 файлов:

```text
docs/PB10_IMPLEMENTATION.md
server/app/campaign_http.py
server/app/command_dispatch.py
server/app/hub.py
server/app/main.py
server/tests/test_campaign_management.py
server/tests/test_campaign_retired_socket.py
server/tests/test_gameplay_projection.py
```

### Qualification и остановка F03

Storage, migrations, backup/restore, activation authority, commit/flush/HOLD и
lifespan не менялись. Перенос того же read scene IDs и online transport/transient
cleanup не меняет долговечную публикацию или crash recovery. По §7.2 повтор VM
reboot/hypervisor power-loss не требуется. Новый Windows candidate запускается
на полном новом SHA с `publish=false`, `pb08c_qualification=true`, включая native
NTFS Profile/Portable. Историческая qualification сохраняет свои source hashes.

Внутренние backend/architecture review проверяют новый diff и точный HEAD;
это не независимое production approval. PR остаётся Draft, Issue #51 OPEN,
master без изменений; merge, REPO-01, PB-11/PB-12 и следующие PB не выполняются.

## Ограничения и состояние приёмки

- Один рабочий runtime и одна активная игровая кампания. Неактивные кампании
  дают owner только metadata/list/select; игровые роли между ними не переносятся.
- Существующий единый lifecycle lock сериализует операции, включая response
  body. Длинная операция может дать bounded busy; функциональные deadline/race
  проверки и Chromium пройдены. Отдельного количественного stress/SLA benchmark
  в этом PR нет; новые очереди и распределённая инфраструктура не вводятся.
- Старые клиенты без bootstrap/preconditions требуют обновления вместе с backend;
  новая схема не запускается прежними readers и не даёт fallback к Alpha/0001.
- Квалификация относится к перечисленным локальным FS/VM. Не заявляется
  физическое отключение питания хоста, поддержка network/cloud-sync storage,
  live editing неактивной кампании, PB-11 либо AccessPolicy PB-12.
- Известные воспроизведённые blockers в перечисленных сценариях закрыты тестами.
  Независимое production review точного нового HEAD остаётся обязательным;
  PB-10 не объявляется завершённым и Issue #51 не закрывается этим отчётом.

## Файлы кандидата

Полный [diff PR #106](https://github.com/LunierVeil/Laterna-VTT/pull/106/files)
содержит production, fixtures, клиентские adapters и документацию.
Ниже repository-relative inventory относительно проверенного master
`ba0209501a75445aec930d8a7792be97eccd0799` для этого кандидата.

```text
README.md
docs/ARCHITECTURE.md
docs/BETA_DECISIONS.md
docs/CI_CD.md
docs/PB06_BACKUP.md
docs/PB09A_BACKEND_MODULARITY.md
docs/PB10_CAMPAIGN_CONTEXT.md
docs/PB10_IMPLEMENTATION.md
docs/PB10_QUALIFICATION_EVIDENCE.md
docs/ROADMAP.md
docs/STATE_LIFECYCLE.md
docs/qualification/PB10_SOURCE_MANIFESTS.json
scripts/build-windows.ps1
scripts/pb10-qualification.py
scripts/pb10-vm-matrix.py
scripts/test-pb08c-standard-user.ps1
scripts/test-windows-package.ps1
scripts/tests/test_ci_structure.py
scripts/windows-datahome-smoke.py
server/app/alpha_upgrade.py
server/app/auth.py
server/app/auth_http.py
server/app/backup_cli.py
server/app/campaign_context.py
server/app/campaign_http.py
server/app/campaign_lifecycle.py
server/app/campaign_lookup.py
server/app/campaign_transport.py
server/app/command_dispatch.py
server/app/db.py
server/app/handlers.py
server/app/hub.py
server/app/instance_restore.py
server/app/main.py
server/app/media_access.py
server/app/migration_cli.py
server/app/migrations/env.py
server/app/migrations/versions/0002_campaign_context.py
server/app/models.py
server/app/offline_cutover.py
server/app/pre_upgrade.py
server/app/recipient_projection.py
server/app/roles.py
server/app/schema_catalog.py
server/app/schema_migrations.py
server/app/sessions.py
server/smoke_test.py
server/tests/conftest.py
server/tests/http_client.py
server/tests/test_alpha_upgrade.py
server/tests/test_auth_session_boundary.py
server/tests/test_automatic_backup.py
server/tests/test_backend_contracts.py
server/tests/test_backup_cli.py
server/tests/test_campaign_context.py
server/tests/test_campaign_isolation.py
server/tests/test_campaign_lifecycle.py
server/tests/test_campaign_management.py
server/tests/test_campaign_restore.py
server/tests/test_campaign_retired_socket.py
server/tests/test_campaign_upgrade.py
server/tests/test_gameplay_projection.py
server/tests/test_handlers.py
server/tests/test_instance_backup.py
server/tests/test_instance_restore.py
server/tests/test_pb00_baseline.py
server/tests/test_pb02_projection.py
server/tests/test_schema_migrations.py
server/tests/test_storage_preflight.py
web/src/app/App.tsx
web/src/app/session/access.ts
web/src/app/session/useCampaignScene.ts
web/src/app/session/useSceneConnection.ts
web/src/features/access/ui/Login.tsx
web/src/features/campaign-management/ui/CampaignManager.tsx
web/src/features/character-management/ui/SheetRow.tsx
web/src/features/scene-management/ui/ScenesPanel.tsx
web/src/features/scene-management/ui/VisualLightingSettings.tsx
web/src/pages/table/ui/TablePage.tsx
web/src/shared/api/campaign-context.ts
web/src/shared/api/protocol.ts
web/src/shared/api/scene-socket.ts
web/src/shared/api/upload.ts
web/src/state/bridge.ts
web/src/state/session.ts
web/src/systems/dnd5e/ui/CharacterCatalog.tsx
web/src/systems/dnd5e/ui/legacy/CharacterSheetView.tsx
web/src/widgets/scene-canvas/lib/stage.ts
web/src/widgets/table-header/ui/TopBar.tsx
web/tests/browser/auth.test.mjs
web/tests/browser/fixture.mjs
web/tests/browser/inventory.json
web/tests/browser/scenes.test.mjs
web/tests/browser/tokens.test.mjs
web/tests/campaign-context.test.ts
web/tests/session-access.test.ts
web/tests/session-connection.test.ts
web/tests/session-loading.test.ts
web/tests/upload.test.ts
web/tests/wall-lifecycle.test.ts
```
