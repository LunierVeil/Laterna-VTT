import { useLayoutEffect, useRef, useState } from "react";
import { contextualUrl } from "../../../shared/api/campaign-context";
import { safeUpload } from "../../../shared/api/upload";
import type { SheetActions } from "../../../entities/character/ui/sheet-port";
import type { Block } from "../../../entities/character/model/legacy-sheet-schema";
import { formatSpeeds, parseSpeeds, type ParsedSpeeds } from "../model/speed";
import { SpellBook } from "./legacy/SpellBook";

const REST_OPTIONS = [
  { value: "", label: "Вручную" },
  { value: "turn", label: "Начало хода" },
  { value: "recharge", label: "Перезарядка (ручная)" },
  { value: "short", label: "Короткий отдых" },
  { value: "long", label: "Длительный отдых" },
] as const;

const REST_LABEL: Record<string, string> = Object.fromEntries(REST_OPTIONS.map((o) => [o.value, o.label]));

export const MOB_SPELLBOOK_BLOCK: Extract<Block, { kind: "spellbook" }> = {
  kind: "spellbook",
  title: "Заклинания и ячейки шаблона",
  path: "spells",
  slots: "slots",
  resourcesPath: "resources",
};

interface MobResourceRow {
  id?: string;
  name?: string;
  max?: number;
  rest?: string;
  [key: string]: unknown;
}

/**
 * Structured speed helper backed by the SINGLE canonical `Character.data.speed` string.
 * Complex custom clauses are preserved verbatim in `extra` across round-trips.
 */
export function MobSpeedEditor({
  speed,
  connected = true,
  onChange,
}: {
  speed: unknown;
  connected?: boolean;
  onChange: (next: string | null, revert?: () => void) => boolean | void;
}) {
  const canonical = typeof speed === "string" ? speed : null;
  const pending = useRef<(string | null)[]>([]);
  const [draft, setDraft] = useState<string | null | undefined>();
  useLayoutEffect(() => {
    // Canonical DTOs reconcile display, not command acceptance. The transport
    // retains cmd_id-bound rollback callbacks even when values coincide.
    // Earlier projections preserve later input; disconnect never replays it.
    const projected = pending.current.indexOf(canonical);
    pending.current = connected && projected >= 0 ? pending.current.slice(projected + 1) : [];
    setDraft(pending.current[pending.current.length - 1]);
  }, [canonical, connected]);
  const value = draft === undefined ? canonical : draft;
  const parsed = parseSpeeds(value);
  const update = (patch: Partial<ParsedSpeeds>) => {
    if (!connected) return;
    const next = formatSpeeds({ ...parsed, ...patch }) || null;
    if (next === value) return;
    const revert = () => {
      pending.current = [];
      setDraft(undefined);
    };
    if (onChange(next, revert) === false) return;
    pending.current.push(next);
    setDraft(next);
  };
  const numField = (label: string, key: "walk" | "fly" | "swim" | "climb" | "burrow") => (
    <label className="sheet-field" key={key}>
      <span className="muted">{label} (фт)</span>
      <input
        aria-label={`Скорость: ${label}`}
        inputMode="numeric"
        style={{ width: "6ch" }}
        disabled={!connected}
        value={parsed[key] === undefined ? "" : String(parsed[key])}
        onChange={(e) => {
          const raw = e.target.value.trim();
          if (raw === "") return update({ [key]: undefined, ...(key === "fly" ? { hover: false } : {}) });
          const n = Number(raw);
          if (Number.isInteger(n) && n >= 0 && n <= 9999) update({ [key]: n });
        }}
      />
    </label>
  );
  return (
    <section className="sheet-block sheet-block-wide mob-extra-block">
      <h3>Скорости (единое поле speed)</h3>
      {!connected && (
        <p className="mob-reconnect-banner" role="status">
          Переподключение к серверу — правка скоростей временно заблокирована.
        </p>
      )}
      <div className="sheet-fields mob-speed-grid">
        {numField("Ходьба", "walk")}
        {numField("Полёт", "fly")}
        <label className="side-check mob-hover-check">
          <input
            type="checkbox"
            aria-label="Парение"
            disabled={!connected || !parsed.fly}
            checked={!!parsed.fly && parsed.hover}
            onChange={(e) => update({ hover: e.target.checked })}
          />
          Парение
        </label>
        {numField("Плавание", "swim")}
        {numField("Лазание", "climb")}
        {numField("Копание", "burrow")}
      </div>
      {parsed.extra.length > 0 && (
        <p className="muted mob-speed-extra">Сохраняемые условия: {parsed.extra.join(", ")}</p>
      )}
    </section>
  );
}

/**
 * Template resource definitions editor (`Character.data.resources`).
 * All new IDs are server-issued via `character.list(op="add")`; no sheet-level spent counters.
 */
