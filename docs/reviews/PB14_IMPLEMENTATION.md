# PB-14 — persisted lighting / authoritative vision

Related #55. BASE `7b5726a582eb04eebf2aaaee6ae7df5eb32c0caf`.
Implementation HEAD is recorded in the Draft PR. Independent acceptance and
non-Draft Full CI remain required; this report does not authorize Ready/merge.

## Contract

Migration `0005_persisted_lighting` follows the immutable 0004 head. It adds
nullable Scene.lighting_json, Token.vision_json and canonical light_sources with
discriminated scene-point/token-center anchors, bright/dim outer radii, enabled
boolean and public/gm visibility. Existing emits_light/vision_range and all prior
migrations remain unchanged. Upgrade leaves settings NULL and creates no lights;
there is no implicit legacy conversion or activation.

`scene.lighting` is an admitted GM-only scene mutation: `op=scene` (explicit
ambient none/full or settings:null for deliberate legacy recovery), `vision`
(token_id, enabled, range:null|positive), `create/update/delete` (canonical source).
Updates patch supplied source fields against the current admitted record; the form
supplies explicit geometry, while enable toggles do not overwrite stale geometry. Sources use scene pixels;
there are at most 15 records, including disabled/private ones. Finite coordinates,
0<=bright<=dim, positive dim bounded by scene diagonal, source scope and types
are checked before successful commit. Fixed SQL CHECKs also reject malformed
anchor/radius/boolean/visibility values and infinities; global SQL bounds follow
existing MAX_SCENE_SIDE=8192, with tighter per-scene application validation.
Resize cannot strand an out-of-bounds source. Token/scene deletion retires sources
transactionally even on legacy SQLite connections with foreign_keys off, in
addition to declared FK cascades.

NULL scene settings mean existing behavior. Non-NULL means persisted opt-in.
Token vision NULL/disabled is not an observer; GM explicitly enables eligible PCs.
Range NULL adds no range cap; positive range bounds observer LOS and pre-light
source eligibility. No legacy number is read as vision or light configuration.

The exact existing lighting kernel now also classifies BRIGHT/DIM/DARKNESS/
UNAVAILABLE. Both circles have closed exact numeric boundaries; bright_radius=0
is a closed point, not disable. Bright takes precedence over dim, without summing
sources. Ambient full is bright but never skips observer LOS/manual FoW/ACL.
Binary `point_light` consumers retain their original interface and behavior.

Immutable committed capture includes geometry, tokens, Character ownership,
explicit observer config, source identities and scene settings in one stamp.
Evaluation order: eligible personal owned linked dnd5e PCs -> union of independent
geometry/range/manual-FoW predicates -> independently eligible public anchors ->
recipient lighting -> final object visibility -> existing authorization/fences.
GM-layer/hidden anchors cannot illuminate themselves into disclosure. GM sources
and their effects are excluded before player lighting. No movement permission or
companion grants observer eligibility. Discovery is derived per recipient; persisted
layer/manual hiding is never changed. Own-token management exceptions remain.

Opted-in scenes retain fail-closed policy if feature flag is disabled, calculation
fails, observer/source/geometry is unavailable or existing budget is exhausted.
They do not fall back to broader legacy delivery. Only explicit admitted GM
settings:null returns to legacy, including recovery while flag-off. Live WS recovery replaces the opaque snapshot
without reload. Runtime feature-flag state also participates in the capture witness. Persisted
settings survive unavailable states. Existing 32-token/200-wall/1 MB, single
worker/0.5 s CPU and campaign admission/delivery limits are unchanged.

Lighting affects scene-derived token/media visibility. Character ownership, ACL,
temporary grants and independent committed references remain separate. Original,
thumbnail and preview authorization reuse the existing can_read_media union and
actual-send HTTP/WS freshness. No AccessPolicy redesign or new permission store.

## Projection / renderer / UI

Scene reads/snapshots carry safe recipient visuals. Players receive no source IDs,
anchor IDs, GM source metadata or management settings; only independently permitted
effective public coordinates/radii and own eligible observer positions/ranges.
Source mutation events are sanitized noop to players; authoritative resync delivers
visibility additions/removals only when appropriate. Hidden geometry is not supplied
to the worker: incomplete safe geometry keeps an opaque visual fallback. GM alone
receives canonical management sources and vision settings. Captured input identity
invalidates stale queued frames even for same-effective metadata changes.

