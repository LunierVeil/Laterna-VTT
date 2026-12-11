# PB-12B2 — Correction 02: CI qualification fixture synchronization

BASE: `05c07de193d123552fa4a43dda34f6f4eca86fb7`.
Previous reviewed HEAD: `51830bdaf153f2f2b5d9625170f832a147d08357`.
Reviewed test merge: `79e3aa77e18abeca0ca6e750cad9d4b417194e6d`.
PR #118 остаётся Draft. Принятые F01–F03 и архитектура не пересматриваются.

## Проверенная причина

[Fast PR 48832188881](https://github.com/LunierVeil/Laterna-VTT/actions/runs/48832188881),
backend job `150149268985`, step `All backend tests, including SQLite upgrades`:
`1489 passed, 1 failed, 2 skipped`.

Упал `test_f04_corrupt_chain_ws_delete_rolls_back_every_row[player.delete-invalid_override]`
в [test_pb12_corrections.py](../../server/tests/test_pb12_corrections.py):
ожидание настоящего `player.delete` response завершилось WebSocketDisconnect 1013.

Причина подтверждена отдельным управляемым воспроизведением на прежнем HEAD,
без изменения production-кода. Временная тестовая обёртка actual-send guard
удерживала уже accepted `permissions.updated` до настоящего SQLite corruption
commit. Наблюдавшийся порядок:

1. `C02_ACCEPTED_FRAME_WAITING permissions.updated`.
2. `C02_RAW_CORRUPTION_COMMITTED`.
3. `C02_ACTUAL_SEND_RESULT permissions.updated False 1013`.

Первоначальный тест воспроизвёл именно WebSocketDisconnect, а не ожидаемый
command error: **1 failed**, 0.72 s. Диагностическая обёртка находилась только
в `/tmp`, не входит в коммит и не применяется в qualification.

`grant.create` отвечает отправителю до завершения адресной публикации Character
и permissions. Raw SQLite injection не использует обычный operation lifecycle,
поэтому могла опередить actual delivery предыдущей принятой проекции.
Свежий guard корректно отклонял её после повреждения override; production-дефект
не обнаружен.

## Минимальное исправление

Только F04 fixture: после grant.create и до raw corruption захватывает все
ненулевые `last_receipt` под существующим `operation()` admission. Затем вне
admission ждёт их через `asyncio.gather` с bounded `asyncio.timeout(5)` и требует
успешной доставки каждого receipt. Это тот же детерминированный pattern, который
уже используется в соседнем F06 fixture после CI01.

Сохранены настоящая SQLite corruption injection, ожидание фактического WS error
для delete, полное сравнение всех таблиц до/после и finally cleanup. Disconnect
не перехватывается как PASS. Нет sleeps, изменений guards или production policy.

## Квалификация

- Все семь F04 параметризаций: **7 passed**, 2.63 s; включая
  `player.delete-invalid_override` с реальным command error и DB equality.
- Scripts unittest: **54 PASS**.
- Complete backend pytest: **1490 passed, 2 skipped**, 93 warnings, 205.94 s.
  Failures и setup/teardown errors отсутствуют. Оба skips — прежние filesystem
  durability gates (`test_real_mount_produces_fenced_target`,
  `test_real_linux_mount_and_durability`). Локально Python 3.14; CI Python 3.12.
- git diff --check: PASS.
- Frontend, TypeScript/Vite и browser suites не повторялись: меняется только
  backend test synchronization и этот отчёт.

Новых зависимостей, миграций, изменений DataHome/private repository/CI gates нет.
Master остаётся BASE; Issue #53 открыт. Новые Fast CI привязываются к новому HEAD;
Draft и workflow_dispatch не являются финальной Ready PR/test-merge qualification.
Merge, force-push, Issue closure и следующий PB не выполняются.
