# PB-13 — protected media implementation

Related: #54. BASE: `eb0920752065da5c592cb6369986c9c33f16628d`.
The implementation commit is the PR HEAD (recorded in the PR evidence).
Draft; independent review and subsequent non-Draft Full CI remain required.

## Contract and scope

`GET /api/media/{canonical-upload-name}/{thumbnail|preview}` returns protected
WebP, bounded to 160×160 or 480×300. It accepts only existing canonical
32-hex PNG/JPG/WebP filenames. No paths, remote fetches, arbitrary dimensions,
or transforms. The route uses the existing campaign/session admission and
`can_read_media` before generation/cache lookup. Original URLs stay unchanged.
The existing private/no-store, Cookie variance, header/chunk freshness and
pathsend prohibition also apply to derivatives. Scene previews retain GM-only
access and additionally witness the exact scene/background source on delivery.

Pillow decoding/generation remains off the event loop, with the existing
40-million-pixel budget and lock. Missing, symlink or invalid source returns
404 even with a cached result. A valid cached WebP must fit its fixed bounds
and 2 MB; invalid entries are regenerated or refused. Cache is outside public
uploads. Original bytes are never rewritten/deleted. Existing preview cache
names and canonical upload/backup format remain compatible; cache can regenerate.
These are conservative safety bounds, not a performance/SLA claim.

Approved Decision A: capture the caller's referenced pending leases from canonical
handler output, retire them synchronously immediately after successful DB commit,
before publication/another await. Failed/uncertain commit keeps the existing
rollback/HOLD semantics. No read-triggered retirement. Existing operation admission
prevents commit→detach interleaving. There is no new DB schema or persisted lease.
All production reference-bearing mutation families reuse dispatcher output:
Character create/copy/SRD/import/reimport/update/list/counter (`character.created`
or `character.saved`), token add/update, scene background update. Ownership transfer
and delete introduce no new media references. Transient drag-preview is not attachment.

The mob catalog alone requests a thumbnail using campaign-aware `contextualUrl`.
Full-size scene/sheet rendering and persisted portrait/token/background URLs retain
originals; existing client purge/reset architecture is unchanged.

## Future portrait framing compatibility

Derivatives depend only on source and fixed variant. They contain no character ID,
position, zoom or framing state. Original uploaded bytes and canonical source URL
are preserved, so different characters may later frame the same source independently.
The owner-approved PB-25 direction is non-destructive framing inside a fixed circle.
PB-13 adds no crop UI, persisted transform fields or crop endpoints; PB-25 still needs
its approved scope and technical contract.

## Acceptance evidence

Node IDs below are under `server/tests/`. New PB-13 cases passed in the full run;
the final focused run (including explicit additive API assertions) passed 36/36.
Previously accepted PB-02/PB-12 tests remain unchanged and ran in the full suite.

| Requirement | Exact test nodes / evidence | Result |
| --- | --- | --- |
| ACL-G206/G207: original + thumbnail + preview; foreign campaign / anonymous | `test_pb13_cross_campaign.py::test_original_and_derivatives_never_cross_campaign` (both visibility configurations × 3 representations) | 6 PASS |
| Unauthorized pending and hidden Character; cache hits after revoke | `test_pb13_media.py::test_protected_derivative_pending_and_committed_revoke[thumbnail]`, `[preview]` | 2 PASS |
| ACL-G210/G215: expiry before headers / between chunks | `test_pb13_media.py::test_expiry_rechecked_before_headers_and_every_chunk` (3 representations × 2 phases) | 6 PASS; 404 or transfer abort after exactly one 16-byte chunk |
| ACL-G206/G216: hidden vs active background; alternative committed reference; All/temporary read cannot launder attachment | `test_pb13_media.py::test_background_alternative_reference_and_no_read_grant_laundering` (3 representations) | 3 PASS; actual WS refusal + canonical Character equality |
| Pending actor/session/campaign/generation/TTL/capacity/process-memory reset | `test_pb13_media.py::test_pending_scope_capacity_and_transient_restart_contract` | PASS; controlled monotonic clock and fresh/cleared map; process-memory reset model, not an OS restart test |
| Existing session/auth scope and hidden/inactive token media | `test_pb02_projection.py::test_authentication_scope_and_unplaced_owned_editor_image`; `test_pb02_projection.py::test_revoked_expired_foreign_and_changed_role_sessions`; `test_pb12_corrections.py::test_f01_committed_token_source_read_authorization_and_rollback` | PASS in full suite |
| F01: actual attach→detach without expiring TTL | `test_pb13_media.py::test_commit_detach_consumes_pending_without_ttl_expiry`; `test_pending_retirement_uses_actual_attachment_commit_and_rollback` in the same file (character/token/scene) | 4 PASS; source survives; rollback preserves lease |
| F01: delete/ownership transfer never revives lease | `test_pb13_media.py::test_consumed_lease_never_returns_after_delete_or_transfer` (3 representations × 2 mutations) | 6 PASS, real WS mutations |
| F02: existing GM scene-preview exact source before headers/every chunk | `test_pb13_media.py::test_scene_preview_rechecks_exact_background_source[headers]`, `[chunk]`; `test_handlers.py::test_scene_preview_is_small_cached_gm_only_and_background_change_published` | PASS |
| Missing/corrupt source, corrupt/private cache, strict traversal/variant validation | `test_pb13_media.py::test_derivative_cache_source_validation_and_strict_inputs[thumbnail]`, `[preview]`; `test_scene_upgrade.py::test_preview_rejects_urls_traversal_corrupt_and_oversized_images` | PASS |
| Original storage/backup and gm_private/owner-readable compatibility | `test_pb12_migrations.py::test_backup_and_restore_preserves_0004_acl_and_grants`; `test_instance_backup.py::test_backup_wal_snapshot_and_unicode_media`; `test_access_policy_b1.py::test_acl_modes_whitelist_projection_gm_private_and_search` | PASS in full suite |
| Existing API unchanged + new additive route | `test_backend_contracts.py` (4 nodes) | PASS focused; legacy fingerprints preserved |
| Browser derivative consumer + canonical full-size source | existing `network.test.mjs` B06 identity extended | PASS in corrected network suite |
| Future framing/source compatibility | `web/tests/upload.test.ts` protected thumbnail test; original byte equality in PB13 tests | PASS; no framing implemented |

