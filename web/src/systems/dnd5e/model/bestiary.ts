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

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isSrdLocation(value: unknown): value is SrdLocation {
  return (
    isObject(value) &&
    typeof value.first_page === "number" &&
    typeof value.last_page === "number" &&
    typeof value.last_line === "string"
  );
}

function isSrdManifest(value: unknown): value is SrdManifest {
  return (
    isObject(value) &&
    typeof value.catalog_schema_version === "number" &&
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
    typeof value.armor_class === "number" &&
    typeof value.hit_points === "number" &&
    typeof value.hit_dice === "string" &&
    typeof value.movement === "string" &&
    isObject(value.abilities) &&
    Array.isArray(value.saving_throws) &&
    Array.isArray(value.skills) &&
    typeof value.senses === "string" &&
    typeof value.languages === "string" &&
    typeof value.challenge_rating === "string" &&
    typeof value.xp === "number" &&
    Array.isArray(value.traits) &&
    Array.isArray(value.actions) &&
    Array.isArray(value.bonus_actions) &&
    Array.isArray(value.reactions) &&
    Array.isArray(value.legendary_actions)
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
    typeof value.catalog_schema_version === "number" &&
    isSrdManifest(value.manifest) &&
    isObject(value.snapshot) &&
    typeof value.snapshot.id === "string" &&
    isObject(value.snapshot.origin) &&
    typeof value.snapshot.origin.template_id === "string" &&
    isSrdLocation(value.snapshot.origin.provenance) &&
    isSrdStatblock(value.snapshot.statblock)
  );
}
