export interface HpBarLayout {
  visible: boolean;
  /** Fraction of bar width occupied by main HP (0..1). */
  mainRatio: number;
  /** Fraction of bar width occupied by temporary HP (0..1); mainRatio + tempRatio <= 1. */
  tempRatio: number;
  /** Color band based on main HP relative to max HP (0..1). */
  healthRatio: number;
  /** Numeric label shown on the bar. */
  label: string;
}

/**
 * Pure geometry and label calculation for a token HP bar with optional Temp HP segment.
 *
 * Guarantees stable geometry (`0 <= mainRatio`, `0 <= tempRatio`, `mainRatio + tempRatio <= 1`)
 * across all edge cases:
 * - missing/non-positive max HP -> hidden
 * - tempHp = 0 -> exact legacy single-segment bar
 * - main + temp <= max -> both scaled against max
 * - main + temp > max (or main > lowered max) -> scaled proportionally against (main + temp)
 * - main <= 0 with temp > 0 -> mainRatio = 0, visible Temp HP segment
 * - negative legacy HP -> clamped to 0 fill width while preserving exact numeric label
 */
export function computeHpBarLayout(
  hp: number | undefined,
  max: number | undefined,
  tempHp: number | undefined,
): HpBarLayout {
  if (hp === undefined || !Number.isFinite(hp) || max === undefined || !Number.isFinite(max) || max <= 0) {
    return { visible: false, mainRatio: 0, tempRatio: 0, healthRatio: 0, label: "" };
  }
  const temp = tempHp !== undefined && Number.isFinite(tempHp) && tempHp > 0 ? Math.floor(tempHp) : 0;
  const clampedMain = Math.max(0, hp);
  const healthRatio = Math.max(0, Math.min(1, clampedMain / max));
  if (temp === 0) {
    return {
      visible: true,
      mainRatio: healthRatio,
      tempRatio: 0,
      healthRatio,
      label: `${hp}/${max}`,
    };
  }
  const total = clampedMain + temp;
  const denom = Math.max(max, total);
  const mainRatio = Math.max(0, Math.min(1, clampedMain / denom));
  const tempRatio = Math.max(0, Math.min(1, temp / denom));
  return {
    visible: true,
    mainRatio,
    tempRatio,
    healthRatio,
    label: `${hp}+${temp}/${max}`,
  };
}
