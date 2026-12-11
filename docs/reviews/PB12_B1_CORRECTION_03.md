# PB-12B1 — Correction 03: Targeted CI Qualification

PR [#117](https://github.com/LunierVeil/Laterna-VTT/pull/117), existing branch `agy/pb12b1-access-policy-core`.
BASE `ec77bc1115805c6fe29747208ab9ba8acc556bf5`.
Previous HEAD `4bc4ad34195f755bfb12e429a9ba107384e7f3b9`;
previous test merge `d21728b589e86ecff90b435f183804a60e261793`.
The correction HEAD and registered CI runs are in the accompanying PR handoff.

## CI04 — подтверждённая причина и исправление

[Backend job 149749833170](https://github.com/LunierVeil/Laterna-VTT/actions/runs/48715770335/job/149749833170)
получил 1013 вместо `acl.set` error в
`test_pb12_corrections.py::test_f06_corrupt_acl_cannot_authorize_or_partially_mutate[updated_at-bad]`.

Детерминированная диагностика на предыдущем HEAD удержала delivery guard
конкретного Character-пакета, принятого после `acl.set`. Затем только в fixture
SQLite внедрён `updated_at='bad'`. После освобождения guard зафиксированы:
`packet=character`, `access_stamp=true`, `close=1013`, `rest=404`,
`mutation_command_sent=false`. Значит, security close относится к прежней
принятой публикации, а не к ответу проверяемой mutation-команды. Helper возвращался
по reply до завершения fanout; actual-send fence правильно отказал stale DTO.

В F06 fixture receipts теперь захватываются после полного fanout под существующим
lifecycle admission, а затем drain ожидается вне admission. Это тот же pattern,
который принят в CI01. REST 404, реальный WS mutation error, точное сравнение
persisted row и finally cleanup сохранены. AccessStamp, actual-send fence,
production backend и временные ограничения не менялись; sleep/перехвата 1013 нет.

## CI05 — подтверждены асинхронный checkbox и потеря pending edit

Изучен артефакт `16488046947` (`chromium-diagnostics-sheets`, Full CI
`48715770335`, attempt 1). Исходный сбой в `sheets.test.mjs:212`:
`locator.check: Clicking the checkbox did not change its state`.

Контролируемый реальный Chromium/WS эксперимент на предыдущем HEAD удерживал
только server echo, но не команду или commit. После клика REST уже содержал
`30 фт, полёт 60 фт (парение)`, однако controlled checkbox оставался unchecked,
пока не выдавалась та же серверная проекция. Это воспроизводит немедленный
assertion `.check()` без предположения о случайной flaky-ошибке.

Отдельный эксперимент установил production-регрессию: начальное значение
`10 фт`, ввод ходьбы `30` с удержанным echo, затем полёта `60`. Серверные
публикации были `30 фт` и **`10 фт, полёт 60 фт`**. Второй ввод собирался из
старого `speed` prop и перезаписывал первое ожидающее изменение. Blur для
воспроизведения не требовался; чужие DTO не внедрялись.

Минимальная локальная правка `MobSpeedEditor` сохраняет последний ввод и
ожидаемые canonical values. Следующий ввод использует текущий draft; серверные
acknowledgements удаляют подтверждённый префикс, сохраняя более новый draft.
Disconnect и другие authoritative changes очищают pending input без replay.
Канонический persisted формат, транспорт, server authorization и store не менялись.

Существующий PB21B2 browser-сценарий дополнен удержанием реальных WS echoes:
проверяются commit составного значения, немедленный checkbox и сохранность
полей при последовательной выдаче старых echoes. Исходные `.check()`, итоговый
assertion **`30 фт, полёт 60 фт (парение)`** и ВСЕ последующие assertions для
resources, slots, instances, Temp HP, rest/recharge, reload и privacy сохранены.
Новых browser-сценариев в inventory нет: остаются 43 основных + 9 HTTP UUID executions.

## Один запланированный цикл проверок

Локальная среда: Python 3.14.10, Node 24.22.3. Python 3.12 квалифицируется CI.
До исправления выполнено по одному диагностическому воспроизведению CI04/CI05;
они подтвердили причины и не являются acceptance PASS исправления.

| Проверка | Факт |
| --- | --- |
| Scripts unittest | PASS, 54/54 |
| Оба F06 corruption parametrizations | PASS, 2/2; 0.79 s |
| Полный backend pytest | PASS, 1436 passed, 2 skipped; 163.97 s |
| Полная Chromium sheets group | PASS, 9/9; 66.32 s |
| Frontend tests | PASS, 29/29 файлов |
| TypeScript + Vite build | FAIL, TS2550: `Array.at` отсутствует в текущем lib |
| `git diff --check` | PASS |

## Квалификация и остаточные ограничения

JUnit полного backend-прогона подтверждает 22/22 Correction 01 случаев,
4/4 F03a, 17/17 migration/restore/constraints, 5/5 существующих B1 и 14/14
backend PB21. Оба F06 corruption parametrizations прошли также в полном наборе;
setup errors и behavioral failures отсутствуют.

Chromium sheets завершил весь сценарий после исправленного speed section,
включая resources, spell slots, три независимых экземпляра, Temp HP,
rest/recharge, restart/reload и privacy. Девять сценариев выполнены без skips.

Build остановился в `MobTemplateExtras.tsx:57` на `TS2550: Property 'at' does not
exist on type '(string | null)[]'`. После цикла `.at(-1)` заменён эквивалентным
`pending.current[pending.current.length - 1]` без изменения lib/target или gates.
Повторного build/retry-until-green не было. Поэтому финальная компиляция после
этой механической замены — **NEEDS TEST** нового CI; локальный build не объявлен
PASS. Новые Fast/Full CI и независимое review точного correction HEAD остаются
обязательными, завершение CI не ожидается.

## Scope

Изменены F06 fixture, `MobSpeedEditor`, соответствующий существующий PB21B2
browser-сценарий и этот отчёт. F01–F06/F03a, expiry cursor, client purge, SQLite
constraints, исторические миграции, зависимости, CI counts/jobs/gates сохранены.
Production DataHome и private repository не изменяются. Работа идёт только
в существующем PR #117; merge, force-push, Issue closure и следующий PB не выполняются.
