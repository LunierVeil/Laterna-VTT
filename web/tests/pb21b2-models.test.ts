import { test } from "node:test";
import assert from "node:assert/strict";
import { computeHpBarLayout } from "../src/entities/token/model/hp-bar.ts";
import { canControlInstanceCombat } from "../src/entities/token/model/selection.ts";
import { formatSpeeds, parseSpeeds } from "../src/systems/dnd5e/model/speed.ts";
import {
  attackRollFormula,
  buildInstanceRichResources,
  extractActionSummary,
  normalizeCompoundDamageFormula,
  readInstanceSlots,
  signedBonus,
} from "../src/systems/dnd5e/model/action-card.ts";

test("computeHpBarLayout handles all Temp HP geometry edge cases without overflow", () => {
  // Missing / non-positive / non-finite max HP -> hidden
  for (const badMax of [undefined, 0, -10, Number.NaN]) {
    assert.equal(computeHpBarLayout(10, badMax, 5).visible, false);
  }
  assert.equal(computeHpBarLayout(undefined, 20, 5).visible, false);

  // temp_hp = 0 -> exact legacy bar
  const plain = computeHpBarLayout(15, 20, 0);
  assert.deepEqual(plain, { visible: true, mainRatio: 0.75, tempRatio: 0, healthRatio: 0.75, label: "15/20" });

  // main + temp < max
  const under = computeHpBarLayout(10, 40, 10);
  assert.deepEqual(under, { visible: true, mainRatio: 0.25, tempRatio: 0.25, healthRatio: 0.25, label: "10+10/40" });
  assert.ok(under.mainRatio + under.tempRatio <= 1);

  // main + temp > max -> proportional scaling within 1.0 width
  const over = computeHpBarLayout(40, 40, 10);
  assert.equal(over.visible, true);
  assert.equal(over.mainRatio, 0.8);
  assert.equal(over.tempRatio, 0.2);
  assert.equal(over.label, "40+10/40");
  assert.ok(over.mainRatio + over.tempRatio <= 1 + 1e-12);

  // main HP = 0 with Temp HP > 0 -> Temp HP segment still visible
  const zeroMain = computeHpBarLayout(0, 20, 10);
  assert.deepEqual(zeroMain, { visible: true, mainRatio: 0, tempRatio: 0.5, healthRatio: 0, label: "0+10/20" });

  // Current main HP > lowered max HP (with and without Temp HP)
  const overMaxNoTemp = computeHpBarLayout(30, 20, 0);
  assert.equal(overMaxNoTemp.mainRatio, 1);
  assert.equal(overMaxNoTemp.tempRatio, 0);
  assert.equal(overMaxNoTemp.label, "30/20");

  const overMaxWithTemp = computeHpBarLayout(30, 20, 10);
  assert.equal(overMaxWithTemp.mainRatio, 0.75);
  assert.equal(overMaxWithTemp.tempRatio, 0.25);
  assert.equal(overMaxWithTemp.label, "30+10/20");

  // Negative legacy HP clamps main fill to 0 while keeping label and Temp HP segment safe
  const negNoTemp = computeHpBarLayout(-5, 20, 0);
  assert.deepEqual(negNoTemp, { visible: true, mainRatio: 0, tempRatio: 0, healthRatio: 0, label: "-5/20" });
  const negWithTemp = computeHpBarLayout(-5, 20, 6);
  assert.deepEqual(negWithTemp, { visible: true, mainRatio: 0, tempRatio: 0.3, healthRatio: 0, label: "-5+6/20" });
});

test("parseSpeeds and formatSpeeds preserve complex conditions losslessly around single speed string", () => {
  const ru = parseSpeeds("30 фт, полёт 60 фт (парение), плавание 30 фт");
  assert.deepEqual(ru, { walk: 30, fly: 60, hover: true, swim: 30, extra: [] });
  assert.equal(formatSpeeds(ru), "30 фт, полёт 60 фт (парение), плавание 30 фт");

  const en = parseSpeeds("30 ft., fly 80 ft. (hover), climb 20 ft., burrow 15 ft.");
  assert.deepEqual(en, { walk: 30, fly: 80, hover: true, climb: 20, burrow: 15, extra: [] });
  assert.equal(formatSpeeds(en), "30 фт, полёт 80 фт (парение), лазание 20 фт, копание 15 фт");

  // Complex conditional clauses survive round-trip verbatim
  const complex = parseSpeeds("30 фт, 40 фт в облике волка, полёт 50 фт");
  assert.deepEqual(complex.extra, ["40 фт в облике волка"]);
  assert.equal(formatSpeeds({ ...complex, swim: 20 }), "30 фт, полёт 50 фт, плавание 20 фт, 40 фт в облике волка");
  assert.equal(formatSpeeds(parseSpeeds("")), "");
  assert.equal(formatSpeeds(parseSpeeds(null)), "");
});

