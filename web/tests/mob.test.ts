// Схема моба: что в ней есть и что старые мобы не теряют данные.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mob } from "../src/systems/dnd5e/model/mob.ts";

const blocks = mob.tabs.flatMap((t) => t.blocks);
const fieldKeys = blocks.flatMap((b) => (b.kind === "fields" ? b.fields.map((f) => f.key) : []));

test("характеристики Сила...Харизма, 1-30", () => {
  const ab = blocks.find((b) => b.kind === "abilities");
  assert.ok(ab && ab.kind === "abilities");
  assert.deepEqual(ab.items.map((i) => i.key), ["str", "dex", "con", "int", "wis", "cha"]);
  assert.equal(ab.min, 1);
  assert.equal(ab.max, 30);
});

test("поля статблока и ручная инициатива", () => {
  for (const key of ["cr", "size", "senses", "languages", "defenses", "saves_skills", "initiative"]) {
    assert.ok(fieldKeys.includes(key), key);
  }
});

test("особенности и реакции - карточками", () => {
  const cards = blocks.filter((b) => b.kind === "cards").map((b) => (b.kind === "cards" ? b.path : ""));
  assert.deepEqual(cards, ["traits", "reactions", "equipment"]);
});

test("старые пути мобов на месте: хиты, КД, заметки, атаки", () => {
  for (const key of ["hp.max", "ac", "speed", "kind", "notes"]) assert.ok(fieldKeys.includes(key), key);
  assert.ok(blocks.some((b) => b.kind === "table" && b.path === "attacks"));
  assert.equal(mob.token?.bar.max, "hp.max");
});

test("NPC equipment shares the PC JSON card contract and editor without carrying capacity automation",async()=>{
 const {equipmentBlock}=await import('../src/systems/dnd5e/model/equipment.ts');
 const item=blocks.find(b=>b.kind==='cards'&&b.path==='equipment');assert.ok(item&&item.kind==='cards');
 assert.equal(item.titleKey,equipmentBlock.titleKey);assert.deepEqual(item.fields,equipmentBlock.fields);assert.equal(item.weight,undefined);
 assert.ok(item.fields.some(f=>f.key==='qty'));assert.equal(item.path,'equipment');
});

