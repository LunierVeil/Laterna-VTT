# PB-12B2 — Correction 01

BASE: `05c07de193d123552fa4a43dda34f6f4eca86fb7`.
Previous HEAD: `e733b8fd735d099e1a1e53c117041382d7c3794f`.
PR #118 остаётся Draft. Архитектура и принятый B1 не пересматриваются.

## RED и исправления

### F01 — drained transfer и security purge

Реальный Chromium до исправления: assertion
`authorization downgrade requires security purge`, actual **1005**, expected **1013**.
Очередь полностью доставлена через наблюдаемый chat barrier на обеих вкладках;
затем реальная GM transfer и удержанный reconnect. Это отдельный сценарий от
принятой защиты stale queued DTO.

Transfer теперь передаёт флаг security downgrade существующей адресной
публикации. Только transport пользователя, утратившего owner tier, закрывается
через принятый `Delivery.fail(1013)`. Таким образом принятый frontend lifecycle
очищает store, sheet, selection, stage projections и caches до reconnect.
Обычные snapshot/reconnect и AccessStamp/actual-send fence не ослаблены.
Свежий transport не закрывается повторно без новой потери доступа.

Новый [Chromium regression](../../web/tests/browser/network.test.mjs):
`PB12B2 F01: drained ownership transfer purges private instances before reconnect`.
Четыре варианта: full revoke / owner→reader × owned_by_previous / none;
каждый на двух вкладках. До transfer: HP=17, Temp HP=4, resource=2, slot=1,
открытый owner sheet и selected token. До разрешения reconnect: код 1013,
пустые characters/stage, закрытый sheet, снятая selection, удалённый combat.
После reconnect: HP/instance state скрыты; Character отсутствует или возвращён
только reader whitelist без owner notes. Существующий backend multi-tab тест
ожидает security close; assertions адресности и отсутствия ID leak сохранены.

### F02 — natural gameplay grant expiry

Реальные уже подключённые WS до исправления: после управляемого скачка серверного
времени и notifier tick `permissions.updated` отсутствовал (0 вместо 1).

В существующем transport хранится один последний queued permissions witness.
Текущий expiry notifier сравнивает его с digest свежей recipient-aware проекции
и ставит `permissions.updated` только при изменении. Tracking привязан к уже
существующему lifecycle transport и удаляется вместе с ним. Нет отдельного
scheduler, неограниченного реестра или временного окна поиска истечений.
Actual-send digest проверяется прежним свежим guard.

`gameplay_permissions` и `companion_basis` используют один evaluation timestamp;
поиск подходящего once имеет явный контролируемый отказ вместо StopIteration.
Последующий conditional consume по-прежнему проверяет актуальное время.

Тесты в [test_pb12b2_correction01.py](../../server/tests/test_pb12b2_correction01.py):

- `test_connected_gameplay_expiry_updates_all_tabs_once`: оба grant kinds,
  две вкладки, задержанный tick, повторный tick без лишних frames.
- `test_connected_expiry_preserves_alternative_bases_without_extra_frames`:
  оба kinds × отсутствие альтернативы / другой grant / campaign allow /
  individual allow / individual deny. Неизменившиеся permissions не публикуются.
- `test_companion_evaluation_crossing_expiry_is_coherent_and_refuses_safely`:
  часы переходят границу между потенциальными чтениями; одна оценка времени,
  затем контролируемый отказ без RuntimeError.

### F03 — metadata активного combat

До исправления реальная transfer A→B оставляла прежний owner_id CombatEntry
в свежей REST projection, несмотря на обновлённый Token.owner_id.

Transfer обновляет metadata через существующий `_refresh_entries` для связанных
сцен и сохраняет JSON без `_save_combat`: нет сортировки, броска или продвижения
хода. Entry/token UUID, init, roll, round, current и порядок сохранены.

`test_active_combat_transfer_preserves_state_and_updates_owner` проверяет реальный
активный бой A→B→GM для обоих scopes. Scope none сохраняет именно фактического
владельца токена A. Свежие REST и WS snapshot согласованы. Точно сравниваются
Token HP/state_json (Temp HP/resources/slots), Character data/id, Token id/scene,
scene seq и остальные поля combat.

## Квалификация

Целевой Green: **54 passed**, без setup/teardown ошибок, 20.80 s.
Отдельный Chromium Green: **1/1 PASS**, все четыре варианта и две вкладки.
Первый Chromium setup с подставным resource ID был отклонён каноническим guard;
fixture исправлен на `character.list` до получения поведенческого RED.
Первый scope=none fixture выбирал последнюю строку сортированного combat;
исправлен выбор по Entry ID и отдельная начальная установка активного боя.
Две промежуточные backend проверки имели teardown errors (database locked / HOLD)
после assertions и не считаются PASS. Fixture теперь использует принятый CI01
receipt draining под admission до закрытия WS и restoration под lifecycle.

Плановый цикл: scripts unittest, полный backend pytest, frontend tests,
TypeScript/Vite, Chromium auth/sheets/tokens и git diff --check.
Один плановый цикл завершён:

| Проверка | Результат |
| --- | --- |
| Scripts unittest | 54 PASS |
| Complete backend pytest | **1490 passed, 2 skipped**, 93 warnings, 232.32 s |
| Frontend tests | 29/29 test files PASS |
| TypeScript + Vite build | PASS; только существующее chunk-size advisory |
| Chromium auth | 6/6 PASS |
| Chromium sheets | 9/9 PASS |
| Chromium tokens | 7/7 PASS |
| git diff --check | PASS |

Оба backend skips — прежние real-mount durability gates:
`test_real_mount_produces_fenced_target`, `test_real_linux_mount_and_durability`.
Локальная файловая система не поддерживает gate долговечности. Других skips,
failures или setup/teardown errors в плановом цикле нет. Python локально 3.14;
финальная Python 3.12 / PR test-merge квалификация остаётся в CI и review.

Inventory: **44 основных сценария + 9 HTTP UUID executions**. Добавлена ровно
одна identity; независимый total assertion обновлён 43→44. Identities,
completeness, SHA/attempt/required gate и количество CI jobs сохранены.

Новых зависимостей, миграций, lock/state managers нет. Private repository и
production DataHome не изменяются; master остаётся BASE. Issue #53 не закрывается.
Full workflow_dispatch не является финальной квалификацией PR test merge.
