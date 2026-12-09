import { useEffect, useState } from "react";
import { contextualUrl } from "../../../shared/api/campaign-context";
import { safeUpload } from "../../../shared/api/upload";
import type { CharacterSheetProps } from "../../../entities/character/ui/sheet-port";
import { canControlInstanceCombat, type SelectedToken } from "../../../entities/token/model/selection";
import { computeHpBarLayout } from "../../../entities/token/model/hp-bar";
import { HpControls } from "./HpControls";
import { SrdArchiveButton } from "./SrdBestiary";
import { SheetOpsContext, type SheetOps } from "./legacy/sheetOps";
import { RichText, type ResourceInfo } from "./legacy/RichText";
import { docHasContent } from "./legacy/richDoc";
import { SpellBook } from "./legacy/SpellBook";
import { MOB_SPELLBOOK_BLOCK } from "./MobTemplateExtras";
import {
  advantageFromEvent,
  attackRollFormula,
  buildInstanceRichResources,
  extractActionSummary,
  readInstanceSlots,
  signedBonus,
} from "../model/action-card";

const ABILITIES = [
  { key: "str", label: "Сила", short: "Сил" },
  { key: "dex", label: "Ловкость", short: "Лов" },
  { key: "con", label: "Телосложение", short: "Тел" },
  { key: "int", label: "Интеллект", short: "Инт" },
  { key: "wis", label: "Мудрость", short: "Мдр" },
  { key: "cha", label: "Харизма", short: "Хар" },
] as const;

const REST_BADGE: Record<string, string> = {
  turn: "ход",
  recharge: "перезарядка",
  short: "кор. отдых",
  long: "длит. отдых",
};

const ACTION_SECTIONS: { path: string; title: string; introKey?: string }[] = [
  { path: "traits", title: "Особенности" },
  { path: "actions", title: "Действия" },
  { path: "bonusActions", title: "Бонусные действия" },
  { path: "reactions", title: "Реакции" },
  { path: "legendaryActions", title: "Легендарные действия", introKey: "legendary_intro" },
  { path: "lairActions", title: "Действия логова", introKey: "lair_intro" },
];

interface TemplateResource {
  id: string;
  name: string;
  max: number;
  rest: string;
}

function readTemplateResources(data: Record<string, unknown>): TemplateResource[] {
  const raw = data.resources;
  if (!Array.isArray(raw)) return [];
  const out: TemplateResource[] = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== "object") continue;
    const item = entry as Record<string, unknown>;
    if (typeof item.id !== "string" || !/^[A-Za-z0-9_-]{1,64}$/.test(item.id)) continue;
    if (typeof item.max !== "number" || !Number.isInteger(item.max) || item.max < 0) continue;
    out.push({
      id: item.id,
      name: typeof item.name === "string" && item.name.trim() ? item.name.trim() : item.id,
      max: item.max,
      rest: typeof item.rest === "string" ? item.rest : "",
    });
  }
  return out;
}

/**
 * Instance Gameplay Sheet bound to a specific placed token + its canonical `Character(system="mob")` template.
 *
 * Every combat state mutation (damage, heal, temp_hp, resources, slots, rest, manual recharge)
 * goes atomically through `token.state` (never client read-modify-write, never sheet-level counters).
 */
