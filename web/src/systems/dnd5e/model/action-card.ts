/**
 * Pure helpers for structured creature action cards & server-compatible roll formulas.
 *
 * Uses the existing server `dice.roll` syntax (supports multiple terms, e.g. `1d8+3+2d6`,
 * Russian `к`/`д`, `kh`/`kl`) without implementing a second dice engine.
 */

export type ActionKind = "" | "melee" | "ranged" | "melee_ranged" | "spell" | "multiattack" | "special";

export const ACTION_KIND_LABELS: Record<Exclude<ActionKind, "">, string> = {
  melee: "Рукопашная атака",
  ranged: "Дальнобойная атака",
  melee_ranged: "Рукоп. / дальноб.",
  spell: "Атака заклинанием",
  multiattack: "Мультиатака",
  special: "Особое",
};

export const SAVE_ABILITY_LABELS: Record<string, string> = {
  str: "Сил",
  dex: "Лов",
  con: "Тел",
  int: "Инт",
  wis: "Мдр",
  cha: "Хар",
};

export type RollAdvantageMode = "normal" | "advantage" | "disadvantage";

export function advantageFromEvent(e: { shiftKey?: boolean; altKey?: boolean }): RollAdvantageMode {
  if (e.shiftKey) return "advantage";
  if (e.altKey) return "disadvantage";
  return "normal";
}

export function attackRollFormula(hitBonus: number, mode: RollAdvantageMode = "normal"): string {
  const base = mode === "advantage" ? "2d20kh1" : mode === "disadvantage" ? "2d20kl1" : "1d20";
  if (hitBonus === 0) return base;
  return `${base}${hitBonus > 0 ? `+${hitBonus}` : hitBonus}`;
}

export function signedBonus(value: number): string {
  return value >= 0 ? `+${value}` : String(value);
}

const SINGLE_TERM_RE = /^[+-]?(?:\d*[dкд]\d+(?:(?:kh|kl)\d+)?|\d+)$/i;
const FULL_COMPOUND_RE = /^(?:[+-]?(?:\d*[dкд]\d+(?:(?:kh|kl)\d+)?|\d+))(?:[+-](?:\d*[dкд]\d+(?:(?:kh|kl)\d+)?|\d+))*$/i;

/**
 * Normalize a user-entered compound damage formula (e.g. "1d8+3 + 2d6" or "2к6 + 4 + 1к4")
 * into a compact string accepted by server/app/dice.py. Returns null if not a valid dice formula.
 */
export function normalizeCompoundDamageFormula(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const compact = raw.trim().replace(/\s+/g, "").replace(/−/g, "-");
  if (!compact || compact.length > 100) return null;
  if (!FULL_COMPOUND_RE.test(compact)) return null;
  // Require at least one dice term or plain integer term accepted by server dice.py.
  if (!SINGLE_TERM_RE.test(compact) && !/[dкд]/i.test(compact)) return null;
  return compact;
}

export interface ActionRollSummary {
  hitBonus?: number;
  damageFormula?: string;
  damageType?: string;
  saveLabel?: string;
  recharge?: string;
  usageLimit?: string;
  reach?: string;
  kindLabel?: string;
  resourceId?: string;
}

export function extractActionSummary(card: Record<string, unknown>): ActionRollSummary {
  const summary: ActionRollSummary = {};
  const kind = typeof card.action_kind === "string" ? card.action_kind : "";
  if (kind && kind in ACTION_KIND_LABELS) {
    summary.kindLabel = ACTION_KIND_LABELS[kind as Exclude<ActionKind, "">];
  }
  if (typeof card.hit_bonus === "number" && Number.isInteger(card.hit_bonus)) {
    summary.hitBonus = card.hit_bonus;
  } else if (typeof card.hit_bonus === "string" && /^[+-]?\d+$/.test(card.hit_bonus.trim())) {
    summary.hitBonus = Number(card.hit_bonus.trim());
  }
  const dmg = normalizeCompoundDamageFormula(card.damage);
  if (dmg) summary.damageFormula = dmg;
  if (typeof card.damage_type === "string" && card.damage_type.trim()) {
    summary.damageType = card.damage_type.trim();
  }
  const saveAb = typeof card.save_ability === "string" ? card.save_ability.trim().toLowerCase() : "";
  const saveDc = typeof card.save_dc === "number" && Number.isInteger(card.save_dc) ? card.save_dc : undefined;
  if (saveDc !== undefined) {
    const abText = SAVE_ABILITY_LABELS[saveAb] ?? (saveAb ? saveAb.toUpperCase() : "");
    summary.saveLabel = abText ? `Спас. ${abText} СЛ ${saveDc}` : `СЛ ${saveDc}`;
  }
  if (typeof card.recharge === "string" && card.recharge.trim()) {
    summary.recharge = card.recharge.trim();
  }
  if (typeof card.usage_limit === "string" && card.usage_limit.trim()) {
    summary.usageLimit = card.usage_limit.trim();
  }
  if (typeof card.reach === "string" && card.reach.trim()) {
    summary.reach = card.reach.trim();
  }
  if (typeof card.resource_id === "string" && card.resource_id.trim()) {
    summary.resourceId = card.resource_id.trim();
  }
  return summary;
}