export function MobResourcesEditor({
  resources,
  connected = true,
  actions,
}: {
  resources: unknown;
  connected?: boolean;
  actions: SheetActions;
}) {
  const list: MobResourceRow[] = Array.isArray(resources)
    ? resources.filter((r): r is MobResourceRow => !!r && typeof r === "object")
    : [];
  const [name, setName] = useState("");
  const [maxText, setMaxText] = useState("1");
  const [rest, setRest] = useState<string>("short");
  const [error, setError] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editMax, setEditMax] = useState("1");
  const [editRest, setEditRest] = useState("");

  const offlineError = "Нет связи с сервером — ввод сохранён, повторите после переподключения";

  const addResource = () => {
    const cleanName = name.trim();
    const maxVal = Number(maxText.trim());
    if (!cleanName) return setError("Укажите название ресурса");
    if (!Number.isInteger(maxVal) || maxVal < 0 || maxVal > 9999) return setError("Максимум: целое 0..9999");
    if (!connected) return setError(offlineError);
    const sent = actions.list("resources", "add", { item: { name: cleanName, max: maxVal, rest } });
    if (sent === false) return setError(offlineError);
    setError(null);
    setName("");
    setMaxText("1");
  };

  const startEdit = (r: MobResourceRow) => {
    if (!r.id) return;
    setEditingId(r.id);
    setEditName(String(r.name ?? ""));
    setEditMax(typeof r.max === "number" ? String(r.max) : "1");
    setEditRest(typeof r.rest === "string" ? r.rest : "");
    setError(null);
  };

  const saveEdit = (rid: string) => {
    const cleanName = editName.trim();
    const maxVal = Number(editMax.trim());
    if (!cleanName) return setError("Укажите название ресурса");
    if (!Number.isInteger(maxVal) || maxVal < 0 || maxVal > 9999) return setError("Максимум: целое 0..9999");
    if (!connected) return setError(offlineError);
    const sent = actions.list("resources", "update", { item_id: rid, changes: { name: cleanName, max: maxVal, rest: editRest } });
    if (sent === false) return setError(offlineError);
    setError(null);
    setEditingId(null);
  };

  const normalizeLegacy = (row: MobResourceRow, idx: number) => {
    if (!connected) return setError(offlineError);
    const maxVal = typeof row.max === "number" && Number.isInteger(row.max) && row.max >= 0 && row.max <= 9999 ? row.max : 1;
    const item = { ...row, name: String(row.name ?? `Ресурс ${idx + 1}`), max: maxVal };
    delete (item as Record<string, unknown>).id;
    const sent = actions.list("resources", "add", { item });
    if (sent === false) setError(offlineError);
    else setError(null);
  };

  const dropLegacyRow = (idx: number) => {
    if (!connected) return setError(offlineError);
    const next = list.filter((_, i) => i !== idx);
    const sent = actions.set("resources", next);
    if (sent === false) setError(offlineError);
    else setError(null);
  };

  const removeResource = (rid: string) => {
    if (!connected) return setError(offlineError);
    const sent = actions.list("resources", "remove", { item_id: rid });
    if (sent === false) setError(offlineError);
    else setError(null);
  };

  return (
    <section className="sheet-block sheet-block-wide mob-extra-block">
      <h3>Ресурсы шаблона (максимумы и восстановление)</h3>
      <p className="muted mob-hint">
        Остатки ресурсов хранятся отдельно у каждого токена на карте. Новые ID выдаёт сервер.
      </p>
      {!connected && (
        <p className="mob-reconnect-banner" role="status">
          Переподключение к серверу — ввод сохранён, дождитесь восстановления связи.
        </p>
      )}
      {list.length === 0 ? (
        <p className="muted">Ресурсов пока нет.</p>
      ) : (
        <ul className="mob-res-list">
          {list.map((row, idx) => {
            const rid = typeof row.id === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(row.id) ? row.id : null;
            if (!rid) {
              return (
                <li key={`legacy-${idx}`} className="mob-res-row mob-res-legacy">
                  <span>
                    <strong>{String(row.name ?? "Ресурс без ID")}</strong>{" "}
                    <span className="card-badge">Legacy (без ID)</span>
                    {typeof row.max === "number" && <span className="muted"> · макс. {row.max}</span>}
                  </span>
                  <span className="mob-res-actions">
                    <button className="tool" onClick={() => normalizeLegacy(row, idx)}>
                      Создать с ID
                    </button>
                    <button className="tool tool-danger" onClick={() => dropLegacyRow(idx)}>
                      Убрать legacy
                    </button>
                  </span>
                </li>
              );
            }
            if (editingId === rid) {
              return (
                <li key={rid} className="mob-res-row mob-res-editing">
                  <input aria-label="Название ресурса" value={editName} onChange={(e) => setEditName(e.target.value)} />
                  <input
                    aria-label="Максимум ресурса"
                    inputMode="numeric"
                    style={{ width: "6ch" }}
                    value={editMax}
                    onChange={(e) => setEditMax(e.target.value)}
                  />
                  <select aria-label="Восстановление ресурса" value={editRest} onChange={(e) => setEditRest(e.target.value)}>
                    {REST_OPTIONS.map((o) => (
                      <option key={o.value} value={o.value}>
                        {o.label}
                      </option>
                    ))}
                  </select>
                  <button className="tool tool-active" onClick={() => saveEdit(rid)}>
                    Сохранить
                  </button>
                  <button className="tool" onClick={() => setEditingId(null)}>
                    Отмена
                  </button>
                </li>
              );
            }
            return (
              <li key={rid} className="mob-res-row">
                <span>
                  <strong>{String(row.name ?? rid)}</strong>
                  <span className="muted">
                    {" "}
                    · макс. {typeof row.max === "number" ? row.max : "—"} · {REST_LABEL[String(row.rest ?? "")] ?? "Вручную"}
                  </span>
                </span>
                <span className="mob-res-actions">
                  <button className="tool" onClick={() => startEdit(row)}>
                    Правка
                  </button>
                  <button className="tool tool-danger" onClick={() => removeResource(rid)}>
                    Удалить
                  </button>
                </span>
              </li>
            );
          })}
        </ul>
      )}
      <div className="mob-res-add">
        <input
          aria-label="Новый ресурс"
          placeholder="Название (напр. Легендарные действия)"
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <input
          aria-label="Максимум нового ресурса"
          inputMode="numeric"
          placeholder="Макс"
          style={{ width: "6ch" }}
          value={maxText}
          onChange={(e) => setMaxText(e.target.value)}
        />
        <select aria-label="Режим восстановления" value={rest} onChange={(e) => setRest(e.target.value)}>
          {REST_OPTIONS.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
        <button className="tool tool-active" onClick={addResource}>
          + Ресурс
        </button>
      </div>
      {error && <p className="sheet-hint">{error}</p>}
    </section>
  );
}

