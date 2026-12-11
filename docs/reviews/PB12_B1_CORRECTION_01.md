# PB-12B1 — Correction 01

Review target: existing PR [#117](https://github.com/LunierVeil/Laterna-VTT/pull/117),
branch `agy/pb12b1-access-policy-core`.
Base: `ec77bc1115805c6fe29747208ab9ba8acc556bf5`.
Previous reviewed HEAD: `66cf13b52ebf094d85beb1b68e5a853acae96a11`.
The correction HEAD and its CI runs are recorded in the accompanying PR review handoff.

## Corrected behavior

| Finding | Implementation | Evidence |
| --- | --- | --- |
| F01 | `media_access.can_attach_media` checks active-scene visibility of a committed own token and effective owner access to a committed Character source. Separate committed read transaction and same-field comparison remain. | `test_pb12_corrections.py::test_f01_committed_token_source_read_authorization_and_rollback`: HTTP media access, WS denied attachment, unchanged target DTO, legitimate pending upload and same-field save. Existing `test_access_policy_b1.py` retains gm_private/Selected/foreign media negatives. |
| F02 | Character endpoints register the complete issued DTOs; `CampaignTransport` recomputes every protected projection before headers and each body chunk. Expiry without a commit, effective tier, alternative access and projection fields are rechecked under the existing lifecycle fence. | `test_f02_expiry_after_dto_before_http_headers`: list, search and item, with/without an independent ACL. Clock advances after DTO creation; no revocation DB commit. |
| F03 | Each live transport owns a scalar `(expires_at, grant_id)` cursor. Ordered expiry batches are bounded to 4096; history cannot evict/reintroduce IDs. No delivery proof means an ID-free fail-closed 1013/resync. Reconnect starts from its fresh admission and refreshes the catalog. Publication failure aborts via the existing hub mechanism. | `test_f03_expiry_unknown_id_two_tabs_resync_reconnect_restart`, `test_f03_more_than_4096_expiries_progress_without_duplicates`; existing expiry regression now asserts an ID-free 1013. Browser REG-28 uses real server expiry. |
| F04 | Pre-mutation checks follow ACL/object/recipient/grantee/creator chains, reject missing and cross-campaign rows using NULL-safe outer joins, validate overrides and linked transferred objects. Cleanup remains transactional. | `test_f04_corrupt_chain_ws_delete_rolls_back_every_row`: actual SQLite corruption and real `character.delete`/`player.delete`; complete table snapshots must match after refusal. Existing deletion/transfer and PB21 unlink assertions remain. |
| F05 | Security disconnect clears catalog, open sheet, panels, chat/combat, buffered snapshot/events, scene geometry/selection, previews, media caches and pending optimistic state. A separate local projection lease rejects late catalog responses without changing identity. | Real Chromium `PB12 REG-28: real expiry 1013 purges sheet, scene, caches and delayed HTTP before authorized reconnect`; `session-loading.test.ts` late-response regression. Addressed revoke still removes only its Character; DTO replacement and downgrade remount remain. |
| F06 | 0004 and ORM enforce integer revisions/booleans, canonical valid timestamps, provenance and grant invariants. Loaders reject malformed ACL/grant values; deletion rejects corrupt chains before writes. The current catalog digest is synchronized. | `test_f06_strict_storage_types_dates_and_provenance` runs against SQLite with independent DDL and ORM constraints. Historical 0001–0003 DDL/fingerprints remain unchanged. |

## Original CI failures

[Full CI 48704299416, attempt 1](https://github.com/LunierVeil/Laterna-VTT/actions/runs/48704299416).

- CI01, backend job `149711497972`: `test_pb21_b2_f08_legacy_null_state_json_lazy_init_and_acl[True]` directly changed token SQLite rows while accepted recipient frames could still carry the previous LOS witness. Actual-send freshness correctly closed a recipient with 1013; the visible failure arose while cleanup awaited a character deletion (line 1309 in the reviewed tree). The fixture drains accepted transport receipts before injecting legacy rows. All PB21 HP, state, ownership and visibility assertions remain; no 1013 catch or freshness relaxation was added.
- CI02, Chromium scenes job `149711498036`: a player assigned a GM-uploaded portrait without attach permission. The fixture now uploads a separate image as the player. A separate WS negative asserts that assigning the GM portrait is refused. Fog, sprite pixels, stage reuse and hidden-token assertions remain.

## Evidence qualification

- REG-03: real SQLite injection + WS mutation refusal + whole-database rollback assertion.
- PB12-AC-12 / REG-07: real accepted FIFO packet with AccessStamp, ownership change before writer admission, physical 1013; the prior direct `recipient_current` test remains a lower-level check.
- REG-08/09/10: wall-clock expiry, simulated loss of process tracking, multiple tabs, reconnect, alternative access and >4096 ordered expiries. The cursor test is an integration check, not an E2E claim.
- REG-28: actual Chromium, actual server-generated security close, open sheet/scene/cache purge, delayed HTTP cannot repopulate, authorized reconnect.
- ACL-G214 / REG-22: actual backup/restore preserves public/private attachment bytes, ACL targets and grants; policy/media checks against the restored SQLite distinguish Selected, temporary reader and outsider without broadening attach permission.

## Verification

Results are recorded below after the single behavioral verification pass. An earlier pytest collection failed because a removed collector still had an import in `main.py`; the import was corrected before behavioral tests. A sandbox run stalled before its first result (futex/epoll threads) and was stopped; the bounded host run is the backend evidence. Local Python is 3.14.10; CI remains responsible for required Python 3.12.

- Frontend: `npm --prefix web test` — **PASS**, 29/29 test files.
- TypeScript + Vite: `npm --prefix web run build` — **FAIL**, TS2352 in the new empty scene snapshot (missing `seq`/`grid_type`, nullable ID). Fields were corrected; no autonomous build retry. Final build qualification awaits CI.
- Chromium: `node --test --test-concurrency=1 web/tests/browser/scenes.test.mjs web/tests/browser/network.test.mjs` — **PASS**, 6/6, 54.99 s.
- Backend: `PYTHONUNBUFFERED=1 timeout --signal=INT --kill-after=10s 240s server/.venv/bin/python -m pytest server/tests -q -o faulthandler_timeout=35` — **FAIL**, 1410 passed, 19 failed, 2 skipped, 157.86 s. `test_handlers.py::test_ping_broadcast_without_seq` asserted `author == "Мастер"`, observed `"GM"`; the AccessPolicy GM helper now uses the established fixture name. Eighteen parametrized `test_pb12_corrections.py` cases failed in `_create_player`, `assert r.status_code == 200`, observed `400 {"detail":"такое имя уже есть"}`; the new setup now uses unique player names. These cases had not reached their behavioral assertions. No behavioral retry was run.
- The negative hidden-token source, existing AccessPolicy tests, 0004 storage negatives, restored effective-access test and both CI01 parametrizations were not in the failure list. This does not qualify the other new cases.
- After this pass: corrected setup uniqueness, scoped the delayed clock hook to its target DTO, bounded repeated-object audience work per expiry batch, restricted active-grant loading to unexpired rows, fenced receipt capture after complete fanout, added publication-failure/malformed-ACL negatives, and extended the projection lease to initial campaign reads. Those final changes are **NEEDS TEST** on CI.
- `git diff --check` — **PASS**. `python3 scripts/check-doc-links.py` — **PASS**, 402 local links/fragments at the verification point.

## Acceptance matrix

| Original ID / criterion | Status | Qualification |
| --- | --- | --- |
| F01 / ACL-G213 / REG-11,25,26 | NEEDS TEST | Hidden-source HTTP/WS regression passed; inactive/visible-source parametrizations hit setup failure; browser anti-laundering passed. |
| F02 / PB12-AC-09 / delayed HTTP freshness | NEEDS TEST | New list/search/item cases reached setup failure; final tests await CI. |
| F03 / REG-08,09,10 / bounded tracking | NEEDS TEST | Existing expiry and real browser expiry passed; new multi-tab/cap and publication-failure cases await CI. |
| F04 / REG-03 | NEEDS TEST | Real injection/rollback cases exist but hit setup failure. Successful deletion compatibility tests passed. |
| F05 / ACL-G211,215 / REG-28 | PASS / NEEDS TEST | Real browser security purge and late-catalog rejection passed. Final initial-campaign lease extension awaits CI. |
| F06 / persisted type checks | PASS / NEEDS TEST | Independent DDL/ORM negative checks passed. Added corrupt-loader/ACL mutation refusal cases await CI. |
| PB12-AC-12 / REG-07 | NEEDS TEST | Actual queued WS test exists; fixture failure prevented its behavioral execution. |
| ACL-G214 / REG-22 | PASS | Backup/restore + actual restored policy/media access and attachment bytes passed. |
| CI01 / PB21 legacy state | PASS / NEEDS TEST | Both parametrizations passed; final receipt capture fence awaits CI. |
| CI02 / Chromium scenes | PASS | Actual player upload, foreign-portrait denial, FoW, sprites, stage reuse, hidden tokens passed. |
| Full local backend suite / build | FAIL | Failures and subsequent unverified fixes above; no green claim. |
| B2/B3 beyond mandatory B1, PB13/22/23/24/25 | DEFERRED | Outside this correction; no API/framework expansion. |

## CI registration

Push Fast CI checks the correction branch HEAD. Existing non-draft PR #117 triggers Full CI for its new test merge. Run IDs, URLs, observed statuses and exact head/base/test-merge metadata are recorded in the accompanying PR handoff without waiting for completion. Recent executed Fast CI runs took approximately 1:45–2:17; Full CI approximately 3:31–4:34. Historical results are duration estimates only and do not qualify the correction.

## Scope and review boundary

Changes concern B1 media source authorization, HTTP/WS projection freshness, expiry resync, atomic integrity checks, persisted types and the minimum client purge. No B2 gameplay permissions API, new lock manager, framework, dependency or CI gate change. No production DataHome operation, no historical migration rewrite, no force push, no merge, no Issue closure. The independent reviewer must review the published correction HEAD; this report is implementation evidence, not independent approval.

## Exact failed test IDs from the local pass

```text
FAILED server/tests/test_handlers.py::test_ping_broadcast_without_seq - Asser...
FAILED server/tests/test_pb12_corrections.py::test_f01_committed_token_source_read_authorization_and_rollback[inactive]
FAILED server/tests/test_pb12_corrections.py::test_f01_committed_token_source_read_authorization_and_rollback[visible]
FAILED server/tests/test_pb12_corrections.py::test_f02_expiry_after_dto_before_http_headers[False-list]
FAILED server/tests/test_pb12_corrections.py::test_f02_expiry_after_dto_before_http_headers[False-search]
FAILED server/tests/test_pb12_corrections.py::test_f02_expiry_after_dto_before_http_headers[False-item]
FAILED server/tests/test_pb12_corrections.py::test_f02_expiry_after_dto_before_http_headers[True-list]
FAILED server/tests/test_pb12_corrections.py::test_f02_expiry_after_dto_before_http_headers[True-search]
FAILED server/tests/test_pb12_corrections.py::test_f02_expiry_after_dto_before_http_headers[True-item]
FAILED server/tests/test_pb12_corrections.py::test_f04_corrupt_chain_ws_delete_rolls_back_every_row[character.delete-missing_target_user]
FAILED server/tests/test_pb12_corrections.py::test_f04_corrupt_chain_ws_delete_rolls_back_every_row[character.delete-missing_grantee]
FAILED server/tests/test_pb12_corrections.py::test_f04_corrupt_chain_ws_delete_rolls_back_every_row[character.delete-missing_creator]
FAILED server/tests/test_pb12_corrections.py::test_f04_corrupt_chain_ws_delete_rolls_back_every_row[player.delete-missing_parent_acl]
FAILED server/tests/test_pb12_corrections.py::test_f04_corrupt_chain_ws_delete_rolls_back_every_row[player.delete-missing_object]
FAILED server/tests/test_pb12_corrections.py::test_f04_corrupt_chain_ws_delete_rolls_back_every_row[player.delete-foreign_creator]
FAILED server/tests/test_pb12_corrections.py::test_f04_corrupt_chain_ws_delete_rolls_back_every_row[player.delete-invalid_override]
FAILED server/tests/test_pb12_corrections.py::test_reg07_actual_queued_access_stamp_blocks_owner_downgrade
FAILED server/tests/test_pb12_corrections.py::test_f03_expiry_unknown_id_two_tabs_resync_reconnect_restart
FAILED server/tests/test_pb12_corrections.py::test_f03_more_than_4096_expiries_progress_without_duplicates
```