## Causal RED → GREEN

On BASE, the initial three tests failed behaviorally: both derivative routes returned
404 instead of 200; real Character attach→detach returned original 200 instead of
404 without TTL expiry. The same cases pass after implementation.

In an isolated BASE archive with the new scene-preview regression, both phases
failed: obsolete preview returned 200 before headers and did not raise between
chunks. With the correction both phases pass. No stale boundary was accepted as PASS.
No separate refactor phase was needed.

## Qualification

- Full backend: `python -m pytest server/tests -q -n 4 --dist loadfile`:
  **1536 passed, 2 failed, 2 skipped**, 85.31 s. The two failures were existing API
  characterization snapshots seeing the explicitly approved additive endpoint
  (`test_openapi_contract_unchanged`, `test_rest_and_websocket_route_registry_unchanged`).
  Added PB13 to additive paths and asserted its exact GET/path-parameter/handler
  contract; existing API hashes remain unchanged. Focused follow-up of contracts
  and all new media tests: **36 passed**, 17.09 s. Full backend was not blindly repeated.
- Scripts unittest: **54 PASS**.
- Frontend: **176 PASS + 1 Python/TypeScript contract PASS**. First sandbox execution
  obscured per-test counts and the contract failed `spawnSync ... EPERM`; rerun with
  subprocess permission gave the actual counts above. No assertion was weakened.
- TypeScript + Vite: **PASS**; existing >500 kB chunk advisory only.
- Chromium scenes group: **7/7 PASS**, including private lazy scene previews.
- Initial Chromium auth: **6/7 PASS**. New B06 assertion tried to open nested
  “Мобы и NPC” while the parent “Персонажи” panel was closed; locator timeout
  8000 ms at the added click, screenshot confirms Chat panel. Corrected fixture
  opens the parent panel first. Original failure retained; no timeout change.
- Corrected network suite: **4/4 PASS**, 60.92 s, including actual protected
  thumbnail loading in B06, original URL persistence and all previous reconnect/
  purge/permissions assertions. Other auth cases passed in the original group;
  the complete auth group was not rerun.
- `git diff --check`: PASS before publication.

Browser identities/inventory unchanged: **45 primary + 9 HTTP UUID executions**.
No dependencies, migrations, production DataHome, AccessPolicy redesign or future
material/asset/handout models. Cached/client-downloaded bytes cannot be revoked;
server denies new unauthorized requests and terminates stale transfers. PB-13
completion/Issue closure is not claimed before independent review and Full CI.

## Correction 01 — acceptance coverage

Reviewed HEAD: `9f324311541e5c11c3328a5873bd77f0b3e3ea12`.
Production files unchanged; F01/F02 accepted contracts preserved.

F03 additions in `server/tests/test_pb13_media.py`:

- `test_acl_matrix_and_serialized_revoke[original|thumbnail|preview]`: actual
  HTTP GM-only → All → Selected → GM-only, selected/nonselected players,
  receipt drain after each real WS mutation. Last basis removed: all three URLs 404.
- `test_pending_http_scope_and_retirement[original|thumbnail|preview]`: real
  upload/read routes; same valid session 200, other actor and same actor's new
  session 404; explicit foreign campaign/stale generation 409; controlled TTL,
  bounded capacity eviction and transient map reset deny old URLs. Existing pure
  metadata test retained. Reset is explicitly not an OS process restart claim.
