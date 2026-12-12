import { contextualUrl } from "../../../shared/api/campaign-context";
import { useRef, useState } from "react";
import { safeUpload, protectedThumbnail } from "../../../shared/api/upload";
import { at } from "../model/tokenStats";
import { SrdBestiary } from "./SrdBestiary";
import type { Character } from "../../../shared/api/protocol";
import type { CatalogRootProps, PlayerCatalogProps, MobCatalogProps } from "../../../entities/character/ui/catalog-slot";

/** Листы персонажей: свои; у ГМ - все, с подписью, чей. */
export function PlayerSheets({ list, accounts, isGm, renderRow, onCreate, onImport: importFile, onPlace }: PlayerCatalogProps) {
  const file = useRef<HTMLInputElement>(null);

  return (
    <>
      {list.length === 0 && <p className="muted side-note">Пока ни одного листа.</p>}
      <ul className="sheet-list">
        {list.map((c) => {
          const role = c.system === "mob" ? at(c.data, "role") : undefined;
          const roleBadge = role === "companion" ? "Спутник" : role === "npc" ? "NPC" : c.system === "mob" ? "Существо" : null;
          return renderRow({
            character: c,
            extra: <button className="tool" onClick={() => onPlace(c)}>На карту</button>,
            children: (
              (isGm || roleBadge) && (
                <span className="muted sheet-row-sub">
                  {roleBadge ? `${roleBadge}${isGm ? " · " : ""}` : ""}
                  {isGm ? (accounts.find((a) => a.id === c.owner_id)?.name ?? "без владельца") : ""}
                </span>
              )
            ),
          });
        })}
      </ul>
      <button className="tool" onClick={onCreate}>
        Новый персонаж
      </button>
      <input
        ref={file}
        type="file"
        accept=".json,application/json"
        hidden
        onChange={(e) => {
          const f = e.target.files?.[0];
          e.target.value = "";
          if (f) void importFile(f);
        }}
      />
      <button className="tool" onClick={() => file.current?.click()}>
        Импорт из Long Story Short
      </button>
      <p className="muted side-note">JSON из кнопки «скачать» на mycharacterbuilder.com или из самого LSS.</p>
    </>
  );
}

/**
 * Мобы и NPC - только у ГМ. Лист - шаблон: «На карту» ставит экземпляр
 * со своими хитами и номером (Гоблин 1, Гоблин 2). Нужен другой вариант
 * («гоблин с луком») - «Копия», и правишь её.
 */
export function MobSheets({ list, accounts = [], placeHidden, renderRow, onCreate, onCreateWith, onFromSrd, loadBestiary, resetKey, onCopy, onPlace: place, onPlaceHidden }: MobCatalogProps) {
  const [companionOpen, setCompanionOpen] = useState(false);
  const [companionOwner, setCompanionOwner] = useState("");
  const players = accounts.filter((a) => !a.is_gm);
  const num = (c: Character, path: string) => {
    const v = at(c.data, path);
    return typeof v === "number" ? v : "—";
  };

  return (
    <>
      {list.length === 0 && <p className="muted side-note">Мобов пока нет. Заведи шаблон - и ставь на карту сколько нужно.</p>}
      <ul className="sheet-list">
        {list.map((c) => {
          const portrait = safeUpload(at(c.data, "portrait")) ?? safeUpload(at(c.data, "token_image"));
          const role = at(c.data, "role");
          const ownerName = c.owner_id ? accounts.find((a) => a.id === c.owner_id && !a.is_gm)?.name : undefined;
          return (
            renderRow({
              character: c,
              deletionImpact: " и потеряют свои хиты",
              avatar: (
                <span className="mob-avatar">
                  {portrait ? <img src={contextualUrl(protectedThumbnail(portrait)!)} alt="" /> : c.name.trim().charAt(0).toUpperCase() || "?"}
                </span>
              ),
              extra: (
                <span className="mob-actions">
                  <button className="tool" title="поставить в центр экрана" onClick={() => place(c)}>
                    На карту
                  </button>
                  <button
                    className="tool"
                    title="копия листа - другой вариант моба"
                    onClick={() => onCopy(c)}
                  >
                    Копия
                  </button>
                </span>
              ),
              children: <span className="muted sheet-row-sub">
                {role === "npc" ? "NPC · " : role === "companion" ? "Спутник · " : ""}
                хиты {num(c, "hp.max")} · КД {num(c, "ac")}
                {typeof at(c.data, "cr") === "string" && at(c.data, "cr") !== "" && ` · опасность ${at(c.data, "cr")}`}
                {ownerName && ` · игрок: ${ownerName}`}
              </span>
            })
          );
        })}
      </ul>
      <div className="mob-create-row">
        <button className="tool" onClick={onCreate}>
          Новый моб
        </button>
        {onCreateWith && (
          <>
            <button className="tool" onClick={() => onCreateWith({ name: "Новый NPC", role: "npc" })}>
              + NPC
            </button>
            <button
              className="tool"
              aria-expanded={companionOpen}
              onClick={() => {
                if (!players.length) onCreateWith({ name: "Новый спутник", role: "companion" });
                else setCompanionOpen((v) => !v);
              }}
            >
              + Спутник
            </button>
          </>
        )}
      </div>
      {companionOpen && onCreateWith && (
        <div className="mob-companion-box">
          <label className="sheet-field">
            <span className="muted">Владелец спутника</span>
            <select aria-label="Владелец спутника" value={companionOwner} onChange={(e) => setCompanionOwner(e.target.value)}>
              <option value="">Мастер (без игрока)</option>
              {players.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          <div className="mob-create-row">
            <button
              className="tool tool-active"
              onClick={() => {
                const ok = onCreateWith({
                  name: "Новый спутник",
                  role: "companion",
                  ...(companionOwner ? { owner_id: companionOwner } : {}),
                });
                if (ok !== false) {
                  setCompanionOpen(false);
                  setCompanionOwner("");
                }
              }}
            >
              Создать спутника
            </button>
            <button className="tool" onClick={() => setCompanionOpen(false)}>
              Отмена
            </button>
          </div>
        </div>
      )}
      <SrdBestiary onCreate={onFromSrd} loadBestiary={loadBestiary} resetKey={resetKey} />
      <label className="side-check" title="новые токены сразу скрыты от игроков - засада">
        <input type="checkbox" checked={placeHidden} onChange={(e) => onPlaceHidden(e.target.checked)} />
        Ставить скрытыми
      </label>
      <p className="muted side-note">
        У каждого моба на карте свои хиты и боевое состояние. Игроки видят только свои токены и назначенных спутников.
      </p>
    </>
  );
}

export function CharacterCatalog({ characters, isGm, renderPlayers, renderMobs }: CatalogRootProps) {
  const [kind, setKind] = useState<"pc" | "mob">("pc");
  const all = Object.values(characters);
  const mobs = all.filter((c) => c.system === "mob");
  const pcs = isGm ? all.filter((c) => c.system !== "mob") : all;

  return (
    <div className="side-panel">
      {isGm && (
        <div className="seg-group" role="tablist">
          <button role="tab" aria-selected={kind === "pc"} className={kind === "pc" ? "seg seg-on" : "seg"} onClick={() => setKind("pc")}>
            Персонажи игроков
          </button>
          <button role="tab" aria-selected={kind === "mob"} className={kind === "mob" ? "seg seg-on" : "seg"} onClick={() => setKind("mob")}>
            Мобы и NPC
          </button>
        </div>
      )}
      {isGm && kind === "mob" ? (
        renderMobs(mobs)
      ) : (
        renderPlayers(pcs)
      )}
    </div>
  );
}