test("isSrdArchive rejects malformed or partial payloads and accepts valid archive", async () => {
  const { readFileSync } = await import("node:fs");
  const { fileURLToPath } = await import("node:url");
  const path = await import("node:path");
  const { isSrdArchive, isSrdCatalog } = await import("../src/systems/dnd5e/model/bestiary.ts");

  const validStatblock = () => ({
    name: "Goblin", size: "Small", creature_type: "humanoid", alignment: "neutral evil",
    armor_class: 15, armor_class_details: "(leather armor, shield)", hit_points: 7, hit_dice: "2d6",
    movement: "30 ft.",
    abilities: {
      str: { score: 8, modifier: -1 }, dex: { score: 14, modifier: 2 }, con: { score: 10, modifier: 0 },
      int: { score: 10, modifier: 0 }, wis: { score: 8, modifier: -1 }, cha: { score: 8, modifier: -1 },
    },
    saving_throws: [{ name: "Dex", bonus: 2 }],
    skills: [{ name: "Stealth", bonus: 6 }],
    damage_vulnerabilities: null, damage_resistances: null, damage_immunities: null, condition_immunities: null,
    senses: "darkvision 60 ft.", languages: "Common, Goblin",
    challenge_rating: "1/4", xp: 50,
    traits: [{ label: "Nimble Escape", text: "Disengage or Hide." }],
    actions: [{ label: "Scimitar", text: "Melee Weapon Attack." }],
    bonus_actions: [], reactions: [], legendary_actions: [],
    legendary_intro: null, source_note: null,
  });
  const wrapArchive = (statblock: Record<string, unknown>) => ({
    catalog_schema_version: 1,
    manifest: {
      catalog_schema_version: 1, title: "System Reference Document 5.1",
      document_url: "https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf",
      document_sha256: "a".repeat(64), attribution: "CC BY 4.0", license: "CC-BY-4.0",
      license_url: "https://creativecommons.org/licenses/by/4.0/legalcode", changes: "none",
    },
    snapshot: {
      id: "snap-1",
      origin: { template_id: "srd51:goblin", provenance: { first_page: 315, last_page: 315, last_line: "end" } },
      statblock,
    },
  });

  for (const bad of [null, undefined, {}, { snapshot: null }, { catalog_schema_version: 1, manifest: {}, snapshot: {} }]) {
    assert.equal(isSrdArchive(bad), false);
  }
  assert.equal(isSrdArchive(wrapArchive(validStatblock())), true);

  // Corrupted nested elements and non-string optional fields that would crash React Statblock.
  const corruptedMutations: [string, (s: Record<string, unknown>) => void][] = [
    ["actions: [null]", s => { s.actions = [null]; }],
    ["traits: [{}]", s => { s.traits = [{}]; }],
    ["reactions: bad text type", s => { s.reactions = [{ label: "Parry", text: 42 }]; }],
    ["legendary_actions: bad label", s => { s.legendary_actions = [{ label: null, text: "x" }]; }],
    ["bonus_actions: string element", s => { s.bonus_actions = ["bad"]; }],
    ["abilities: empty object", s => { s.abilities = {}; }],
    ["abilities: null entry", s => { s.abilities = { ...(s.abilities as object), str: null }; }],
    ["abilities: string score", s => { s.abilities = { ...(s.abilities as object), dex: { score: "14", modifier: 2 } }; }],
    ["abilities: NaN modifier", s => { s.abilities = { ...(s.abilities as object), con: { score: 10, modifier: Number.NaN } }; }],
    ["abilities: extra non-object entry", s => { s.abilities = { ...(s.abilities as object), extra: "bad" }; }],
    ["saving_throws: [null]", s => { s.saving_throws = [null]; }],
    ["saving_throws: string bonus", s => { s.saving_throws = [{ name: "Dex", bonus: "2" }]; }],
    ["skills: [null]", s => { s.skills = [null]; }],
    ["skills: non-finite bonus", s => { s.skills = [{ name: "Stealth", bonus: Number.POSITIVE_INFINITY }]; }],
    ["armor_class_details: object", s => { s.armor_class_details = { note: "shield" }; }],
    ["damage_vulnerabilities: number", s => { s.damage_vulnerabilities = 5; }],
    ["damage_resistances: array", s => { s.damage_resistances = ["fire"]; }],
    ["damage_immunities: object", s => { s.damage_immunities = { poison: true }; }],
    ["condition_immunities: boolean", s => { s.condition_immunities = true; }],
    ["legendary_intro: object", s => { s.legendary_intro = { text: "bad" }; }],
    ["source_note: number", s => { s.source_note = 0; }],
    ["armor_class: NaN", s => { s.armor_class = Number.NaN; }],
    ["xp: Infinity", s => { s.xp = Number.POSITIVE_INFINITY; }],
  ];
  for (const [label, mutate] of corruptedMutations) {
    const stat = validStatblock();
    mutate(stat);
    assert.equal(isSrdArchive(wrapArchive(stat)), false, `must reject ${label}`);
  }

  // Verify all 58 real server SRD 5.1 templates (with Pydantic default empty arrays) match isSrdCatalog and isSrdArchive.
  const bestiaryDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../server/app/bestiary");
  const manifest = JSON.parse(readFileSync(path.join(bestiaryDir, "manifest.json"), "utf8"));
  const rawTemplates = JSON.parse(readFileSync(path.join(bestiaryDir, "srd51.json"), "utf8"));
  const arrayDefaults = {
    saving_throws: [], skills: [], traits: [], actions: [], bonus_actions: [], reactions: [], legendary_actions: [],
  };
  const templates = rawTemplates.map((tpl: Record<string, unknown>) => ({
    ...tpl,
    statblock: { ...arrayDefaults, ...(tpl.statblock as Record<string, unknown>) },
  }));
  assert.equal(templates.length, 58);
  assert.equal(isSrdCatalog({ manifest, templates }), true, "all 58 server SRD templates pass isSrdCatalog");
  for (const tpl of templates) {
    const archive = {
      catalog_schema_version: manifest.catalog_schema_version,
      manifest,
      snapshot: { id: "snap-1", origin: { template_id: tpl.id, provenance: tpl.provenance }, statblock: tpl.statblock },
    };
    assert.equal(isSrdArchive(archive), true, `${tpl.id} passes isSrdArchive`);
  }
});

