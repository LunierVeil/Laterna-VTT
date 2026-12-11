# PB-12B3 — Correction 01

PR: [#119](https://github.com/LunierVeil/Laterna-VTT/pull/119), остаётся Draft.
BASE: `18fc13096cd4c70b8f08a0eb2c73e21c9634cd49`.
Reviewed HEAD: `0ce5cc3ddb5558e4fb425b8d6256380bc6c0e80d`.
Предыдущий test merge: `b065126c139f41ed988d400cc890c2ac0042969b`.
Новый полный HEAD, test merge и Fast CI run/attempt/status публикуются в секции
Correction 01 описания этого же PR после push, чтобы не создавать циклическую
ссылку commit SHA на собственное содержимое.

## B3-F01 — причина и коррекция

`reply` подтверждает завершение команды, но предшествует authoritative publication.
Ранее совпавший cmd_id сразу снимал pending; controls уже могли повторно выдавать
once grants или менять доступ на основании старого displayed state.
Кроме того, `connected` отражает session UI, а `SceneSocket.send` способен вернуть
UUID при неоткрытом native WebSocket.

В `AccessControls.tsx` оставлен один локальный pending workflow. Он требует
совпавшего cmd_id ACK и соответствующего сохранённого состояния: campaign key /
user override, возвращённый grant ID, отсутствие отозванного ID, возвращённая ACL
revision/mode либо целевой owner. Несвязанный Character DTO, error другого cmd_id
и сам ACK не снимают блокировку. Настоящий no-op может завершиться по уже
известному совпадающему authoritative значению после ACK.

Перед dispatch проверяется `socket.isOpen()`. Один отменяемый локальный deadline
10 секунд ограничивает ожидание ACK/projection; при потере состояния используется
существующий read-only `SceneSocket.resync`, без повторной отправки команды.
Disconnect/context reset очищают pending, drafts и management view; Character
controls после reconnect ждут свежие объекты каталога. WeakSet отслеживает только
идентичность старых проекций и не удерживает их DTO. Существующие HTTP
abort/epoch/revision fences сохранены. Второй authorization store, транспорт,
общий optimistic framework или scheduler не вводится.

### RED / PASS

Существующий Chromium identity расширен, новая identity не добавлена:
`web/tests/browser/network.test.mjs` →
`PB12B3: authoritative GM permissions, grants, ACL and transfer UI`.

До исправления transport fixture удержал настоящую `permissions.updated` после
настоящего успешного reply. После доставки несвязанного Character assertion
`ACK alone must not enable stale controls` упал: `true !== false`.
RED получен на reviewed production code + новом browser fixture.
После коррекции тот же сценарий PASS, затем расширенный focused scenario PASS:
24.65 s. Проверены:

- held permission/grant projection после ACK; повторная выдача grants заблокирована;
- несвязанные Character publication и реальный error другого cmd_id;
- held Character ACL publication до matching revision;
- no-op ownership transfer при удержанном Character echo;
- реальный disconnect после commit до projection, сброс несохранённого ACL draft,
  новый authorized catalog, отсутствие mutation replay;
- реальный command rejection и неизменность сохранённого значения;
- потерянная projection и deadline через controlled Chromium clock
  `fastForward(10001)`, существующий authorized reconnect;
- прежние multi-tab, grant issue/consume/revoke, selected ACL, ownership,
  player privacy и reload assertions сохранены.

## B3-F02 — точные доказательства

[Матрица](PB12_B3.md) сохраняет все 68 requirement IDs и прежние разрешённые
зависимости. Исправлены строки ACL-G209, PB12-AC-01/02/03/10. Новые real WS/REST/
Policy tests находятся в `server/tests/test_pb12_b3_correction01.py`:

| Exact node ID (после `server/tests/test_pb12_b3_correction01.py::`) | Доказательство |
| --- | --- |
| `test_unauthorized_ws_mutations_and_private_create_edit_publications[gm_only]` | AC01: REST 404, реальные WS update/delete errors, authoritative GM DTO equality; G209: реальная create/edit publication не содержит ID/секрета |
| `test_unauthorized_ws_mutations_and_private_create_edit_publications[selected]` | AC02: nonselected REST/WS отказы, публикация после selection также не раскрывает ID |
| `test_unauthorized_ws_mutations_and_private_create_edit_publications[all]` | AC03: reader REST 200, WS update И delete denied, GM DTO не меняется; приватные notes не публикуются |
| `test_supported_character_note_reference_does_not_authorize_link_target` | AC10: поддерживаемая текстовая ссылка из собственного Character не даёт REST/WS/Policy authority на приватный target |
| `test_player_ws_campaign_and_permissions_hide_management_and_grant_ids` | Реальные player WS campaign И permissions.updated содержат my_permissions, не содержат management metadata и grant ID |
| `test_gm_management_digest_fences_changed_grant_identity_with_same_effective_permissions[create]` | Принятый stale GM permissions frame + настоящий grant.create commit: actual-send 1013, frame не доставлен, reconnect читает новую identity; effective values прежние |
| `test_gm_management_digest_fences_changed_grant_identity_with_same_effective_permissions[revoke]` | Тот же controlled queued-delivery harness для grant.revoke |
| `test_gm_management_http_freshness_includes_expiring_grant_identity` | Controlled server time проходит expiry после HTTP DTO; effective companion permission остаётся разрешён campaign toggle, stale GM response получает 401 без grant ID |

Для existing SceneFolder уже есть доказательство; лишние tests не добавлены:

- `server/tests/test_campaign_isolation.py::test_campaign_catalog_does_not_project_foreign_parent_ids[legacy-folder]`;
- `server/tests/test_campaign_isolation.py::test_campaign_catalog_does_not_project_foreign_parent_ids[experimental-folder]`.

Они проверяют current campaign catalog с foreign folder parent: не выдаются
foreign folder ID и связанная scene, SQLite не изменяется. Это существующая
изоляция SceneFolder по кампании, а не несуществующая material-folder ACL.
Typed ResourceRef identity сохранена как отдельное узкое доказательство.
Материальные folders/backlinks остаются PB22/23 DEFERRED; будущие модели
не реализованы и не названы проверенными.

Production backend не изменён. Расширенный GM digest и actual-send/HTTP freshness
квалифицированы существующим controlled admission/queued delivery harness,
без отключения AccessStamp и без WebSocketDisconnect вместо mutation refusal:
в negative mutation tests обязателен реальный error; 1013 ожидается только
в отдельных actual-send security-fence tests.

## Локальная qualification

Проверено рабочее дерево Correction 01 поверх reviewed HEAD. Логи и JUnit XML
сохранены локально с префиксом `/tmp/pb12b3-c1-`, приватные данные не публикуются.

| Проверка | Результат |
| --- | --- |
| Focused backend: новый файл + прежние 4 B3 tests + оба existing folder nodes | 14 PASS, 6.03 s |
| Complete backend | 1502 passed, 2 skipped, 93 warnings, 258.12 s |
| Complete frontend: `npm --prefix web test` | 175 PASS, 0 skipped |
| Scripts: `server/.venv/bin/python -m unittest discover -s scripts/tests -v` | 54 PASS |
| TypeScript + Vite: `npm --prefix web run build` | PASS, Vite 4.16 s; прежнее advisory о chunk size |
| Chromium auth / sheets / tokens | 7/7 + 9/9 + 7/7 PASS, 0 skipped |
| `git diff --check` | PASS |

Все 14 focused nodes также найдены без failure/error/skip в полном backend XML.
Два полных backend skips — прежние filesystem durability gates окружения;
не выдаются за проверенную real-mount durability. Documentation links: 523 PASS.

Полный backend: `server/.venv/bin/python -m pytest server/tests -q`
с bounded outer timeout и `--junitxml`. Focused включает точные nodes выше.
Chromium: `npm --prefix web run test:browser -- --group <auth|sheets|tokens>`.

Начальные sandbox browser/pytest процессы без завершённого setup остановлены;
не считаются PASS. Реальные isolated fixtures запускались с доступом,
необходимым для локальных server/Chromium процессов. Первая focused selection
ошибочно указала `[folder]`, collection отказал `not found`; fixture добавляет
параметр режима, поэтому исправлены IDs на `[legacy-folder]` и
`[experimental-folder]`. После исправления selection выполнены реальные assertions.
Это setup/collection диагностика, а не успешная qualification и не retry-until-green.
Отдельный refactoring не потребовался.

## Изменённые файлы и ограничения

- `web/src/features/player-management/ui/AccessControls.tsx`: узкий lifecycle fix.
- `web/tests/browser/network.test.mjs`: детерминированная transport regression.
- `server/tests/test_pb12_b3_correction01.py`: восемь executions F02.
- `docs/reviews/PB12_B3.md` и этот отчёт: исправленные evidence/status.

Inventory остаётся **45 primary + 9 HTTP UUID executions**; independent count,
identities и CI gates не менялись. Нет production backend изменений, новых
schemas/dependencies/migrations, private repository изменений или production
DataHome доступа. Master не меняется; Issue #53 остаётся OPEN.

Остались независимое review нового HEAD и последующая non-Draft Full CI
qualification. PB-12 не объявляется завершённым; PR не переводится в Ready,
merge/Issue closure/PB13 не выполняются.

PB-12B3 — CORRECTION 01 AWAITING INDEPENDENT REVIEW.
