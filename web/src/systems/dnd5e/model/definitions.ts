import type { CharacterDefinition } from "../../../entities/character/model/definition";
import type { SheetSchema } from "../../../entities/character/model/legacy-sheet-schema";
import type { CombatEntry } from "../../../shared/api/protocol";
import { dnd5e } from "./dnd5e";
import { mob } from "./mob";
import { at, characterStatsFor } from "./tokenStats";
import { hpChanges, nextHp } from "./bonus";

function definition(schema: SheetSchema, instanceHealth: boolean): CharacterDefinition {
  return {
    tokenStats: character => characterStatsFor(character, schema),
    tokenInspector: (character, token) => {
      const stats = characterStatsFor(character, schema);
      if (!stats) return null;
      // Inspector intentionally differs from stage fallback for legacy mob hp=null.
      const hp = instanceHealth ? token.hp ?? undefined : stats.hp;
      const temp = instanceHealth
        ? (token.instance_state && token.instance_state.temp_hp > 0 ? token.instance_state.temp_hp : undefined)
        : (stats.tempHp && stats.tempHp > 0 ? stats.tempHp : undefined);
      return {
        stats: {...stats, hp, ...(temp !== undefined ? { tempHp: temp } : {})},
        subtitle: schema.summary.subtitle.map(path => at(character.data, path)).filter(v => v != null && v !== "").join(" "),
        badgeLabel: schema.token?.badge.label ?? "КД",
        health: {current: hp, max: stats.max, ...(temp !== undefined ? { temp } : {})},
      };
    },
    healthChange: (character, _token, next) => instanceHealth
      ? {target: "token", hp: next}
      : {target: "character", set: hpChanges(schema, character.data, next)},
    healthDelta: (character, _token, delta) => {
      if (!Number.isInteger(delta) || delta === 0) return undefined;
      if (instanceHealth) {
        return {target: "token_state", op: delta < 0 ? "damage" : "heal", amount: Math.abs(delta)};
      }
      const hp = schema.summary.hp;
      const curRaw = hp ? at(character.data, hp.current) : undefined;
      const maxRaw = hp ? at(character.data, hp.max) : undefined;
      const current = typeof curRaw === "number" ? curRaw : undefined;
      const max = typeof maxRaw === "number" ? maxRaw : undefined;
      return {target: "character", set: hpChanges(schema, character.data, nextHp(current, max, delta))};
    },
    initiativeBonus: character => {
      const path = schema.token?.initiative;
      if (!path) return 0;
      // Keep the exact existing initiative traversal (not a new normalization).
      let node: any = character.data;
      for (const part of path.split(".")) node = node?.[part];
      return typeof node === "number" ? node : 0;
    },
  };
}

export const dnd5eDefinition = definition(dnd5e, false);
export const mobDefinition = definition(mob, true);

/** Compatibility with the existing server combat.roll = 1d20 + bonus contract. */
export const initiativeTitle = (bonus: number) => `бросить 1d20${bonus ? `${bonus > 0 ? "+" : ""}${bonus}` : ""} (бонус из листа)`;
export const initiativeResult = (roll: NonNullable<CombatEntry["roll"]>) => `d20: ${roll.die}`;
