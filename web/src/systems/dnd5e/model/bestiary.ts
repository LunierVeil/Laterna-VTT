export interface SrdAbility {
  label: string;
  text: string;
}

export interface SrdStatblock {
  name: string;
  size: string;
  creature_type: string;
  alignment: string;
  armor_class: number;
  armor_class_details?: string | null;
  hit_points: number;
  hit_dice: string;
  movement: string;
  abilities: Record<string, { score: number; modifier: number }>;
  saving_throws: { name: string; bonus: number }[];
  skills: { name: string; bonus: number }[];
  damage_vulnerabilities?: string | null;
  damage_resistances?: string | null;
  damage_immunities?: string | null;
  condition_immunities?: string | null;
  senses: string;
  languages: string;
  challenge_rating: string;
  xp: number;
  traits: SrdAbility[];
  actions: SrdAbility[];
  bonus_actions: SrdAbility[];
  reactions: SrdAbility[];
  legendary_actions: SrdAbility[];
  legendary_intro?: string | null;
  source_note?: string | null;
}

export interface SrdLocation {
  first_page: number;
  last_page: number;
  last_line: string;
}

export interface SrdManifest {
  catalog_schema_version: number;
  title: string;
  document_url: string;
  document_sha256: string;
  attribution: string;
  license: string;
  license_url: string;
  changes: string;
}

export interface SrdTemplate {
  id: string;
  provenance: SrdLocation;
  statblock: SrdStatblock;
}

export interface SrdCatalog {
  manifest: SrdManifest;
  templates: SrdTemplate[];
}

export interface SrdArchive {
  catalog_schema_version: number;
  manifest: SrdManifest;
  snapshot: {
    id: string;
    origin: { template_id: string; provenance: SrdLocation };
    statblock: SrdStatblock;
  };
}

export const SUPPORTED_CATALOG_SCHEMA_VERSION = 1 as const;

const ABILITY_KEYS = ["str", "dex", "con", "int", "wis", "cha"] as const;

function isSupportedCatalogSchemaVersion(value: unknown): value is typeof SUPPORTED_CATALOG_SCHEMA_VERSION {
  return typeof value === "number" && Number.isInteger(value) && value === SUPPORTED_CATALOG_SCHEMA_VERSION;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isOptionalText(value: unknown): value is string | null | undefined {
  return value === undefined || value === null || typeof value === "string";
}

function isSrdAbility(value: unknown): value is SrdAbility {
  return isObject(value) && typeof value.label === "string" && typeof value.text === "string";
}

function isSrdAbilityList(value: unknown): value is SrdAbility[] {
  return Array.isArray(value) && value.every(isSrdAbility);
}

function isSrdBonusEntry(value: unknown): value is { name: string; bonus: number } {
  return isObject(value) && typeof value.name === "string" && isFiniteNumber(value.bonus);
}

function isSrdBonusList(value: unknown): value is { name: string; bonus: number }[] {
  return Array.isArray(value) && value.every(isSrdBonusEntry);
}

function isSrdAbilities(value: unknown): value is Record<string, { score: number; modifier: number }> {
  if (!isObject(value)) return false;
  for (const key of ABILITY_KEYS) {
    if (!(key in value)) return false;
  }
  return Object.values(value).every(
    (entry) => isObject(entry) && isFiniteNumber(entry.score) && isFiniteNumber(entry.modifier),
  );
}

function isSrdLocation(value: unknown): value is SrdLocation {
  return (
    isObject(value) &&
    isFiniteNumber(value.first_page) &&
    isFiniteNumber(value.last_page) &&
    typeof value.last_line === "string"
  );
}

function isSrdManifest(value: unknown): value is SrdManifest {
  return (
    isObject(value) &&
    isSupportedCatalogSchemaVersion(value.catalog_schema_version) &&
    typeof value.title === "string" &&
    typeof value.document_url === "string" &&
    typeof value.document_sha256 === "string" &&
    typeof value.attribution === "string" &&
    typeof value.license === "string" &&
    typeof value.license_url === "string" &&
    typeof value.changes === "string"
  );
}

function isSrdStatblock(value: unknown): value is SrdStatblock {
  return (
    isObject(value) &&
    typeof value.name === "string" &&
    typeof value.size === "string" &&
    typeof value.creature_type === "string" &&
    typeof value.alignment === "string" &&
    isFiniteNumber(value.armor_class) &&
    isOptionalText(value.armor_class_details) &&
    isFiniteNumber(value.hit_points) &&
    typeof value.hit_dice === "string" &&
    typeof value.movement === "string" &&
    isSrdAbilities(value.abilities) &&
    isSrdBonusList(value.saving_throws) &&
    isSrdBonusList(value.skills) &&
    isOptionalText(value.damage_vulnerabilities) &&
    isOptionalText(value.damage_resistances) &&
    isOptionalText(value.damage_immunities) &&
    isOptionalText(value.condition_immunities) &&
    typeof value.senses === "string" &&
    typeof value.languages === "string" &&
    typeof value.challenge_rating === "string" &&
    isFiniteNumber(value.xp) &&
    isSrdAbilityList(value.traits) &&
    isSrdAbilityList(value.actions) &&
    isSrdAbilityList(value.bonus_actions) &&
    isSrdAbilityList(value.reactions) &&
    isSrdAbilityList(value.legendary_actions) &&
    isOptionalText(value.legendary_intro) &&
    isOptionalText(value.source_note)
  );
}

export function isSrdCatalog(value: unknown): value is SrdCatalog {
  return (
    isObject(value) &&
    isSrdManifest(value.manifest) &&
    Array.isArray(value.templates) &&
    value.templates.every(
      (t) => isObject(t) && typeof t.id === "string" && isSrdLocation(t.provenance) && isSrdStatblock(t.statblock),
    )
  );
}

export function isSrdArchive(value: unknown): value is SrdArchive {
  return (
    isObject(value) &&
    isSupportedCatalogSchemaVersion(value.catalog_schema_version) &&
    isSrdManifest(value.manifest) &&
    value.catalog_schema_version === value.manifest.catalog_schema_version &&
    isObject(value.snapshot) &&
    typeof value.snapshot.id === "string" &&
    isObject(value.snapshot.origin) &&
    typeof value.snapshot.origin.template_id === "string" &&
    isSrdLocation(value.snapshot.origin.provenance) &&
    isSrdStatblock(value.snapshot.statblock)
  );
}