- `test_ws_revoke_waits_for_admitted_media_response[original|thumbnail|preview]`:
  real WS revoke queued while HTTP response holds campaign admission; the ACK
  cannot arrive before any headers/body emission completes. After completion,
  revoke replies, receipts drain, next HTTP request is 404. No lock changes,
  sleeps, direct DB mutation or timeout extension. Thread events provide ordering;
  bounded waits fail the test rather than hiding a refusal. Expiry is distinct:
  clock expiry can happen within the admitted response and existing per-chunk
  expiry tests still require immediate denial/abort. Existing scene-source DB
  mutation test is **defensive fault injection**, not a reachable concurrent WS
  ordering through the production admission lock.

Execution: focused existing PB13 files **38 PASS** (18.91 s); added admission
ordering parametrizations **3 PASS** (3.04 s). Initial 34 PASS / 4 setup failures
were duplicate fixture account names across parametrizations (`400 такое имя уже
есть`); fixed unique names. These setup failures were not counted as coverage.
No production RED/defect is claimed by this test-only correction.

F04 extends the existing B06 identity, without inventory changes (45 + 9).
It creates an isolated unplaced Character with a unique source and no alternate
token/background reference. Actual player requests deny before Selected access,
load thumbnail/preview after authoritative Character publication, then deny after
final-basis revoke, purge the sheet image and remain denied after authenticated
reload/reconnect. The existing player portrait UI retains canonical original src;
a **test transport fixture** fulfills that image request using the actual protected
thumbnail response. Production thumbnail catalog remains GM-only; this is not a
claim that a new native player thumbnail consumer was implemented. Existing PB12
purge/reconnect assertions are retained; store projection and connected-state
barriers are explicit. Browser result and fresh Fast CI are recorded in the PR.

Correction 01 Chromium auth complete group: **7/7 PASS**, 102.37 s; extended
B06 **PASS**, 13.55 s. `git diff --check`: PASS. Only three files changed:
this report, `server/tests/test_pb13_media.py`, `web/tests/browser/network.test.mjs`.
F03/F04 correction evidence is ready for independent acceptance; no production
vulnerability or production change is claimed. Native player thumbnail UI remains
outside this test-only correction, as explicitly described above.

## Correction 02 — revoke ordering fixture

Previous HEAD: `42c02fe2c06c7b6af090958fc798d78e2e47c984`.
F01/F02/F04 remain accepted. Only the ordering test and this report change.

Correction 01 Fast push 49023138829 / Fast PR 49023138685 both failed:
1547 passed, 1 failed, 2 skipped. The original representation timed out waiting
for the worker reply (`done=False`); its worker raised WebSocketDisconnect.
Those historical runs did not record close code or per-response timing.

Controlled causal reproduction (temporary instrumentation, not shipped): keep
16-byte chunks and hold admitted delivery until the real admission timer fires.
Actual server receipt was observed before the command attempted admission.
Admission wait **2.001779 s**, HTTP admission error **409**, actual server-originated
WS close **4413**, HTTP response **3.275665 s / 175 chunks**, commit attempts **0**,
persisted ACL **all**. Worker exception `WebSocketDisconnect` was captured before
WS context teardown. This reproduces the failure mechanism: the fixture assumed
an eventual ACK although campaign admission intentionally rejects a command when
the response outlasts its 2-second bound. It confirms the timeout mechanism;
the exact elapsed time/close code of historical CI failures cannot be recovered
from their existing logs. No production defect or timeout increase is proposed.

Permanent correction retains all three representations and real HTTP/WS:

- Warm the derivative, size the FileResponse for three data chunks (at most one
  additional terminal empty body), rather than hundreds of 16-byte chunks.
- Observe the exact command ID at `handle_raw`, then its real operation boundary
  in the same asyncio task while HTTP owns campaign admission. Wrappers delegate
  to unchanged production operation/commit; no lock is replaced or bypassed.
- Before each emitted header/body, query persisted ACL `all` and assert no target
  commit attempt. Target commit wrapper requires final body emission first.
- After delivery require matching successful ACK, exactly one commit, canonical
  persisted ACL `gm_only`, receipt drain and subsequent HTTP **404**.
- Capture worker exceptions and raise them in the main test; bounded join/close/
  final join prevents an owned worker surviving teardown. Disconnect cannot PASS.
- Existing separate 16-byte per-chunk expiry regressions remain byte-for-byte
  unchanged. Clock expiry differs from serialized WS revoke.

Corrected ordering run: **3 PASS**, 1.86 s. Measured response/admission waits:
original **0.028862 / 0.028714 s**, thumbnail **0.023851 / 0.023864 s**, preview
**0.015116 / 0.014989 s**. Each had one post-final-body commit, no worker errors,
and the required ACK/DB/404 assertions. These are execution evidence, not SLA.
Focused/full backend and exact new HEAD/Fast CI evidence follow in the PR.

Correction 02 qualification on the final test diff: focused PB13 **41 PASS**
(17.69 s); full backend `python -m pytest server/tests -q -n 4 --dist loadfile`:
**1548 passed, 2 skipped**, 70.52 s. `git diff --check`: PASS. No retries,
timeout extensions, browser changes or production changes. Fresh Fast push/PR
run IDs, exact HEAD and final results are registered in the PR conversation.