export function MobInstanceSheet({
  character,
  isGm,
  meId,
  connected = true,
  token,
  actions,
  onOpenTemplate,
}: CharacterSheetProps & {
  token: SelectedToken;
  onOpenTemplate: () => void;
}) {
  const data = character.data as Record<string, unknown>;
  const hpObj = data.hp && typeof data.hp === "object" ? (data.hp as Record<string, unknown>) : undefined;
  const maxHp = typeof hpObj?.max === "number" ? hpObj.max : undefined;
  const state = token.instance_state;
  // PB21-B2-F08: match B1 server ACL strictly, distinguishing missing initialization (legacy NULL state_json)
  // from denied authorization (shared token / mismatched owners).
  const hasCombatAccess = canControlInstanceCombat({
    isGm,
    meId,
    tokenOwnerId: token.owner_id,
    characterOwnerId: character.owner_id,
  });
  const hasKnownState = hasCombatAccess && state != null;
  const curHp = hasCombatAccess && typeof token.hp === "number" ? token.hp : undefined;
  const tempHp = hasKnownState ? state.temp_hp : 0;
  const bar = hasCombatAccess ? computeHpBarLayout(curHp, maxHp, tempHp) : { visible: false, mainRatio: 0, tempRatio: 0, healthRatio: 0, label: "" };

  const [tempInput, setTempInput] = useState("");
  const [pendingTemp, setPendingTemp] = useState<number | null>(null);
  const [clearTempOnLong, setClearTempOnLong] = useState(true);
  const [uiError, setUiError] = useState<string | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (document.querySelector("dialog[open]")) return;
      const t = e.target as HTMLElement | null;
      if (e.key === "Escape" && !(t && (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable))) {
        actions.close();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [actions]);

  const offlineError = "Нет связи с сервером — ввод сохранён, повторите после переподключения";

  const sendState = (opPayload: Record<string, unknown>): boolean => {
    if (!hasCombatAccess) return false;
    if (!connected) {
      setUiError(offlineError);
      return false;
    }
    const ok = actions.tokenState?.({ id: token.id, ...opPayload }) !== false;
    if (!ok) {
      setUiError(offlineError);
      return false;
    }
    setUiError(null);
    return true;
  };

  const applyTempInput = () => {
    const val = Number(tempInput.trim());
    if (!Number.isInteger(val) || val < 0 || val > 99999) return;
    if (val === 0) {
      if (sendState({ op: "temp_hp", amount: 0, mode: "set" })) {
        setTempInput("");
        setPendingTemp(null);
      }
      return;
    }
    if (tempHp > 0 && val !== tempHp) {
      // D&D 5e 2014: explicit choice between keeping existing Temp HP or replacing with new source.
      setPendingTemp(val);
      return;
    }
    if (sendState({ op: "temp_hp", amount: val, mode: "grant" })) {
      setTempInput("");
      setPendingTemp(null);
    }
  };

  const resources = readTemplateResources(data);
  const slotDefs = readInstanceSlots(data, state?.slots, hasCombatAccess);
  const hasSpells = (Array.isArray(data.spells) && data.spells.length > 0) || slotDefs.length > 0;
  const portraitUrl =
    safeUpload(token.image_url) ?? safeUpload(data.token_image) ?? safeUpload(data.portrait);
  const hasArchive = data.srd_import !== undefined && data.srd_import !== null;
  const subtitle = [data.size, data.kind, data.cr ? `CR ${data.cr}` : null].filter(Boolean).join(" · ");
  const abilities = data.abilities && typeof data.abilities === "object" ? (data.abilities as Record<string, unknown>) : {};
  // PB21-B2-F07: unified RichText read-model (live instance resources + template equipment) for cards AND SpellBook.
  const richResources: ResourceInfo[] = buildInstanceRichResources(data, state?.resources, hasCombatAccess);

  // PB21-B2-F05: instance gameplay sheet NEVER mutates the shared Character template.
  const ops: SheetOps = {
    list: () => false,
    counter: () => false,
    roll: actions.roll,
  };

  return (
    <SheetOpsContext.Provider value={ops}>
      <div className="sheet-overlay" onMouseDown={(e) => e.button === 0 && e.target === e.currentTarget && actions.close()}>
        <div
          className="sheet mob-instance-sheet"
          role="dialog"
          aria-label={`Игровой лист: ${token.name}`}
        >
          <header className="sheet-head">
            <div className="portrait">
              {portraitUrl ? (
                <img src={contextualUrl(portraitUrl)} alt={token.name} />
              ) : (
                <span className="portrait-placeholder">{token.name.trim().charAt(0).toUpperCase() || "?"}</span>
              )}
            </div>
            <div className="sheet-title">
              <h2>{token.name}</h2>
              <span className="sheet-sub">
                Экземпляр · {character.name}
                {subtitle ? ` · ${subtitle}` : ""}
              </span>
            </div>
            <span className="sheet-head-actions">
              {hasArchive && <SrdArchiveButton archive={data.srd_import} />}
              <button className="tool" onClick={onOpenTemplate}>
                Редактор шаблона
              </button>
              <button className="tool" onClick={actions.close}>
                Закрыть
              </button>
            </span>
          </header>

          <div className="sheet-body mob-instance-body">
            {!connected && (
              <p className="mob-reconnect-banner" role="status">
                Переподключение к серверу — ввод сохранён, боевые действия доступны после восстановления связи.
              </p>
            )}
            {uiError && <p className="sheet-hint">{uiError}</p>}

            {/* Combat HP & Temp HP */}
            <section className="sheet-block sheet-block-wide mob-combat-card">
              <div className="mob-combat-head">
                <div>
                  <h3>Здоровье экземпляра</h3>
                  <div className="mob-hp-readout">
                    <strong>
                      {hasCombatAccess
                        ? `${curHp !== undefined ? curHp : "—"}${maxHp !== undefined ? ` / ${maxHp}` : ""}`
                        : "Скрыто"}
                    </strong>
                    {hasCombatAccess && tempHp > 0 && <span className="mob-temp-badge">+{tempHp} врем. HP</span>}
                    {typeof data.ac === "number" && (
                      <span className="muted">
                        {" "}
                        · КД {data.ac}
                        {typeof data.ac_details === "string" && data.ac_details ? ` (${data.ac_details})` : ""}
                      </span>
                    )}
                    {typeof data.speed === "string" && data.speed && <span className="muted"> · {data.speed}</span>}
                  </div>
                </div>
                {hasCombatAccess && (
                  <HpControls
                    current={curHp}
                    max={maxHp}
                    onSet={() => {}}
                    onDelta={(delta) =>
                      sendState(delta < 0 ? { op: "damage", amount: -delta } : { op: "heal", amount: delta })
                    }
                  />
                )}
              </div>

              {!hasCombatAccess && (
                <p className="mob-acl-notice" role="status">
                  Боевое состояние этого экземпляра недоступно (нет прав на токен).
                </p>
              )}
              {hasCombatAccess && !hasKnownState && (
                <p className="mob-acl-notice" role="status">
                  Состояние ресурсов, ячеек и временных HP ещё не инициализировано и будет определено сервером при первом игровом действии.
                </p>
              )}

              {bar.visible && (
                <div className="mob-hp-bar" aria-label={`Полоска здоровья: ${bar.label}`}>
                  <div
                    className="mob-hp-bar-main"
                    style={{
                      width: `${bar.mainRatio * 100}%`,
                      background:
                        bar.healthRatio > 0.5 ? "var(--ok)" : bar.healthRatio > 0.25 ? "var(--accent)" : "var(--danger)",
                    }}
                  />
                  {bar.tempRatio > 0 && (
                    <div className="mob-hp-bar-temp" style={{ width: `${bar.tempRatio * 100}%` }} />
                  )}
                </div>
              )}

              {hasCombatAccess && (
                <>
                  <div className="mob-temp-row">
                    <input
                      className="mob-temp-input"
                      aria-label="Временные хиты"
                      inputMode="numeric"
                      placeholder="Врем. HP"
                      value={tempInput}
                      onChange={(e) => setTempInput(e.target.value)}
                      onKeyDown={(e) => e.key === "Enter" && applyTempInput()}
                    />
                    <button className="tool" onClick={applyTempInput}>
                      Выдать врем. HP
                    </button>
                    {tempHp > 0 && (
                      <button
                        className="tool"
                        onClick={() => {
                          if (sendState({ op: "temp_hp", amount: 0, mode: "set" })) {
                            setPendingTemp(null);
                          }
                        }}
                      >
                        Снять врем. HP
                      </button>
                    )}
                  </div>

                  {pendingTemp !== null && (
                    <div className="mob-temp-choice" role="region" aria-label="Выбор временных хитов">
                      <span>
                        Временные HP не суммируются: сейчас <strong>{tempHp}</strong>, новое значение{" "}
                        <strong>{pendingTemp}</strong>.
                      </span>
                      <span className="mob-res-actions">
                        <button
                          className="tool tool-active"
                          onClick={() => {
                            if (sendState({ op: "temp_hp", amount: pendingTemp, mode: "grant" })) {
                              setPendingTemp(null);
                              setTempInput("");
                            }
                          }}
                        >
                          Большее ({Math.max(tempHp, pendingTemp)})
                        </button>
                        <button
                          className="tool"
                          onClick={() => {
                            if (sendState({ op: "temp_hp", amount: pendingTemp, mode: "set" })) {
                              setPendingTemp(null);
                              setTempInput("");
                            }
                          }}
                        >
                          Заменить на {pendingTemp}
                        </button>
                        <button className="tool" onClick={() => setPendingTemp(null)}>
                          Оставить {tempHp}
                        </button>
                      </span>
                    </div>
                  )}

                  {/* Silent NPC rest controls — never post to public chat */}
                  <div className="mob-rest-bar">
                    <button className="tool" onClick={() => sendState({ op: "rest", rest_kinds: ["turn"] })}>
                      Начало хода
                    </button>
                    <button className="tool" onClick={() => sendState({ op: "rest", rest_kinds: ["short"] })}>
                      Короткий отдых
                    </button>
                    <button
                      className="tool"
                      onClick={() =>
                        sendState({ op: "rest", rest_kinds: ["long"], clear_temp_hp: clearTempOnLong })
                      }
                    >
                      Длительный отдых
                    </button>
                    <label className="side-check mob-rest-check">
                      <input
                        type="checkbox"
                        checked={clearTempOnLong}
                        onChange={(e) => setClearTempOnLong(e.target.checked)}
                      />
                      Снять врем. HP при длит. отдыхе
                    </label>
                  </div>
                </>
              )}
            </section>

            {/* Instance Resources */}
            {resources.length > 0 && (
              <section className="sheet-block sheet-block-wide">
                <h3>Ресурсы экземпляра</h3>
                <ul className="mob-res-list">
                  {resources.map((res) => {
                    const remaining = hasKnownState ? (state.resources[res.id] ?? res.max) : undefined;
                    return (
                      <li key={res.id} className="mob-res-row" data-resource-id={res.id}>
                        <span>
                          <strong>{res.name}</strong>
                          {res.rest && (
                            <span className="card-badge" style={{ marginLeft: 6 }}>
                              {REST_BADGE[res.rest] ?? res.rest}
                            </span>
                          )}
                        </span>
                        <span className="mob-res-actions">
                          {hasCombatAccess && (
                            <button
                              className="tool"
                              aria-label={`Потратить ${res.name}`}
                              disabled={remaining !== undefined ? remaining <= 0 : res.max <= 0}
                              onClick={() => sendState({ op: "resource", resource_id: res.id, delta: -1 })}
                            >
                              −
                            </button>
                          )}
                          <strong className="mob-counter-val">
                            {remaining !== undefined ? remaining : "—"}/{res.max}
                          </strong>
                          {hasCombatAccess && (
                            <button
                              className="tool"
                              aria-label={`Восстановить ${res.name}`}
                              disabled={remaining === undefined || remaining >= res.max}
                              onClick={() => sendState({ op: "resource", resource_id: res.id, delta: 1 })}
                            >
                              +
                            </button>
                          )}
                          {hasKnownState && res.rest === "recharge" && (remaining ?? 0) < res.max && (
                            <button
                              className="tool tool-active"
                              onClick={() => sendState({ op: "resource", resource_id: res.id, value: res.max })}
                            >
                              Перезарядить
                            </button>
                          )}
                        </span>
                      </li>
                    );
                  })}
                </ul>
              </section>
            )}

            {/* Instance Spell Slots quick bar */}
            {slotDefs.length > 0 && (
              <section className="sheet-block sheet-block-wide">
                <h3>Ячейки заклинаний экземпляра</h3>
                <div className="mob-slots-row">
                  {slotDefs.map(({ level, total, remaining }) => (
                    <div key={level} className="mob-slot-pill" data-slot-level={level}>
                      <span className="muted">{level} кр.</span>
                      {hasCombatAccess && (
                        <button
                          className="tool"
                          aria-label={`Потратить ячейку ${level} круга`}
                          disabled={remaining !== undefined ? remaining <= 0 : total <= 0}
                          onClick={() => sendState({ op: "slot", level, delta: -1 })}
                        >
                          −
                        </button>
                      )}
                      <strong>
                        {remaining !== undefined ? remaining : "—"}/{total}
                      </strong>
                      {hasCombatAccess && (
                        <button
                          className="tool"
                          aria-label={`Восстановить ячейку ${level} круга`}
                          disabled={remaining === undefined || remaining >= total}
                          onClick={() => sendState({ op: "slot", level, delta: 1 })}
                        >
                          +
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              </section>
            )}

            {/* 6 Canonical Abilities with derived modifiers & d20 rolls */}
            <section className="sheet-block sheet-block-wide">
              <h3>Характеристики</h3>
              <div className="view-abilities">
                {ABILITIES.map((ab) => {
                  const entry = abilities[ab.key] as Record<string, unknown> | undefined;
                  const score = typeof entry?.score === "number" ? entry.score : undefined;
                  const mod = score !== undefined ? Math.floor((score - 10) / 2) : undefined;
                  return (
                    <button
                      key={ab.key}
                      className="view-ability mob-ability-btn"
                      disabled={mod === undefined}
                      title="Бросок проверки (Shift — преимущество, Alt — помеха)"
                      onClick={(e) => {
                        if (mod === undefined) return;
                        const mode = advantageFromEvent(e);
                        actions.roll(attackRollFormula(mod, mode), `${token.name}: ${ab.label}`);
                      }}
                    >
                      <span className="muted">{ab.label}</span>
                      <strong className="view-mod">{mod !== undefined ? signedBonus(mod) : "—"}</strong>
                      <span className="view-score">{score ?? "—"}</span>
                    </button>
                  );
                })}
              </div>
            </section>

            {/* Quick Saving Throws & Skills */}
            {((Array.isArray(data.savingThrows) && data.savingThrows.length > 0) ||
              (Array.isArray(data.skills) && data.skills.length > 0)) && (
              <section className="sheet-block sheet-block-wide">
                <h3>Спасброски и навыки</h3>
                <div className="mob-chips-row">
                  {Array.isArray(data.savingThrows) &&
                    data.savingThrows.map((s: Record<string, unknown>, i: number) =>
                      typeof s?.bonus === "number" ? (
                        <button
                          key={`st-${i}`}
                          className="roll-chip"
                          onClick={(e) =>
                            actions.roll(
                              attackRollFormula(s.bonus as number, advantageFromEvent(e)),
                              `${token.name}: спасбросок ${String(s.ability ?? "")}`,
                            )
                          }
                        >
                          Спас. {String(s.ability ?? "")} {signedBonus(s.bonus as number)}
                        </button>
                      ) : null,
                    )}
                  {Array.isArray(data.skills) &&
                    data.skills.map((s: Record<string, unknown>, i: number) =>
                      typeof s?.bonus === "number" ? (
                        <button
                          key={`sk-${i}`}
                          className="roll-chip"
                          onClick={(e) =>
                            actions.roll(
                              attackRollFormula(s.bonus as number, advantageFromEvent(e)),
                              `${token.name}: ${String(s.name ?? "")}`,
                            )
                          }
                        >
                          {String(s.name ?? "")} {signedBonus(s.bonus as number)}
                        </button>
                      ) : null,
                    )}
                </div>
              </section>
            )}

            {/* Legacy Attacks table quick rolls */}
            {Array.isArray(data.attacks) && data.attacks.length > 0 && (
              <section className="sheet-block sheet-block-wide">
                <h3>Атаки</h3>
                <div className="cards">
                  {data.attacks.map((atk: Record<string, unknown>, idx: number) => {
                    const name = String(atk?.name ?? `Атака ${idx + 1}`);
                    const hit = typeof atk?.attack === "number"
                      ? atk.attack
                      : typeof atk?.attack === "string" && /^[+-]?\d+$/.test(atk.attack.trim())
                        ? Number(atk.attack.trim())
                        : undefined;
                    const dmg = typeof atk?.damage === "string" ? atk.damage.trim() : "";
                    return (
                      <div key={`atk-${idx}`} className="card">
                        <div className="card-head">
                          <span className="card-title">{name}</span>
                          {hit !== undefined && (
                            <button
                              className="roll-chip"
                              onClick={(e) =>
                                actions.roll(attackRollFormula(hit, advantageFromEvent(e)), `${token.name}: ${name} — атака`)
                              }
                            >
                              {signedBonus(hit)}
                            </button>
                          )}
                          {dmg && (
                            <button
                              className="roll-chip"
                              onClick={() => actions.roll(dmg, `${token.name}: ${name} — урон`)}
                            >
                              {dmg}
                              {typeof atk?.type === "string" && atk.type ? ` ${atk.type}` : ""}
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </section>
            )}

            {/* All 6 Structured Action Categories */}
            {ACTION_SECTIONS.map(({ path, title, introKey }) => {
              const items = Array.isArray(data[path])
                ? (data[path] as Record<string, unknown>[]).filter((c) => c && typeof c === "object")
                : [];
              const intro = introKey && typeof data[introKey] === "string" ? String(data[introKey]).trim() : "";
              if (!items.length && !intro) return null;
              return (
                <section key={path} className="sheet-block sheet-block-wide">
                  <h3>{title}</h3>
                  {intro && <p className="muted mob-section-intro">{intro}</p>}
                  <div className="cards">
                    {items.map((card, i) => {
                      const cardTitle = String(card.title ?? `Действие ${i + 1}`);
                      const summary = extractActionSummary(card);
                      const linked = summary.resourceId ? resources.find((r) => r.id === summary.resourceId) : undefined;
                      return (
                        <div key={String(card.id ?? `${path}-${i}`)} className="card">
                          <div className="card-head">
                            <span className="card-title">{cardTitle}</span>
                            {summary.kindLabel && <span className="card-badge">{summary.kindLabel}</span>}
                            {summary.hitBonus !== undefined && (
                              <button
                                className="roll-chip"
                                title="Бросок попадания (Shift — преимущество, Alt — помеха)"
                                onClick={(e) =>
                                  actions.roll(
                                    attackRollFormula(summary.hitBonus!, advantageFromEvent(e)),
                                    `${token.name}: ${cardTitle} — атака`,
                                  )
                                }
                              >
                                {signedBonus(summary.hitBonus)}
                              </button>
                            )}
                            {summary.damageFormula && (
                              <button
                                className="roll-chip"
                                onClick={() =>
                                  actions.roll(
                                    summary.damageFormula!,
                                    `${token.name}: ${cardTitle} — урон${summary.damageType ? ` (${summary.damageType})` : ""}`,
                                  )
                                }
                              >
                                {summary.damageFormula}
                                {summary.damageType ? ` ${summary.damageType}` : ""}
                              </button>
                            )}
                            {summary.reach && <span className="card-badge">{summary.reach}</span>}
                            {summary.saveLabel && <span className="card-badge">{summary.saveLabel}</span>}
                            {summary.recharge && <span className="card-badge">Перезарядка {summary.recharge}</span>}
                            {summary.usageLimit && <span className="card-badge">{summary.usageLimit}</span>}
                            {linked && hasCombatAccess && (
                              <button
                                className="tool"
                                disabled={hasKnownState ? (state.resources[linked.id] ?? linked.max) <= 0 : linked.max <= 0}
                                onClick={() => sendState({ op: "resource", resource_id: linked.id, delta: -1 })}
                              >
                                −1 {linked.name} ({hasKnownState ? (state.resources[linked.id] ?? linked.max) : "—"}/{linked.max})
                              </button>
                            )}
                          </div>
                          {docHasContent(card.doc) && <RichText doc={card.doc} resources={richResources} />}
                        </div>
                      );
                    })}
                  </div>
                </section>
              );
            })}

            {/* Instance SpellBook (PB21-B2-F05/F06/F07: read-only template, atomic instance slots, unified RichText refs) */}
            {hasSpells && (
              <SpellBook
                block={{ ...MOB_SPELLBOOK_BLOCK, title: "Заклинания экземпляра" }}
                data={data}
                set={() => false}
                mobTemplate={true}
                instanceReadOnly={true}
                canMutateSlots={hasCombatAccess}
                resourcesOverride={richResources}
                instanceSlots={state?.slots}
                onSlotDelta={(level, delta) => sendState({ op: "slot", level, delta })}
              />
            )}
          </div>
        </div>
      </div>
    </SheetOpsContext.Provider>
  );
}
