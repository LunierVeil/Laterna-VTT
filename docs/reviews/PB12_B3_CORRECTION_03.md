# PB-12B3 — Correction 03 / Cross-test Isolation

PR [#119](https://github.com/LunierVeil/Laterna-VTT/pull/119) остаётся Draft.
BASE `18fc13096cd4c70b8f08a0eb2c73e21c9634cd49`.
Reviewed HEAD `2c70ee3f44d64e89e3221b5365fba3bfaf719d6e`;
test merge `34afd68d50de224e4c8293768dcc8c07645cc5ea`;
tree `cf5f2751d7b395e0b032c95f928712a8fa52ef09`.
Новый полный HEAD и фактические Fast push/PR run IDs, attempt и conclusions
публикуются в разделе Correction 03 описания PR после push, без циклического
включения SHA документа в собственное содержимое.

## Причина: lifecycle producers, а не семантика consumers

`conftest.py` сохраняет одну временную DB на pytest worker process. Завершение
B1 `client` останавливает runtime и transports, но не удаляет test-created rows.
`restore_campaign_toggles` / admitted toggle restore восстанавливают campaign
permissions, но не finite gameplay grants. Выявленные producers создают
companion_once/class_entitlement на 30 секунд, затем продвигают mocked policy
clock. При teardown monkeypatch возвращает реальное время, при котором
оставшийся grant ещё активен. После его реального expiry GM permissions view
меняется уже в следующем тесте. Management projection правильно учитывает
всех игроков этой кампании, а не только нового fixture player.

Это дефект владения тестовыми данными. Указанные consumers PB00/Scene Sight
не должны компенсировать его reconnect loops, sleeps или ослаблением guards.
Production defect не продемонстрирован, production code не менялся.

Исторические сбои не объединяются в одну доказанную причину: CI 48902995114
и прошлые локальные запуски не содержали diff отказавшего witness. Конкретный
исторический grant для каждого из них не установлен. Ниже доказана причинная
цепочка реального producer и нового consumer, а не приписанная задним числом
идентичность всех исторических failures.

## Producer → consumer RED / PASS

Новые nodes:
`server/tests/test_pb12_b3_isolation.py::test_finite_producer_cleanup_precedes_clock_restore_and_consumer[companion_once]`
и тот же node `[class_entitlement]`.

Regression вызывает настоящий существующий producer
`test_pb12_b3.py::test_connected_gm_management_expires_once_with_existing_notifier`.
Для второго варианта fixture меняет только finite assignment kind/source_ref
перед настоящим handler; проверки notifier/effective permissions остаются.
После тела producer строка существует и expired по его mocked clock. Контекст
producer затем завершается и восстанавливает consumer clock. При отсутствии
cleanup эта же строка снова активна.

Consumer делает один настоящий GM WS handshake. После физически доставленного
snapshot (receipt True, queue empty) controlled wall clock проходит expires_at
этой строки. Вызываются неизменённые `send_initial` / `recipient_current` и
AccessStamp guard. Не подменяются eligibility, notifier, writer или результат
security check. Нет arbitrary sleeps и повторных reconnect.

RED до реализации cleanup: **2 FAILED**, initial campaign close **1013**.
Diagnostic diff идентифицировал локальные synthetic rows:

| Kind | Grant ID | Player ID | Изменение |
| --- | --- | --- | --- |
| companion_once | `d000afeb-599a-4d18-9550-6411217db0f1` | `3303adac-ecab-4799-8c87-afc5850dde16` | grant ID исчезает из companion_grants; players[id].companion.create true → false |
| class_entitlement | `47c5e269-257e-4119-b5f2-de0450cac492` | `f51189bb-cd41-480f-8b3e-f7ef7a5bddeb` | players[id].companion.create true → false; class grants не перечисляются как once IDs |

Это IDs только из временных synthetic fixtures. Второй RED выполнялся в том же
process после первого: trace также показал retained once первого варианта,
поэтому class grant не объявляется единственной изменившейся строкой второго
witness. Его собственный player field и expires_at идентифицированы отдельно.
Изменение этих полей меняет permissions digest; fail-closed initial campaign
отказывается от stale projection. Snapshot уже доставлен; это не подтверждение
целевого mutation boundary и не PASS с ранним disconnect.

После cleanup оба consumer handshakes PASS. Final regression дополнительно
проверяет отсутствие owned row ещё при установленном expired producer clock,
равенство consumer projection до/после продвижения времени и полное равенство
полей ORM постороннего finite grant. Посторонний grant принадлежит
внешнему fixture scope и очищается только его собственным владельцем после
этих assertions.

Отдельный временный negative-control plugin опускал только новый cleanup:
он предсказуемо получил FAILED на assertion об отсутствии строки до clock
restore. Это diagnostic fault injection, не qualification PASS. В commit
этого plugin нет.

## Узкое владение и порядок teardown

В `conftest.py` добавлены opt-in `finite_gameplay_grants` и context helper
`finite_gameplay_grant_scope`. Это не global autouse fixture и не clock freeze.

- Владелец регистрирует конкретный ID из настоящего grant.create reply.
- Baseline IDs нельзя объявить своими: tracker проверяет это до регистрации.
- После завершения всего тела теста вызывается существующий bounded `drain`:
  receipts capture под operation admission, await снаружи, timeout 5 секунд.
- Под существующим operation/commit fence проверяются kind/finite expires_at
  всех оставшихся registered rows и удаляются только эти ID. Валидация всех
  строк предшествует любому delete. Уже удалённая owning test строка допустима.
- Dependency на `client` сохраняет runtime для admission; dependency на
  `monkeypatch` обеспечивает cleanup до восстановления producer policy clock.
  Ошибки draining/cleanup не подавляются и остаются test errors.

Никакие посторонние grants, users или campaign records не удаляются.
Permanent grants не регистрируются. Persistence/restart/idempotency проверки
внутри существующих тестов выполняются до cleanup и не переписаны.

Opt-in добавлен ровно у семи выявленных producers (18 параметризованных
executions):

| Файл | Тест-владелец finite grant |
| --- | --- |
| test_gameplay_permissions_b2.py | test_expired_grants_never_authorize_creation; test_permissions_http_expiry_after_dto_before_headers |
| test_pb12b2_correction01.py | test_connected_gameplay_expiry_updates_all_tabs_once; test_connected_expiry_preserves_alternative_bases_without_extra_frames; test_companion_evaluation_crossing_expiry_is_coherent_and_refuses_safely |
| test_pb12_b3.py | test_connected_gm_management_expires_once_with_existing_notifier |
| test_pb12_b3_correction01.py | test_gm_management_http_freshness_includes_expiring_grant_identity |

Accepted Correction 02 clock isolation и его admitted donor finally cleanup
сохранены. Не добавлялись patches к PB00 media или PB01 LOS consumers.

## Qualification

Проверено correction tree поверх reviewed HEAD. Локальные logs/XML:
`/tmp/pb12b3-c3-*`.

| Проверка | Результат |
| --- | --- |
| Producer→consumer causal RED | 2 FAILED, actual initial campaign 1013 |
| Causal Green после helper implementation | 2 PASS, 1.83 s |
| Focused affected tests и все прежние failing nodes | 74 PASS, 31.12 s |
| Complete backend, -n 4 --dist loadfile | 1506 passed, 2 skipped, 97 warnings, 64.99 s |
| Scripts unittest | 54 PASS |
| git diff --check | PASS |

Focused selection включала оба новых cases, все четыре affected grant/B3 files,
B1 publication failure, PB00 historical private image и оба Scene Sight variants.
Все эти nodes прошли также в полном backend XML. Skips сохранены: два прежних
unsupported real-mount durability gates.

Полный backend выполнен один раз с CI scheduling и временным read-only
pytest diagnostics plugin из `/tmp`: он записывал ограниченные recipient refusal /
delivery-fail traces, причины stamp mismatch, changed fields и synthetic IDs.
Решения guards не менялись. В полном XML нет failure/error; у нового isolation
consumer нет отказов. Intended B3 create/revoke actual-send tests всё ещё
зафиксировали mismatch `companion_grants` при current context и expected 1013.
Диагностика, negative-control plugin и логи не входят в Git.

Команды основной qualification:

```sh
server/.venv/bin/python -m pytest <affected nodes> -q
PYTHONPATH=/tmp server/.venv/bin/python -m pytest server/tests -q -n 4 --dist loadfile -p pb12b3_c3_diagnostics
server/.venv/bin/python -m unittest discover -s scripts/tests -v
git diff --check
```

Нет full-suite retry-until-green. Frontend/browser локально не повторялись:
изменения только в tests/fixtures. Локальный Python 3.14 отличается от CI 3.12;
оба новых applicable Fast runs должны подтвердить точный HEAD.

## Scope и доставка

Изменены `conftest.py`, четыре producer test files, новый
`test_pb12_b3_isolation.py` и этот отчёт. Production source, AccessStamp,
expiry notifier, schema/dependencies и CI gates не менялись. Inventory
**45 primary + 9 HTTP UUID executions**, 68 requirement IDs и authorized
package deferrals сохранены. B3-F01/F02 не пересматривались.

PR остаётся Draft. Master/private main и production DataHome не изменяются;
Issue #53 остаётся OPEN. Ready, merge, CI rerun и PB13 не выполняются.
Финальный non-Draft Full CI требует независимого review и отдельного разрешения.

PB-12B3 — CORRECTION 03 AWAITING INDEPENDENT REVIEW.