/**
 * Separate Book Illustration (`portrait`) and Gameplay Token Image (`token_image`) uploader (Figma 135:4403).
 */
export function MobImagesEditor({
  portrait,
  tokenImage,
  connected = true,
  actions,
}: {
  portrait: unknown;
  tokenImage: unknown;
  connected?: boolean;
  actions: SheetActions;
}) {
  const portraitUrl = safeUpload(portrait);
  const tokenUrl = safeUpload(tokenImage);
  const portraitRef = useRef<HTMLInputElement>(null);
  const tokenRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const upload = async (path: "portrait" | "token_image", file: File) => {
    if (!connected) {
      actions.error("Нет связи с сервером — дождитесь переподключения");
      return;
    }
    setBusy(path);
    try {
      const url = await actions.uploadPortrait(file);
      actions.set(path, url);
    } catch (e) {
      actions.error(e instanceof Error ? e.message : "не удалось загрузить изображение");
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="sheet-block sheet-block-wide mob-extra-block">
      <h3>Изображения (иллюстрация и токен)</h3>
      <div className="mob-images-grid">
        <div className="mob-image-card">
          <span className="muted">Книжная иллюстрация (лист)</span>
          <div className="mob-image-preview">
            {portraitUrl ? <img src={contextualUrl(portraitUrl)} alt="Книжная иллюстрация" /> : <span className="muted">Не задано</span>}
          </div>
          <div className="mob-res-actions">
            <button className="tool" disabled={busy === "portrait"} onClick={() => portraitRef.current?.click()}>
              {busy === "portrait" ? "…" : "Загрузить иллюстрацию"}
            </button>
            {portraitUrl && (
              <button className="tool" onClick={() => actions.set("portrait", null)}>
                Убрать
              </button>
            )}
          </div>
          <input
            ref={portraitRef}
            type="file"
            accept="image/png,image/jpeg,image/webp"
            hidden
            onChange={(e) => {
              const f = e.target.files?.[0];
              e.target.value = "";
              if (f) void upload("portrait", f);
            }}
          />
        </div>
        <div className="mob-image-card">
          <span className="muted">Изображение игрового токена</span>
          <div className="mob-image-preview mob-image-token">
            {tokenUrl ? (
              <img src={contextualUrl(tokenUrl)} alt="Изображение токена" />
            ) : portraitUrl ? (
              <img src={contextualUrl(portraitUrl)} alt="Токен (из иллюстрации)" />
            ) : (
              <span className="muted">Как иллюстрация</span>
            )}
          </div>
          <div className="mob-res-actions">
            <button className="tool" disabled={busy === "token_image"} onClick={() => tokenRef.current?.click()}>
              {busy === "token_image" ? "…" : "Загрузить токен"}
            </button>
            {tokenUrl && (
              <button className="tool" onClick={() => actions.set("token_image", null)}>
                Сбросить
              </button>
            )}
          </div>
          <input
            ref={tokenRef}
            type="file"
            accept="image/png,image/jpeg,image/webp"
            hidden
            onChange={(e) => {
              const f = e.target.files?.[0];
              e.target.value = "";
              if (f) void upload("token_image", f);
            }}
          />
        </div>
      </div>
    </section>
  );
}

/** Mob template SpellBook wrapper: edits ONLY template totals (`slots.<1..9>.total`) and spell cards. */
export function MobTemplateSpellBook({ data, set }: { data: Record<string, unknown>; set: (path: string, value: unknown) => boolean | void }) {
  return <SpellBook block={MOB_SPELLBOOK_BLOCK} data={data} set={set} mobTemplate={true} />;
}
