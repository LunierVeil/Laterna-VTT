# PB-12B3 — Correction 02 / B3-CI01

PR: [#119](https://github.com/LunierVeil/Laterna-VTT/pull/119), возвращён в Draft
до публикации correction. BASE: `18fc13096cd4c70b8f08a0eb2c73e21c9634cd49`.
Reviewed HEAD: `48ec0580b483cde0388037baa77d9e6b4b29401f`.
Reviewed test merge: `412e0c11a7d187c3dff8a378f476a5bdaded014b`;
tree: `959c6f53776d954114e02abba87ac300383b5776`.

Новый HEAD и Fast CI run IDs/attempt/status публикуются после push в разделе
Correction 02 описания PR. SHA документа нельзя включить в собственное
содержимое без циклической зависимости; точный correction commit содержит
проверенное рабочее дерево и этот отчёт.

## Исходный CI blocker

[Full CI 48898683351](https://github.com/LunierVeil/Laterna-VTT/actions/runs/48898683351),
pull_request, attempt 1; [backend job 150383896928](https://github.com/LunierVeil/Laterna-VTT/actions/runs/48898683351/job/150383896928):
1501 passed, 1 failed, 2 skipped; scripts 54 PASS. Все семь Chromium groups
прошли 54/54, aggregate gate корректно FAILED.

Node:
`server/tests/test_pb12_b3_correction01.py::test_gm_management_digest_fences_changed_grant_identity_with_same_effective_permissions[revoke]`.
Старый line 116: второй `receive_json()` начального handshake получил 1013,
до permission/grant setup, stale injection и revoke. Это не PASS проверяемого
security boundary и не основание объявлять production defect.

## Причина и контролируемое доказательство

Дефект изоляции теста: он проверяет смену grant identity, но до коррекции
не контролировал policy time. `conftest.py` создаёт одну временную SQLite DB
на worker process, не на test. B1 client завершает runtime, а не очищает DB.
B2 `setup` добавляет игрока в текущую кампанию; `restore_campaign_toggles`
восстанавливает только CampaignPermission, не созданные пользователи/grants.
Временные grants предыдущих tests могут оставаться активными после возврата
их monkeypatched clock к реальному времени.

GM management view включает активные grants всех игроков кампании. Если
унаследованный companion_once expires между captured campaign и его initial
freshness check, view/digest меняются без новой команды этого теста.
`recipient_current` возвращает False при mismatch permissions AccessStamp;
`send_initial` при действующем principal закрывает stale bootstrap с 1013.
Это существующий fail-closed lifecycle, а не обход/отказ intended revoke guard.
Notifier tick не обязателен: сам freshness read применяет expiry.

Добавлен детерминированный causal regression:
`server/tests/test_pb12_b3_correction01.py::test_inherited_grant_expiry_cannot_preempt_target_digest_boundary[create]`
и тот же node `[revoke]`.

1. Реальной WS-командой создаётся унаследованный once grant на 30 секунд
   для другого fixture player. Принятые receipts дренируются существующим
   `drain`: capture под operation admission, bounded await снаружи.
2. После `setup` целевой исходный test вызывается без удаления его assertions.
3. Перед первым initial campaign read-only wrapper над `send_initial`
   продвигает контролируемые внешние часы на 31 секунду. Snapshot уже физически
   доставлен: его receipt завершён True, очередь целевого transport пуста.
4. Вызываются настоящие recipient guard / projection / AccessStamp checks;
   eligibility и writer не подменены. Нет membership mutation или нового
   grant mutation в этой точке.

RED на reviewed logic + новом regression, до исправления clock:

| Наблюдение | RED | После fixture correction |
| --- | --- | --- |
| Snapshot receipt | True | True |
| Inherited grant в captured view | True | True |
| Inherited grant в fresh view | False | True |
| Player effective values равны captured | False | True |
| Membership current | True | True |
| Permissions stamp совпадает | False | True |
| Настоящий campaign recipient guard | False | True |

Оба RED variants завершились WebSocketDisconnect 1013 на том же втором
receive, old line 116, прежде целевой мутации. Это контролируемое причинное
доказательство маршрута отказа, не повтор теста до случайного green.

Ограничение исторических данных: failed CI не записывал diff stamp/конкретный
expired grant. Поэтому конкретный prior test/grant того запуска не установлен.
Доказан воспроизводимый fixture-lifecycle механизм с тем же точным boundary;
идентичность исторической строки и наличие notifier tick не выдаются за факт.

Детерминированное изменение policy time является достаточной причиной в probe.
Membership, предыдущий FIFO prefix и случайная перестановка данных не нужны
для воспроизведения: snapshot receipt и пустая очередь проверены, current
principal остаётся валиден. Производственный guard не изменялся.

## Минимальная коррекция

В исходном identity test policy clock фиксируется **до setup и первого WS**.
Это стабилизирует временные основания всех management witnesses на время
командного workflow; граница stale-frame по-прежнему проверяется настоящими
create/revoke, меняющими DB и grant identity. Никаких retries, sleeps или
reconnect loops для первоначального handshake не добавлено.

Новый causal regression повторно использует весь исходный workflow: реальный
handshake, реальные mutations, неизменные effective permissions, изменённый
набор grant IDs, stale queued frame refusal, expected 1013 только после target
mutation и authorized reconnect с fresh view. После завершения workflow он
явно продвигает policy clock и проверяет через настоящий REST, что inherited
grant истёк. Expiry не отключён. Прежний HTTP expiry test также сохранён.

Production source, AccessStamp, actual-send freshness, notifier, HTTP fences,
protocol и frontend не изменены. Временная диагностическая печать использовалась
только для RED/PASS evidence и удалена; noisy tracing в commit отсутствует.

## Qualification

Содержимое correction поверх reviewed HEAD; изолированные временные данные.
Локальные логи/XML: `/tmp/pb12b3-c2-*`.

| Проверка | Фактический результат |
| --- | --- |
| Controlled causal RED, до clock correction | 2 FAILED: create/revoke, тот же early 1013 |
| Те же causal nodes после correction | 2 PASS, 2.06 s |
| Focused B3, до cleanup donor grant | 14 PASS, 6.76 s |
| Focused B3, final fixture с finally cleanup | 14 PASS, 6.73 s |
| Первый complete backend, CI scheduling | FAIL: 1503 passed, 1 failed, 2 skipped, 97 warnings, 65.17 s |
| Final complete backend после конкретного fixture cleanup | FAIL: 1503 passed, 2 skipped, 2 errors, 97 warnings, 65.06 s |
| Scripts unittest | 54 PASS |
| git diff --check | PASS |

Команды:

```sh
server/.venv/bin/python -m pytest server/tests/test_pb12_b3.py server/tests/test_pb12_b3_correction01.py -q
server/.venv/bin/python -m pytest server/tests -q -n 4 --dist loadfile
server/.venv/bin/python -m unittest discover -s scripts/tests -v
git diff --check
```

Backend использует существующий pytest-xdist 3.8.0, без новых dependencies.
Полные прогоны имеют внешний bounded timeout и JUnit XML. Первый запуск
упал в `server/tests/test_pb12_corrections.py::test_f03_publication_failure_uses_existing_fail_closed`:
line 263 → `_create_player`, `test_access_policy_b1.py:56`, второй campaign
receive получил 1013 во время setup. Целевая publication-failure injection
этого теста ещё не выполнялась. Все 14 B3 nodes в том полном XML прошли.
Конкретный expired grant нового failure также не записан и не приписывается
донорскому fixture без доказательства.

После полного запуска обнаружено, что новый causal probe сам оставляет свой
30-секундный synthetic donor grant в общей worker DB. Добавлен отдельный yield
fixture с finally cleanup: bounded drain receipts, затем удаление только
известной donor строки под существующим operation/commit fence. Его собственный
expiry уже проверен до cleanup. Это изоляция тестовых данных; expiry/guards
не отключаются, другие строки не удаляются. После этой конкретной правки focused
B3 повторно прошёл 14/14; на новом содержимом запущен один финальный полный
прогон. Исходный FAIL сохранён, повторов неизменённого suite до green нет.

Финальный запуск также не квалифицирован:

- `server/tests/test_scene_sight.py::test_unknown_saved_geometry_is_explicit_error_not_transparency[secret_door-closed]`:
  teardown `test_scene`, line 27, `scene.delete`, ожидание response получает
  WebSocketDisconnect 1013.
- `server/tests/test_scene_sight.py::test_unknown_saved_geometry_is_explicit_error_not_transparency[unknown-open]`:
  setup `test_scene`, line 22, `scene.create`, ожидание response получает
  WebSocketDisconnect 1013.

Это fixture errors, а не PASS соответствующих проверок. Причина этих двух
security close не установлена и не подменяется утверждением о той же expiry
race. Все 14 B3 nodes PASS и в финальном полном XML. Других локальных полных
повторов, исправлений scene-sight либо production изменений не выполнялось.
**Полный backend на final correction contents остаётся NEEDS TEST / BLOCKED.** Локальный Python 3.14 отличается от CI Python 3.12;
финальная проверка CI остаётся необходимой. Frontend/browser локально не
повторяются: correction исключительно test fixture, семь групп прежнего Full
CI уже PASS. Это историческое browser evidence не подменяет новый Full CI.

## Файлы и оставшиеся ограничения

- `server/tests/test_pb12_b3_correction01.py`: clock isolation и два real WS
  causal regressions и admitted finally cleanup synthetic donor; все прежние assertions сохранены.
- `docs/reviews/PB12_B3_CORRECTION_02.md`: этот публичный отчёт.

Inventory остаётся **45 primary + 9 HTTP UUID executions**; 68 IDs основной
матрицы и dependent-package deferrals не менялись. B3-F01/F02 не пересматриваются.
Новых schemas/dependencies нет; production DataHome и private repository не
затронуты. Master не меняется, Issue #53 остаётся OPEN. PR остаётся Draft.

Остаются устранение/квалификация двух full-backend fixture errors, независимое
review correction HEAD и разрешение финального non-Draft
Full CI. Нет Ready, merge, CI rerun, Issue closure или PB-13.

PB-12B3 — CORRECTION 02 AWAITING INDEPENDENT REVIEW.
