# PB-12B1 — Correction 02

PR [#117](https://github.com/LunierVeil/Laterna-VTT/pull/117), existing branch `agy/pb12b1-access-policy-core`.
BASE `ec77bc1115805c6fe29747208ab9ba8acc556bf5`.
Previous reviewed HEAD `153afbeff49e91f1affb6696a0964ac367b1f148`.
The correction SHA and newly registered CI runs are in the accompanying PR handoff.

## CI03 — browser inventory

В `scripts/tests/test_ci_structure.py::WorkflowContracts.test_matrix_covers_every_suite_exactly_once`
независимый ожидаемый total обновлён с 42 до 43 основных сценариев. REG-28 уже
присутствовал в inventory. Девять дополнительных HTTP UUID executions, identities,
completeness, SHA, attempt, CI required и количество CI jobs не изменены.
Исходный Fast CI [48713662539](https://github.com/LunierVeil/Laterna-VTT/actions/runs/48713662539)
останавливался на `AssertionError: 43 != 42` в строке 47.

## F03a — expiry перед revoke/delete

После успешной валидации handler, перед commit `grant.revoked` / `character.deleted`,
`command_dispatch.py` вызывает существующий expiry notifier для затронутого Character.
Отдельная committed read transaction ещё видит отзываемый или удаляемый grant.
Сокеты без действующего альтернативного основания закрываются существующим
fail-closed writer с 1013; идентификатор объекта им не отправляется. Обычная
commit delivery barrier сохраняет защиту actual-send lifecycle.

`access_policy.expired_temp_batch` поддерживает адресный ограниченный запрос.
Он проверяет target непосредственно, поэтому другая порция из 4096 исторических
истечений не может отложить проверку удаляемого основания. Адресная проверка не
продвигает общий per-transport cursor и не пропускает другие expiry. Обычный
notifier сохраняет прежний bounded keyset scan. При альтернативном доступе
транспорт остаётся активным: revoke не удаляет разрешённую проекцию, delete
публикует обычное адресное удаление самого объекта.

Новых миграций, lock manager, сервисов или зависимостей нет. Подтверждённые F01,
F02, F04, F06, клиентские projection lease/stage purge, media authorization,
SQLite constraints и PB21 assertions сохранены. Chromium scenes CI02 не изменён.

## Регрессии и assertions

Новый `server/tests/test_pb12_expiry_removal.py` использует реальные REST/WS,
временную SQLite и контролируемое `access_policy._now_utc`. Scheduled tick
заблокирован только тестом; targeted drain выполняется через production notifier.
Четыре параметризации `test_expiry_before_removal_two_tabs_no_id_leak_and_authorized_reconnect`
проверяют `grant.revoke` / `character.delete`, с альтернативным Selected ACL и без:

- обе вкладки фактически получили DTO до expiry;
- после expiry → destructive command обе вкладки без альтернативы закрываются 1013;
- неизвестный ранее outsider не получает ID ни в одном кадре до контрольного marker;
- альтернативный доступ сохраняет живой транспорт, без `character_revoked`;
- delete при альтернативном доступе выдаёт ровно один `character_deleted`;
- адресная проверка не меняет cursor оставшихся транспортов;
- повторные notifier ticks не повторяют отзыв и не ломают authorized reconnect;
- новый каталог сохраняет независимый собственный Character, исключая отозванный.

RED на предыдущей реализации: обе параметризации `[False-grant.revoke]` и
`[False-character.delete]` упали на поведенческом assertion
`expired DTO transports must retire before grant evidence disappears`.
Две альтернативные параметризации были deselected; RED не является PASS.

## Единый цикл qualification

Результаты заполняются по завершении одного запланированного цикла. Поведенческие
падения не перезапускаются до green. Среда: локальный Python 3.14.10, Node 24;
обязательный Python 3.12 остаётся проверкой CI.

| Проверка | Результат |
| --- | --- |
| `python -m unittest discover -s scripts/tests -v` | PASS, 54 tests |
| Backend pytest, весь `server/tests` | 1381 passed, 2 skipped, 55 setup errors; 154.16 s |
| Frontend tests | PASS, 29/29 файлов |
| TypeScript + Vite build | PASS, прежний TS2352 исправлен; Vite 2.61 s |
| Chromium network (включая реальный REG-28) | PASS, 2/2, 18.12 s |
| `git diff --check` | PASS |

## Фактическая квалификация Correction 01 и остаточные NEEDS TEST

По JUnit выполненного backend-прогона:

| Группа | Факт |
| --- | --- |
| F01: hidden / inactive / visible source, HTTP/WS + rollback | PASS, 3/3 |
| F02: list/search/item × expiry/alternative access | PASS, 6/6 |
| F04: `character.delete-missing_target_user` | PASS, полный snapshot rollback |
| Остальные F04, REG-07, cap4096, unknown-ID multi-tab, publication failure, F06 corrupt loaders | NEEDS TEST: 12 случаев Correction 01 остановились на setup |
| F06: DDL/ORM negatives, migration и backup/restore effective access | PASS, 17/17 `test_pb12_migrations.py` |
| Existing AccessPolicy B1 regressions | PASS, 5/5 |
| Новый F03a: обе команды × alternative/no alternative | NEEDS TEST: 4/4 остановились на setup |
| PB21 legacy NULL state и другие затронутые integration fixtures | NEEDS TEST: последующие старты заблокированы preflight |

Первый ошибочный setup:
`test_pb12_corrections.py::test_f04_corrupt_chain_ws_delete_rolls_back_every_row[character.delete-missing_grantee]`.
В `server/app/storage_preflight.py:121` получен `StorageError: SQLite не читается
или повреждена либо содержит нарушенные связи`. Предшествующий corruption-case
успешно проверил отказ/rollback, но оставил намеренно повреждённую FK-ссылку в общей
временной SQLite. Поэтому следующие lifespan правильно отказали до выполнения
assertions. Это 55 setup errors, не 55 поведенческих отказов и не PASS.

После прогона в `test_pb12_corrections.py` добавлен `finally`, восстанавливающий
только внедрённую порчу ACL/grant/override из исходных значений. Сравнение полного
snapshot выполняется до восстановления. Аналогичный cleanup добавлен к двум
malformed-ACL случаям F06. Проверки storage preflight, SQL constraints, production
данные и исходные behavioral assertions не ослаблены. Cleanup синтаксически
проверен; повторный backend-прогон не выполнялся. Его квалификация, F03a и прочие
заблокированные случаи остаются задачей нового CI на Python 3.12.

## Scope и передача review

Изменены `scripts/tests/test_ci_structure.py`, `server/app/access_policy.py`,
`server/app/command_dispatch.py`, `server/app/main.py`, cleanup в
`server/tests/test_pb12_corrections.py`; добавлены WS-регрессии и этот отчёт. Frontend/browser implementation и inventory не изменены.
Laterna-Internal, production DataHome, исторические миграции 0001–0003 и
CI required gate не изменяются. Merge, force-push и закрытие Issue #53 запрещены.
Новый HEAD публикуется в тот же PR; Fast/Full CI регистрируются без ожидания
завершения. Независимое review точного SHA остаётся обязательным.

## Точные test IDs с setup errors

```text
server/tests/test_pb12_corrections.py::test_f04_corrupt_chain_ws_delete_rolls_back_every_row[character.delete-missing_grantee]
server/tests/test_pb12_corrections.py::test_f04_corrupt_chain_ws_delete_rolls_back_every_row[character.delete-missing_creator]
server/tests/test_pb12_corrections.py::test_f04_corrupt_chain_ws_delete_rolls_back_every_row[player.delete-missing_parent_acl]
server/tests/test_pb12_corrections.py::test_f04_corrupt_chain_ws_delete_rolls_back_every_row[player.delete-missing_object]
server/tests/test_pb12_corrections.py::test_f04_corrupt_chain_ws_delete_rolls_back_every_row[player.delete-foreign_creator]
server/tests/test_pb12_corrections.py::test_f04_corrupt_chain_ws_delete_rolls_back_every_row[player.delete-invalid_override]
server/tests/test_pb12_corrections.py::test_reg07_actual_queued_access_stamp_blocks_owner_downgrade
server/tests/test_pb12_corrections.py::test_f03_expiry_unknown_id_two_tabs_resync_reconnect_restart
server/tests/test_pb12_corrections.py::test_f03_more_than_4096_expiries_progress_without_duplicates
server/tests/test_pb12_corrections.py::test_f03_publication_failure_uses_existing_fail_closed
server/tests/test_pb12_corrections.py::test_f06_corrupt_acl_cannot_authorize_or_partially_mutate[revision-bad]
server/tests/test_pb12_corrections.py::test_f06_corrupt_acl_cannot_authorize_or_partially_mutate[updated_at-bad]
server/tests/test_pb12_expiry_removal.py::test_expiry_before_removal_two_tabs_no_id_leak_and_authorized_reconnect[False-grant.revoke]
server/tests/test_pb12_expiry_removal.py::test_expiry_before_removal_two_tabs_no_id_leak_and_authorized_reconnect[False-character.delete]
server/tests/test_pb12_expiry_removal.py::test_expiry_before_removal_two_tabs_no_id_leak_and_authorized_reconnect[True-grant.revoke]
server/tests/test_pb12_expiry_removal.py::test_expiry_before_removal_two_tabs_no_id_leak_and_authorized_reconnect[True-character.delete]
server/tests/test_scene_sight.py::test_real_empty_add_remove_and_scene_resize
server/tests/test_scene_sight.py::test_door_commits_override_flag_and_next_query_sees_every_state[False]
server/tests/test_scene_sight.py::test_door_commits_override_flag_and_next_query_sees_every_state[True]
server/tests/test_scene_sight.py::test_transparent_ordinary_wall
server/tests/test_scene_sight.py::test_old_prepared_snapshot_cannot_poison_fresh_server_query
server/tests/test_scene_sight.py::test_batch_one_select_and_isolated_scene_switches
server/tests/test_scene_sight.py::test_failed_command_rollback_has_no_cache_invalidation
server/tests/test_scene_sight.py::test_unknown_saved_geometry_is_explicit_error_not_transparency[future_window-closed]
server/tests/test_scene_sight.py::test_unknown_saved_geometry_is_explicit_error_not_transparency[secret_door-closed]
server/tests/test_scene_sight.py::test_unknown_saved_geometry_is_explicit_error_not_transparency[invisible-closed]
server/tests/test_scene_sight.py::test_unknown_saved_geometry_is_explicit_error_not_transparency[unknown-open]
server/tests/test_scene_sight.py::test_unknown_saved_geometry_is_explicit_error_not_transparency[door-unknown]
server/tests/test_scene_sight.py::test_old_supported_scene_zero_and_tiny_segments_no_schema_change
server/tests/test_scene_sight.py::test_missing_or_deleted_scene_does_not_return_clear
server/tests/test_scene_sight.py::test_scene_activation_does_not_mix_geometry
server/tests/test_scene_sight.py::test_uncommitted_door_rollback_and_independent_connection
server/tests/test_scene_sight.py::test_resize_past_old_wall_fails_without_rewriting_saved_data
server/tests/test_token_state_integration.py::test_multi_instance_independence_and_template_edit_preserves_tokens
server/tests/test_token_state_integration.py::test_b1_g01_lifecycle_acl_and_b1_g02_visibility_and_projections[False]
server/tests/test_token_state_integration.py::test_b1_g01_lifecycle_acl_and_b1_g02_visibility_and_projections[True]
server/tests/test_token_state_integration.py::test_concurrent_token_state_mutations_serialize_without_lost_updates
server/tests/test_token_state_integration.py::test_pb21_b2_token_image_refreshes_tokens
server/tests/test_token_state_integration.py::test_pb21_b2_f01_companion_copy_and_mob_creation_gm_only
server/tests/test_token_state_integration.py::test_pb21_b2_f03_media_acl_token_image_and_visibility[False]
server/tests/test_token_state_integration.py::test_pb21_b2_f03_media_acl_token_image_and_visibility[True]
server/tests/test_token_state_integration.py::test_pb21_b2_f08_legacy_null_state_json_lazy_init_and_acl[False]
server/tests/test_token_state_integration.py::test_pb21_b2_f08_legacy_null_state_json_lazy_init_and_acl[True]
server/tests/test_visual_lighting.py::test_transient_lighting_is_explicit_gm_only_and_does_not_change_projection
server/tests/test_visual_lighting.py::test_invalid_visual_inputs_preserve_previous_settings[settings0]
server/tests/test_visual_lighting.py::test_invalid_visual_inputs_preserve_previous_settings[settings1]
server/tests/test_visual_lighting.py::test_invalid_visual_inputs_preserve_previous_settings[settings2]
server/tests/test_visual_lighting.py::test_invalid_visual_inputs_preserve_previous_settings[settings3]
server/tests/test_visual_lighting.py::test_invalid_visual_inputs_preserve_previous_settings[settings4]
server/tests/test_visual_lighting.py::test_invalid_visual_inputs_preserve_previous_settings[settings5]
server/tests/test_visual_lighting.py::test_invalid_visual_inputs_preserve_previous_settings[settings6]
server/tests/test_visual_lighting.py::test_invalid_visual_inputs_preserve_previous_settings[settings7]
server/tests/test_visual_lighting.py::test_flag_off_keeps_legacy_snapshot_and_rejects_adapter
server/tests/test_visual_lighting.py::test_unsupported_geometry_never_becomes_positive_visibility
server/tests/test_visual_lighting.py::test_manual_fog_revokes_visual_observer_even_when_token_ids_do_not_change
```
