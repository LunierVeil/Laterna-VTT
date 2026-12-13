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

## Correction 01 — F01–F04

Reviewed previous HEAD: `a5b1b1cafaf0361b550e4ec07dd1acbfa799d158`.
BASE remains `7b5726a582eb04eebf2aaaee6ae7df5eb32c0caf`. Corrected HEAD and fresh
Fast push/PR run evidence are recorded in the PR conversation, avoiding a
self-referential commit hash. This section supersedes the earlier UI coverage
limitation and pending-publication statements above.

### Causes and minimal changes

- **F01:** `payload.get('settings')` conflated omission with explicit null.
  The admitted GM handler now requires presence before interpreting null. Real
  WS regression `test_pb14_policy.py::test_omitted_or_malformed_settings_cannot_recover_dark_scene`
  asserts errors for omitted/malformed input, exact scene equality (including seq
  and configuration), protected player handshake and explicit flag-off recovery.
  Existing flag-on/flag-off explicit null coverage remains intact.
- **F02:** the source form did not hydrate selected canonical records and submitted
  defaults for every field. Create and edit are now distinct; canonical source
  changes remount local drafts, and edit submits only changed fields. Unchanged
  coordinates, anchor, radii, visibility and disabled state survive radius edits.
  Vision range drafts also remount on canonical changes. Matching errors discard
  drafts and reload the selected source. Real socket availability and send refusal
  are checked. ACK alone cannot settle pending: a same-scene authoritative read or
  snapshot must reach its committed seq. Ticket fencing prevents late HTTP from
  overwriting newer snapshots. Disconnect/context reset clears data/drafts/pending;
  one 10-second bounded local workflow uses existing read-only resync without
  mutation replay when ACK/read is lost. No global state or new transport.
- **F03:** absent scene-scoped token anchors were silently skipped, allowing ambient
  full to authorize from corrupt configuration. Structural anchor validation now
  precedes recipient exclusion; invalid references yield own-only/unavailable.
  Valid GM-private or independently excluded anchors remain excluded without
  revealing metadata. No schema/migration change. Unit cases include private and
  public corrupt references. Real HTTP/WS defensive fault injection:
  `test_pb14_policy.py::test_corrupt_fk_valid_foreign_or_missing_anchor_fail_closed[False/True]`;
  the foreign token actually exists in another scene and satisfies ordinary FK.
  Injected records are cleaned in finally; this is not a reachable command path.
- **F04:** runtime evidence extends existing PB14 fixtures and the existing PB03
  browser probe identities. No new browser inventory identity; 45+9 retained.

### Runtime acceptance evidence

All backend node IDs below are under `server/tests/`.

| Requirement | Executed evidence |
| --- | --- |
| Independent two-player discovery/loss; multiple-PC personal union; pre-existing independent Character ACL | `test_pb14_policy.py::test_two_players_live_personal_union_anchor_transitions_and_acl`: actual REST/WS, second Alice PC enables discovery, disabling it removes discovery, moving Bob enables Bob only; selected Character ACL established before darkness survives |
| Hidden/GM-layer/ineligible token anchors cannot illuminate or disclose source identities | Same real two-player test: manual fog, explicit GM-layer transition, player visual sources empty; no target/source IDs; canonical GM layer is changed only by the explicit GM command. Unit `test_pb14_lighting.py::test_pre_light_anchor_eligibility_personal_union_and_secrecy` retains out-of-range exclusion |
| Previously delivered token removed live | Same test receives actual player snapshot after public-to-GM light change and asserts target and source IDs absent |
| Queued stale player projection fails at actual send; authorized reconnect | `test_pb14_policy.py::test_committed_change_fences_stale_player_frame_and_fresh_reconnect[light/observer]`: real handshake contains NPC, controlled queued witnessed frame contains NPC, committed mutation invalidates it, intended boundary closes 1013; no stale NPC frame; fresh HTTP/WS denies NPC |
| Independent media bases vs loss of visibility-only final basis | Existing `test_pb14_policy.py::test_darkness_media_denial_preserves_independent_acl[original/thumbnail/preview]`: real HTTP 200 → 404 on darkness; independent Character ACL restores authorized media |
| Actual form creation/editing/reconciliation and renderer transitions | `web/tests/browser/visual-lighting.mjs`, existing `PB03: real light, personal FoW, doors, movement, manual fog and lifecycle`: private disabled creation, canonical selection, radius-only preservation, stale visibility draft reset, explicit public change, token selection, real rejection, actual vision enable/disable/range, canonical range update; successful ACK with both HTTP/snapshot held cannot unlock, delivery reconciles; disconnect discards draft; source movement/restart and Bright/Dim/Darkness retained |

### RED and qualification history

- Behavioral RED before backend changes: 3 failed assertions. Omitted settings
  returned event rather than error; both corrupt-reference variants included NPC
  instead of own-only. An earlier sandbox run emitted no result and was terminated;
  it is not RED/PASS evidence. Permitted isolated runtime completed RED in 0.82s.
- Focused backend after correction: 20 PASS (9.26s); added player-fence variants
  2 PASS (1.68s). Full backend below includes all final backend cases.
