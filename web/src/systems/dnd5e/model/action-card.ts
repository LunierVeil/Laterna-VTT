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
