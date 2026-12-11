import { useState } from "react";
import type { CharacterSheetProps } from "../../../entities/character/ui/sheet-port";
import { dnd5e } from "../model/dnd5e";
import { selectMobSchema } from "../model/mob";
import { CharacterSheetView } from "./legacy/CharacterSheetView";
import { SrdArchiveButton } from "./SrdBestiary";
import { MobInstanceSheet } from "./MobInstanceSheet";
import {
  MobImagesEditor,
  MobResourcesEditor,
  MobSpeedEditor,
  MobTemplateSpellBook,
} from "./MobTemplateExtras";

// Module-scope components: snapshots/reconnect must never remount local drafts.
export function Dnd5eSheet(props: CharacterSheetProps) {
  return <CharacterSheetView {...props} schema={dnd5e} />;
}
export function MobSheet(props: CharacterSheetProps) {
  const [mode, setMode] = useState<"instance" | "template">(() => (props.token ? "instance" : "template"));
  const data = props.character.data as Record<string, unknown>;
  const raw = data.srd_import;
  const hasArchive = raw !== undefined && raw !== null;

  if (props.token && mode === "instance") {
    return (
      <MobInstanceSheet
        key={props.token.id}
        {...props}
        token={props.token}
        onOpenTemplate={() => setMode("template")}
      />
    );
  }

  return (
    <CharacterSheetView
      {...props}
      schema={selectMobSchema(props.character.data)}
      headerExtra={
        <>
          {props.token && (
            <button className="tool tool-active" onClick={() => setMode("instance")}>
              Экземпляр: {props.token.name}
            </button>
          )}
          {hasArchive && <SrdArchiveButton archive={raw} />}
        </>
      }
      tabExtras={{
        statblock: (
          <>
            <div className="sheet-cell">
              <MobSpeedEditor speed={data.speed} connected={props.connected} onChange={(next, revert) => props.actions.set("speed", next, revert)} />
            </div>
            <div className="sheet-cell">
              <MobResourcesEditor resources={data.resources} connected={props.connected} actions={props.actions} />
            </div>
            <div className="sheet-cell">
              <MobImagesEditor portrait={data.portrait} tokenImage={data.token_image} connected={props.connected} actions={props.actions} />
            </div>
          </>
        ),
        spells: (
          <div className="sheet-cell">
            <MobTemplateSpellBook data={data} set={props.actions.set} />
          </div>
        ),
      }}
    />
  );
}
/** Preserve legacy unknown-system UI; this does not resolve a D&D definition. */
export function UnsupportedSheet(props: CharacterSheetProps) {
  return <CharacterSheetView {...props} />;
}