Existing worker/layer render distinct regions. RGB max-light composition is converted
to mask opacity once for Model B, so DIM overlaps do not become BRIGHT. Legacy binary
rendering retains its prior path. Observer masks form a personal union with range
clipping. Owned buffers, bounded queue, generation rejection and disposal are retained.
GM receives post-mutation authoritative snapshot; players use existing resync envelopes.

Minimal GM controls reuse the existing lighting settings panel, including source
creation/replacement/toggle/delete, both anchor types, ambient/legacy recovery and
explicit token vision/range. Actual socket availability and a synchronous pending
command ref gate dispatch. Pending is released after matching command event and
authoritative read/snapshot; error/disconnect reset pending/context. Persisted URLs,
one-store boundaries and unrelated gameplay controls remain unchanged.

## Acceptance / evidence

All paths below are under server/tests unless noted. PASS is limited to the stated
execution; tests not executed are not inferred from architecture inspection.

| Requirement | Evidence |
| --- | --- |
| Exact bright/dim boundaries, overlap priority, binary compatibility, invalid bright input | `test_pb14_lighting.py::test_model_b_closed_boundaries_priority_and_binary_compatibility`, `::test_invalid_bright_radius_rejected`; retained `test_lighting.py` (kernel profile 92 PASS) |
| Personal union, independent two-player discovery/loss, no layer mutation, anchor eligibility before illumination, hidden/moving/private anchors and no anchor identity leak | `test_pb14_lighting.py::test_pre_light_anchor_eligibility_personal_union_and_secrecy` |
| PF01 flag-off/invalid geometry/config/budget never broadens; explicit recovery; automatic NPC discovery | `test_pb14_lighting.py::test_opted_in_invalid_geometry_and_budget_never_broaden`; real `test_pb14_policy.py::test_real_optin_discovery_flag_off_recovery_and_acl_independence` |
| PF03 independent Character/media basis survives darkness; visibility-only basis denied | `test_pb14_policy.py::test_darkness_media_denial_preserves_independent_acl[original]`, `[thumbnail]`, `[preview]`; retained PB12/PB13 temporary-grant/media tests |
| Stale actual-send management snapshot after real committed mutation | `test_pb14_policy.py::test_source_mutation_fences_queued_management_snapshot`: intended 1013, never accepts stale snapshot; canonical post-commit read verifies new ambient |
| Disabled sources count toward 15; invalid/range/foreign-campaign token targets, unauthorized WS operations and rollback | `test_pb14_policy.py::test_mutation_refusal_limits_and_rollback_preserve_canonical_rows`: real WS refusal and exact canonical scene equality; explicitly owned foreign-campaign fixture cleanup |
| Real token-anchor create and removal without FK pragma dependence | `test_pb14_policy.py::test_actual_token_anchor_create_and_delete_cascade_without_fk_pragma` |
| 0004 upgrade, legacy values inert, SQL CHECK/FK cascades; backup/restore source+vision | `test_pb14_migrations.py::test_0004_upgrade_preserves_legacy_without_activation_and_sql_constraints`; `::test_current_backup_restore_preserves_sources_and_vision` |
| W3, source on obstacle, manual fog, invalid/unavailable/bounded CPU, legacy flag-off | Existing `test_pb04_w3.py`, `test_lighting.py`, `test_gameplay_visibility.py`, `test_visual_lighting.py` retained in backend cycle |
| Actual WebGL dim vs bright vs darkness, GM-private effect suppression, moving token anchor, restart/reload, old worker rejection/disposal | Existing `web/tests/browser/visual-lighting.mjs` identities extended, 2/2 PASS; actual readPixels and stage projections, not mocks |
| Campaign/session/purge/reconnect compatibility | Chromium auth 7/7; scenes 7/7. Existing PB12/PB13 assertions retained |

Additional UI behavior not explicitly covered by the canvas probe remains a review
limitation: it drives canonical source commands after checking existing scene UI,
rather than exercising every new source form input. No claim of exhaustive UI QA.
Cross-campaign/light target refusal is tested via an actual existing foreign token;
no new REST write endpoint is introduced.

## RED / qualification history