test("F06: isSrdArchive and isSrdCatalog enforce supported catalog_schema_version === 1", async () => {
  const { isSrdArchive, isSrdCatalog, SUPPORTED_CATALOG_SCHEMA_VERSION } = await import("../src/systems/dnd5e/model/bestiary.ts");
  assert.equal(SUPPORTED_CATALOG_SCHEMA_VERSION, 1);
  const baseStatblock = {
    name: "Goblin", size: "Small", creature_type: "humanoid", alignment: "neutral evil",
    armor_class: 15, armor_class_details: null, hit_points: 7, hit_dice: "2d6", movement: "30 ft.",
    abilities: {
      str: { score: 8, modifier: -1 }, dex: { score: 14, modifier: 2 }, con: { score: 10, modifier: 0 },
      int: { score: 10, modifier: 0 }, wis: { score: 8, modifier: -1 }, cha: { score: 8, modifier: -1 },
    },
    saving_throws: [], skills: [], senses: "darkvision 60 ft.", languages: "Common",
    challenge_rating: "1/4", xp: 50,
    traits: [], actions: [], bonus_actions: [], reactions: [], legendary_actions: [],
  };
  const makeManifest = (version: unknown) => ({
    catalog_schema_version: version,
    title: "SRD 5.1", document_url: "https://example.test/srd.pdf", document_sha256: "a".repeat(64),
    attribution: "CC BY 4.0", license: "CC-BY-4.0", license_url: "https://creativecommons.org/licenses/by/4.0/", changes: "none",
  });
  const makeArchive = (archiveVersion: unknown, manifestVersion: unknown) => ({
    catalog_schema_version: archiveVersion,
    manifest: makeManifest(manifestVersion),
    snapshot: {
      id: "snap-1",
      origin: { template_id: "srd51:goblin", provenance: { first_page: 1, last_page: 1, last_line: "end" } },
      statblock: baseStatblock,
    },
  });

  assert.equal(isSrdArchive(makeArchive(1, 1)), true);
  assert.equal(isSrdCatalog({ manifest: makeManifest(1), templates: [] }), true);

  for (const badVersion of [0, 2, -1, 1.5, "1", Number.NaN, Number.POSITIVE_INFINITY, null, undefined]) {
    assert.equal(isSrdArchive(makeArchive(badVersion, badVersion)), false, `archive rejects version ${String(badVersion)}`);
    assert.equal(isSrdCatalog({ manifest: makeManifest(badVersion), templates: [] }), false, `catalog rejects version ${String(badVersion)}`);
  }
  assert.equal(isSrdArchive(makeArchive(1, 2)), false, "rejects archive/manifest version mismatch");
  assert.equal(isSrdArchive(makeArchive(2, 1)), false, "rejects archive v2 with manifest v1");
});

test("F07 & PB-21B2: selectMobSchema provides unified creature schema for all mobs without sheet-level consumables", async () => {
  const { selectMobSchema, srdMob, creatureMob } = await import("../src/systems/dnd5e/model/mob.ts");
  assert.equal(creatureMob, srdMob);
  assert.equal(selectMobSchema({}), creatureMob);
  assert.equal(selectMobSchema({ hp: { max: 7 }, defenses: "Яд" }), creatureMob);
  assert.equal(selectMobSchema({ srd_import: { broken: true } }), creatureMob);
  assert.equal(selectMobSchema({ srd_import: { catalog_schema_version: 2 } }), creatureMob);
  assert.equal(selectMobSchema({ actions: [{ id: "c-1", title: "Удар" }] }), creatureMob);
  assert.equal(selectMobSchema({ legendaryActions: [{ id: "c-2", title: "Рык" }] }), creatureMob);
  assert.equal(selectMobSchema({ savingThrows: [{ ability: "dex", bonus: 4 }] }), creatureMob);

  // Unified creature schema covers all 6 action categories, intros, spells tab & equipment
  const cardPaths = creatureMob.tabs
    .flatMap((t) => t.blocks)
    .filter((b) => b.kind === "cards")
    .map((b) => (b.kind === "cards" ? b.path : ""));
  assert.deepEqual(cardPaths, [
    "traits",
    "actions",
    "bonusActions",
    "reactions",
    "legendaryActions",
    "lairActions",
    "equipment",
  ]);
  assert.ok(creatureMob.tabs.some((t) => t.id === "spells"));

  // Neither mob nor creatureMob exposes sheet-level consumable resources table or PC slots.N.left block
  for (const schema of [mob, creatureMob]) {
    const allBlocks = schema.tabs.flatMap((t) => t.blocks);
    assert.equal(allBlocks.some((b) => b.kind === "spellbook"), false, `${schema.id} uses mobTemplate SpellBook wrapper, not PC spellbook block`);
    assert.equal(allBlocks.some((b) => b.kind === "table" && b.path === "resources"), false, `${schema.id} must not expose sheet-level resources table`);
  }
});