test("structured action card helpers build Shift/Alt attack rolls and compound damage formulas", () => {
  assert.equal(attackRollFormula(7, "normal"), "1d20+7");
  assert.equal(attackRollFormula(7, "advantage"), "2d20kh1+7");
  assert.equal(attackRollFormula(7, "disadvantage"), "2d20kl1+7");
  assert.equal(attackRollFormula(-2, "normal"), "1d20-2");
  assert.equal(attackRollFormula(0, "normal"), "1d20");
  assert.equal(signedBonus(4), "+4");
  assert.equal(signedBonus(0), "+0");
  assert.equal(signedBonus(-1), "-1");

  assert.equal(normalizeCompoundDamageFormula("1d8+4 + 2d6"), "1d8+4+2d6");
  assert.equal(normalizeCompoundDamageFormula("2к6 + 3 + 1к4"), "2к6+3+1к4");
  assert.equal(normalizeCompoundDamageFormula("1d10 − 1"), "1d10-1");
  assert.equal(normalizeCompoundDamageFormula("not a formula"), null);
  assert.equal(normalizeCompoundDamageFormula(""), null);

  const summary = extractActionSummary({
    action_kind: "melee",
    hit_bonus: 7,
    reach: "10 фт",
    damage: "1d8+4 + 2d6",
    damage_type: "рубящий, огонь",
    save_ability: "dex",
    save_dc: 15,
    recharge: "5-6",
    usage_limit: "1/ход",
    resource_id: "i-abc123",
  });
  assert.deepEqual(summary, {
    kindLabel: "Рукопашная атака",
    hitBonus: 7,
    reach: "10 фт",
    damageFormula: "1d8+4+2d6",
    damageType: "рубящий, огонь",
    saveLabel: "Спас. Лов СЛ 15",
    recharge: "5-6",
    usageLimit: "1/ход",
    resourceId: "i-abc123",
  });
});

test("PB21-B2-F06: readInstanceSlots keeps zero-max circles with remaining > 0 and respects ACL", () => {
  // Template max lowered 4 -> 0 while instance still has 3 remaining
  assert.deepEqual(
    readInstanceSlots({ slots: { "1": { total: 0 }, "2": { total: 2 } } }, { "1": 3, "2": 1 }, true),
    [
      { level: 1, total: 0, remaining: 3 },
      { level: 2, total: 2, remaining: 1 },
    ],
  );
  // When remaining is spent down to 0 and total is 0, circle disappears
  assert.deepEqual(
    readInstanceSlots({ slots: { "1": { total: 0 } } }, { "1": 0 }, true),
    [],
  );
  // Missing slots object in template still preserves instance remaining > 0
  assert.deepEqual(readInstanceSlots({}, { "3": 2 }, true), [{ level: 3, total: 0, remaining: 2 }]);
  // ACL-hidden state never fabricates remaining counts
  assert.deepEqual(
    readInstanceSlots({ slots: { "1": { total: 4 } } }, null, false),
    [{ level: 1, total: 4, remaining: undefined }],
  );
});