Focused RED on BASE worktree state: five new Model B assertions failed because
classification was absent. Initial collection import failure was corrected into
behavioral assertions and is not counted as RED. Green profile: 92 PASS including
existing binary tests. All subsequent fixture/runtime failures were retained.

First full `pytest server/tests -q -n 4 --dist loadfile`: 1460 PASS, 5 failures,
95 setup errors. Frozen Alpha fixtures used the mutable Scene mapper for INSERT/
SELECT and therefore referenced future lighting_json; head/column expectations
also still described 0004. Corrected fixture-only historical Scene mapper excludes
just the future property; frozen DDL and all existing historical values/assertions
remain. Existing migration tests now assert new head and retain 0004 parent/hash
checks. Existing-row comparison names original columns and separately checks new
nullable defaults. Corrected migration/storage follow-up: 77 PASS, 1 existing skip.

Corrected full backend: 1562 passed, 2 skipped (83.14 s). Subsequent focused final
PB14 set: 16 PASS (4.08 s), including the final token-source create/cascade tests,
invalid geometry and foreign fixture isolation. Full local count precedes those
last additional cases; exact published HEAD must additionally be checked by Fast CI (pending publication).

Frontend 176 PASS + Python/TypeScript contract 1 PASS; TypeScript/Vite PASS
(existing >500 kB chunk advisory only). Scripts 54 PASS. Chromium scenes 7/7,
auth 7/7. Standalone final visual/performance probe 2/2 PASS (46.55 s), baseline
archive probe 2/2 PASS (40.41 s). Browser inventory remains 45 primary + 9 HTTP UUID;
no required gate or timeouts changed. `git diff --check` checked before publication.

## Performance: evidence, not SLA

Raw accepted-baseline and candidate browser measurements:
[BASE](../performance/pb14-accepted-baseline.json),
[candidate](../performance/pb14-persisted.json),
[authoritative CPU](../performance/pb14-authoritative-cpu.json).
Existing synthetic PB00 30 tokens/200 walls/15 explicit lights, same local Linux
Intel i5-13600KF, headless WebGL, Vite development, eight warm sequential samples,
nearest-rank quantiles. Baseline archive uses exact accepted source and same installed
dependencies. No parallel pytest/browser workload during these measurement runs.

| Path | Median / p95 ms |
| --- | --- |
| Accepted BASE visual worker / paint | 24.1/30.6 ; 19.9/20.4 |
| Candidate binary compatibility worker / paint | 25.3/29.1 ; 19.6/20.1 |
| Candidate persisted worker / paint | 27.2/30.7 ; 25.4/32.5 |
| Persisted command-to-authoritative-paint | 178.92/230.89 |
| Pure authoritative legacy / persisted CPU | 1.50/1.57 ; 5.71/5.87 |

Pure CPU fixture uses the same deterministic PB00 geometry, an explicit owned PC,
15 explicit public sources, one warmup, eight direct samples, plus existing bounded
wrapper in one event loop. Both qualified bounded calls COMPLETE (2.94/6.50 ms).
An initial sandbox-only run reported a 500 ms timeout despite an idle worker and
fast direct samples; the unchanged script in the same permitted runtime environment
as backend tests completed both. This environment limitation is retained, not
misreported as production evidence or resolved by increasing CPU_SECONDS.

An initial extra pixel readback also regressed binary paint to ~24.4 ms median;
it was removed only for binary-only inputs after measurement. Model B needs the
max-intensity conversion and still costs more than binary. These samples are not
production capacity, FPS, GPU-memory proof or a supported SLA; exact authoritative
CPU fixture is not a replacement for end-to-end admission/delivery measurements.

## Scope / remaining qualification

No PB15 exploration state, PB16 editor, PB17 integration, detection rolls/darkvision,
SDK, new dependencies or AccessPolicy rewrite. No production DataHome or private
repository modifications. No Ready, merge, Issue closure or autonomous CI rerun.
Historical PB13-CI01 remains unreproduced, not fixed; evidence preserved.

Fast CI IDs and exact HEAD will be registered in the Draft PR after publication;
Previous publication attempts were blocked before execution by permission-review
timeouts; current publication/CI evidence belongs in the PR conversation. Final independent review
and non-Draft Full CI remain NEEDS TEST before any owner-authorized merge.