- One new two-player fixture initially sent token.update using a nonexistent `set`
  wrapper. Its expected empty source assertion failed. Corrected to the actual
  flat `layer` wire field; assertions unchanged.
- Chromium initial setup failed because `/usr/bin/chromium` is absent; pinned
  Playwright Chromium was used. Next probe exposed a missing exact accessible
  visibility label; explicit aria-labels correct the existing form. Next behavioral
  failure was canonical radius `100 != 21` after rejection (selection reset to new
  source). Selection is now preserved while the rejected draft reloads. Full probe
  then 2/2 PASS (77.74s), with all previous assertions intact.
- Complete backend `python -m pytest server/tests -q -n 4 --dist loadfile`:
  **1572 passed, 2 existing skips**, 87.43s.
- Complete frontend: **176 PASS**; Python/TypeScript contract **1 PASS**;
  scripts unittest **54 PASS**; TypeScript + Vite **PASS** (existing chunk-size advisory).
  Sandbox Node output was file-level only and contract failed without assertion;
  permitted subprocess runtime provided the actual 176+1 evidence.
- Chromium scenes **7/7 PASS**. Auth and final focused probe evidence follow in PR.
- No assertions, inventory, lifecycle timeouts or CI gates weakened. No migration,
  dependency, private repository, production DataHome or PB15/16/17 change.

Final independent acceptance and non-Draft Full CI remain required. Local headless
performance samples are synthetic and not a production SLA; accepted limits and
prior raw performance evidence remain unchanged.

Final follow-up: Chromium auth **7/7 PASS** (115.32s). Focused final real-light
probe **1/1 PASS** (63.97s), after adding explicit failed-send/no-replay assertions
and a delayed real persisted worker result: canonical private-light transition
advances generation before old delivery, old response cannot paint, current dark
mask subsequently paints. The preceding full standalone probe was **2/2 PASS**;
unchanged performance identity was not repeated for this test-only follow-up.
Final TypeScript/Vite PASS, doc links **526 PASS**, `git diff --check` PASS.

Correction scope: seven files (two production backend helpers, one existing UI,
three existing test/probe files, this report). No other production contracts changed.
F01–F04 are implemented and locally qualified; closure awaits independent review
of the corrected SHA. Fresh Fast CI evidence belongs to that exact published SHA.

## Correction 02 — final F04 acceptance evidence

Previous HEAD `8488b5c4040a531cb93f9d9e09c2028a749be30e`; accepted BASE unchanged.
Tests and this report only; F01–F03 remain independently closed. Corrected SHA
and fresh Fast push/PR evidence are recorded in the PR conversation.

- **F04a:** existing `test_two_players_live_personal_union_anchor_transitions_and_acl`
  now holds both Alice and Bob WS sessions concurrently through public/private
  source changes, disabling Alice's second observer, moving Bob's observer,
  covering the anchor with manual fog, moving it while independently hidden,
  restoring its hidden position and revealing it. Initial visibility differs.
  Every transition matches the committed seq event and uses existing `drain`:
  receipts captured under operation admission, awaited outside with 5s bound.
  WS receive is bounded at 5s; after actual-send receipts, remaining frames are
  drained without sleeps or timing guesses. Unchanged recipients correctly receive
  a committed event without a redundant snapshot; changed recipients must deliver
  their new projection. Both views assert recipient-specific NPC visibility,
  absent source identities and no unauthorized target data/light effects. Hidden
  movement additionally checks unique x/y values 287/113 are absent recursively
  from all delivered coordinate fields. GM HTTP reads verify canonical token layer
  remains `tokens` throughout automatic discovery/loss. Existing HTTP, explicit
  GM-layer exclusion and stale-frame/reconnect assertions are preserved.
- An ID-only fog removal addressed to a recipient that previously received the
  token is a required purge. The test permits only that known ID in the existing
  remove_tokens field; new recipients and all other protected data remain denied.
- **F04b:** existing `test_darkness_media_denial_preserves_independent_acl`
  original/thumbnail/preview parametrizations preserve visibility-only 200→404.
  They then restore visible state, establish selected Character ACL, verify 200,
  enter darkness and verify token absence plus Character/media 200, revoke that
  final ACL via actual GM command and verify Character/media 404 in darkness.
- Fixture development first expected a snapshot for unchanged Bob and hit its
  bounded receive timeout. Corrected to the actual no-op recipient contract.
  A subsequent assertion identified the legitimate fog remove_tokens purge of a
  previously delivered ID; evidence now explicitly distinguishes purge from new
  disclosure. Neither observation establishes a production defect. No production
  code, authorization, assertions outside these added acceptance checks, timeouts,
  browser identities or CI configuration changed.

Qualification results and exact corrected HEAD follow in the PR conversation.
Independent final F04 acceptance remains required. No Ready/merge/Issue closure.

Correction 02 local qualification: focused PB14 policy/kernel/migration tests
**24 PASS** (9.06s); complete backend `-n 4 --dist loadfile` **1572 passed,
2 existing skips** (72.30s). `git diff --check` PASS; 526 local doc links PASS.
Only this report and `server/tests/test_pb14_policy.py` changed. No unrelated
frontend/browser reruns are needed for this test-only evidence correction.
