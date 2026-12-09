/**
 * Lossless parser & formatter for D&D 5e creature speed strings.
 *
 * Character.data.speed remains the SINGLE canonical source of truth.
 * Unrecognized clauses (e.g. "40 фт в облике волка", "hover while in darkness")
 * are preserved verbatim in `extra` so parse -> format never drops complex conditions.
 */

export interface ParsedSpeeds {
  walk?: number;
  fly?: number;
  hover: boolean;
  swim?: number;
  climb?: number;
  burrow?: number;
  extra: string[];
}

const MODE_PATTERNS: { key: "fly" | "swim" | "climb" | "burrow"; re: RegExp }[] = [
  { key: "fly", re: /^(?:пол[её]т|летать|fly)\s+(\d+)\s*(?:фт\.?|ft\.?)?(?:\s*\((парение|hover)\))?$/i },
  { key: "swim", re: /^(?:плавание|плавать|swim)\s+(\d+)\s*(?:фт\.?|ft\.?)?$/i },
  { key: "climb", re: /^(?:лазание|лазанье|лазать|climb)\s+(\d+)\s*(?:фт\.?|ft\.?)?$/i },
  { key: "burrow", re: /^(?:копание|рыть[её]|burrow)\s+(\d+)\s*(?:фт\.?|ft\.?)?$/i },
];

const WALK_RE = /^(?:(?:ходьба|пешком|walk)\s+)?(\d+)\s*(?:фт\.?|ft\.?)?$/i;

export function parseSpeeds(raw: unknown): ParsedSpeeds {
  const result: ParsedSpeeds = { hover: false, extra: [] };
  if (typeof raw !== "string" || !raw.trim()) return result;
  const parts = raw.split(",").map((s) => s.trim()).filter(Boolean);
  for (const part of parts) {
    let matched = false;
    for (const { key, re } of MODE_PATTERNS) {
      const m = part.match(re);
      if (m) {
        const value = Number(m[1]);
        if (Number.isInteger(value) && value >= 0 && value <= 9999 && result[key] === undefined) {
          result[key] = value;
          if (key === "fly" && m[2]) result.hover = true;
          matched = true;
          break;
        }
      }
    }
    if (matched) continue;
    const walk = part.match(WALK_RE);
    if (walk && result.walk === undefined) {
      const value = Number(walk[1]);
      if (Number.isInteger(value) && value >= 0 && value <= 9999) {
        result.walk = value;
        continue;
      }
    }
    result.extra.push(part);
  }
  return result;
}

export function formatSpeeds(parsed: ParsedSpeeds): string {
  const parts: string[] = [];
  if (parsed.walk !== undefined && Number.isFinite(parsed.walk) && parsed.walk >= 0) {
    parts.push(`${Math.floor(parsed.walk)} фт`);
  }
  if (parsed.fly !== undefined && Number.isFinite(parsed.fly) && parsed.fly > 0) {
    parts.push(`полёт ${Math.floor(parsed.fly)} фт${parsed.hover ? " (парение)" : ""}`);
  }
  if (parsed.swim !== undefined && Number.isFinite(parsed.swim) && parsed.swim > 0) {
    parts.push(`плавание ${Math.floor(parsed.swim)} фт`);
  }
  if (parsed.climb !== undefined && Number.isFinite(parsed.climb) && parsed.climb > 0) {
    parts.push(`лазание ${Math.floor(parsed.climb)} фт`);
  }
  if (parsed.burrow !== undefined && Number.isFinite(parsed.burrow) && parsed.burrow > 0) {
    parts.push(`копание ${Math.floor(parsed.burrow)} фт`);
  }
  for (const clause of parsed.extra) {
    const clean = clause.trim();
    if (clean) parts.push(clean);
  }
  return parts.join(", ");
}