export interface InstanceSlotView {
  level: number;
  total: number;
  remaining?: number;
}

/**
 * PB21-B2-F06: Compute visible spell slot circles for an instance.
 * Preserves circles where template `total` was lowered to 0 while `remaining > 0`,
 * and never fabricates remaining counts when combat state is ACL-hidden (`hasCombatAccess === false`).
 */
export function readInstanceSlots(
  data: Record<string, unknown>,
  instanceSlots: Record<string, number> | null | undefined,
  hasCombatAccess = true,
): InstanceSlotView[] {
  const raw = data.slots;
  const slotsObj = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const hasKnownState = hasCombatAccess && instanceSlots != null;
  const out: InstanceSlotView[] = [];
  for (let level = 1; level <= 9; level++) {
    const entry = slotsObj[String(level)];
    const rawTotal = entry && typeof entry === "object" ? (entry as Record<string, unknown>).total : undefined;
    const total = typeof rawTotal === "number" && Number.isInteger(rawTotal) && rawTotal >= 0 ? rawTotal : 0;
    const instRaw = hasKnownState ? instanceSlots[String(level)] : undefined;
    const remaining = hasKnownState
      ? (typeof instRaw === "number" && Number.isInteger(instRaw) && instRaw >= 0 ? instRaw : total)
      : undefined;
    if (total > 0 || (remaining !== undefined && remaining > 0)) {
      out.push({ level, total, remaining });
    }
  }
  return out;
}

export interface InstanceRichResource {
  id?: unknown;
  name?: unknown;
  current?: unknown;
  max?: unknown;
  qty?: unknown;
}

/**
 * PB21-B2-F07: Unified read-model for RichText resource chips in Instance Gameplay Sheet
 * (shared across action cards AND SpellBook).
 * Combines live per-token resource remaining counts (when authorized) with template equipment items
 * while preserving stable IDs and never fabricating counts when combat state is ACL-hidden.
 */
export function buildInstanceRichResources(
  data: Record<string, unknown>,
  instanceResources: Record<string, number> | null | undefined,
  hasCombatAccess = true,
): InstanceRichResource[] {
  const hasKnownState = hasCombatAccess && instanceResources != null;
  const out: InstanceRichResource[] = [];
  if (Array.isArray(data.resources)) {
    for (const entry of data.resources) {
      if (!entry || typeof entry !== "object") continue;
      const item = entry as Record<string, unknown>;
      const id = typeof item.id === "string" ? item.id : undefined;
      const max = typeof item.max === "number" && Number.isInteger(item.max) && item.max >= 0 ? item.max : undefined;
      const instVal =
        hasKnownState && id && typeof instanceResources[id] === "number"
          ? instanceResources[id]
          : undefined;
      out.push({
        id: item.id,
        name: item.name,
        current: hasKnownState ? (instVal ?? max) : undefined,
        max,
      });
    }
  }
  if (Array.isArray(data.equipment)) {
    for (const eq of data.equipment) {
      if (!eq || typeof eq !== "object") continue;
      const item = eq as { id?: unknown; name?: unknown; qty?: unknown };
      out.push({ id: item.id, name: item.name, qty: item.qty });
    }
  }
  return out;
}