test("PB21-B2-F07: buildInstanceRichResources projects live token resources and equipment without ACL fabrication", () => {
  const data = {
    resources: [
      { id: "i-res1", name: "Легендарные", max: 3, rest: "turn" },
      { id: "i-res2", name: "Дыхание", max: 1, rest: "recharge" },
    ],
    equipment: [
      { id: "c-eq1", name: "Посох огня", qty: 2 },
    ],
  };
  assert.deepEqual(buildInstanceRichResources(data, { "i-res1": 1 }, true), [
    { id: "i-res1", name: "Легендарные", current: 1, max: 3 },
    { id: "i-res2", name: "Дыхание", current: 1, max: 1 },
    { id: "c-eq1", name: "Посох огня", qty: 2 },
  ]);
  assert.deepEqual(buildInstanceRichResources(data, { "i-res1": 3, "i-res2": 0 }, true), [
    { id: "i-res1", name: "Легендарные", current: 3, max: 3 },
    { id: "i-res2", name: "Дыхание", current: 0, max: 1 },
    { id: "c-eq1", name: "Посох огня", qty: 2 },
  ]);
  // ACL-hidden: current stays undefined, never fabricated as full/zero
  assert.deepEqual(buildInstanceRichResources(data, null, false), [
    { id: "i-res1", name: "Легендарные", current: undefined, max: 3 },
    { id: "i-res2", name: "Дыхание", current: undefined, max: 1 },
    { id: "c-eq1", name: "Посох огня", qty: 2 },
  ]);
});

test("PB21-B2-F08a: canControlInstanceCombat is fail-closed on missing/empty meId and allows authorized legacy tokens", () => {
  // GM always authorized (including legacy NULL state_json, shared, foreign, even without meId)
  assert.equal(canControlInstanceCombat({ isGm: true, meId: "gm", tokenOwnerId: null, characterOwnerId: "gm" }), true);
  assert.equal(canControlInstanceCombat({ isGm: true, meId: undefined, tokenOwnerId: "alice", characterOwnerId: "bob" }), true);

  // Authorized player with confirmed meId owning both token and mob template -> allowed (even when instance_state is null!)
  assert.equal(canControlInstanceCombat({ isGm: false, meId: "alice", tokenOwnerId: "alice", characterOwnerId: "alice" }), true);

  // Fail-closed: undefined, null, empty, or whitespace meId MUST NOT grant access even if owners match
  for (const badMe of [undefined, null, "", "   "]) {
    assert.equal(canControlInstanceCombat({ isGm: false, meId: badMe, tokenOwnerId: "alice", characterOwnerId: "alice" }), false);
  }

  // Unauthorized player (different meId)
  assert.equal(canControlInstanceCombat({ isGm: false, meId: "bob", tokenOwnerId: "alice", characterOwnerId: "alice" }), false);

  // Shared token (tokenOwnerId=null) even when player owns the Character
  assert.equal(canControlInstanceCombat({ isGm: false, meId: "alice", tokenOwnerId: null, characterOwnerId: "alice" }), false);

  // Mismatched owners
  assert.equal(canControlInstanceCombat({ isGm: false, meId: "alice", tokenOwnerId: "bob", characterOwnerId: "alice" }), false);
  assert.equal(canControlInstanceCombat({ isGm: false, meId: "bob", tokenOwnerId: "bob", characterOwnerId: "alice" }), false);

  // Unowned character
  assert.equal(canControlInstanceCombat({ isGm: false, meId: "alice", tokenOwnerId: "alice", characterOwnerId: null }), false);
});

test("PB21-B2-F08b: uninitialized/corrupted null instance_state never fabricates full or zero remainders for authorized viewers", () => {
  const data = {
    slots: { "1": { total: 4 }, "2": { total: 2 } },
    resources: [{ id: "i-res1", name: "Рывок", max: 3, rest: "short" }],
    equipment: [{ id: "c-eq1", name: "Кинжал", qty: 1 }],
  };
  // Authorized viewer with instance_state=null (legacy NULL or corrupted JSON): remainders stay undefined
  assert.deepEqual(readInstanceSlots(data, null, true), [
    { level: 1, total: 4, remaining: undefined },
    { level: 2, total: 2, remaining: undefined },
  ]);
  assert.deepEqual(buildInstanceRichResources(data, null, true), [
    { id: "i-res1", name: "Рывок", current: undefined, max: 3 },
    { id: "c-eq1", name: "Кинжал", qty: 1 },
  ]);
  // Once initialized by server, exact authoritative values are projected
  assert.deepEqual(readInstanceSlots(data, { "1": 3, "2": 2 }, true), [
    { level: 1, total: 4, remaining: 3 },
    { level: 2, total: 2, remaining: 2 },
  ]);
  assert.deepEqual(buildInstanceRichResources(data, { "i-res1": 2 }, true), [
    { id: "i-res1", name: "Рывок", current: 2, max: 3 },
    { id: "c-eq1", name: "Кинжал", qty: 1 },
  ]);
});
