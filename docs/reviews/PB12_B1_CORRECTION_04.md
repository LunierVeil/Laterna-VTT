# PB-12B1 — Correction 04: Pending Draft Reconciliation

PR [#117](https://github.com/LunierVeil/Laterna-VTT/pull/117), existing branch `agy/pb12b1-access-policy-core`.
BASE `ec77bc1115805c6fe29747208ab9ba8acc556bf5`.
Previous HEAD `ef1fb31a9de9768f9e1e824406dc6b2e1e48df62`;
qualified previous test merge `b407fe4c0de8f9b9174b5d22c32aef27aea37a62`.
The correction SHA and newly registered Fast/Full CI are in the PR handoff.

## F07 — детерминированное воспроизведение

На предыдущем HEAD реальный Chromium отправил `character.update` для скорости,
а fixture route добавил запрещённый для mob путь `slots.1.left` в ту же команду.
Это вызвало реальный серверный CommandError с исходным `cmd_id`, без изменения
backend implementation. WS остался connected, REST сохранил ходьбу 30, однако
локальный input показывал 90. RED assertion:
`rejected draft must reconcile to authoritative walking speed`, actual `'90'`,
expected `'30'`. Sleep-based race и подмена серверного отказа не использовались.

Корневая причина: boolean sheet action подтверждал dispatch, не acceptance.
Speed draft не был зарегистрирован в существующем rollback lifecycle SceneSocket.
Ошибка с `cmd_id` только показывала toast; canonical speed не менялся, поэтому
projection effect не мог удалить отвергнутый draft.

## Минимальная совместимая коррекция

- `SheetActions.set` принимает необязательный rollback callback. `sheet-actions`
  передаёт его через host; возвращаемый boolean остаётся признаком dispatch.
- `CharacterSheet` адаптирует callback к уже существующему `SceneSocket.send`
  optimistic/revert механизму. Локально запрещённый dispatch возвращает false.
- `MobSpeedEditor` передаёт очистку draft/pending values как rollback. Только
  matching command error либо lifecycle reset вызывает этот callback. Следующее
  изменение снова строится из canonical server state, не из отвергнутого ввода.
- Canonical DTO reconciles display, но не подтверждает command acceptance.
  Rollback registrations не снимаются по совпавшему значению DTO и не реагируют
  на посторонние ошибки. Wire format не меняется: Character DTO не содержит cmd_id.
- Поэтому неподтверждённые rollback registrations ограничены 64 existing pending
  entries. При исчерпании бюджета следующая такая Character-команда не отправляется:
  используется существующий authorized resync, rollback/reset и новый snapshot,
  без replay. Новый state manager, registry или optimistic framework не создан.

Быстрые walking/flying/hover edits и защита от более ранних projections сохранены.
Disconnect очищает pending state. Canonical `Character.data.speed` формат прежний.
Системный renderer по-прежнему не импортирует socket/store: callback проходит
через существующий Sheet port и connected host.

## Регрессионные доказательства

Существующий PB21B2 browser-сценарий расширен без изменения inventory/test name:

1. Сохранены успешные быстрые edits с удержанными server echoes и итоговая строка
   `30 фт, полёт 60 фт (парение)`.
2. Реальный speed mutation отклоняется сервером, пока WS остаётся connected.
3. До выдачи matching отказа unrelated error и unrelated canonical DTO не очищают
   draft и не считаются acknowledgement.
4. Matching отказ возвращает input к canonical walking 30; REST не изменён.
5. Следующее legitimate flying 70 сохраняет walking 30, исключая отвергнутое 90;
   затем исходная canonical строка восстанавливается.
6. Одна исходящая speed mutation удержана до сервера; disconnect очищает draft,
   authorized reconnect не повторяет её, REST остаётся canonical.
7. Все прежние PB21 assertions после speed section сохранены: resources, slots,
   independent instances, Temp HP, rest/recharge, reload и privacy.

Focused tests `sheet-actions.test.ts` и `socket.test.ts` проверяют callback wiring,
отказ локального dispatch, exact cmd_id, duplicate/unrelated errors, unrelated DTOs,
бюджет 64 и authorized reconnect без повторной отправки.

## Один запланированный qualification cycle

Локальная среда: Python 3.14.10, Node 24.22.3. Required Python 3.12 остаётся CI.

| Проверка | Результат |
| --- | --- |
| Scripts unittest | PASS, 54/54 |
| Полный backend pytest | PASS, 1436 passed, 2 skipped; 169.47 s |
| Frontend tests | PASS, 29/29 файлов, включая новые transport/port cases |
| TypeScript + Vite build | PASS, Vite 2.67 s |
| Chromium sheets group | PASS, 9/9, без skips; 71.49 s |
| `git diff --check` | PASS |

## Остаточная квалификация

Плановый цикл завершён один раз, без retry-until-green. Все перечисленные
F07 assertions прошли, а полный прежний PB21B2 сценарий завершился после новых
проверок rejection/reconnect. Local runtime blockers не обнаружены. Новый
Fast/Full CI на Python 3.12 и независимое review точного correction HEAD ещё
требуются; завершение новых CI в этой итерации не ожидается.

## Scope

Только frontend callback wiring/rollback bound, MobSpeedEditor и профильные
frontend/browser tests плюс отчёт. Backend implementation и server tests,
AccessPolicy/F01–F06/F03a, expiry cursor, client purge, SQLite constraints,
миграции, зависимости, CI gates/jobs и inventory не изменяются.
43 основных browser-сценария и 9 HTTP UUID executions сохранены.
Private repository, production DataHome и master не изменяются. Merge, force-push,
Issue closure и следующий PB не выполняются. Новый HEAD публикуется только в
существующий PR #117; CI регистрируется без ожидания завершения.
