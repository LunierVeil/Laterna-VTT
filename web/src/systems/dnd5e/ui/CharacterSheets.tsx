import type { CharacterSheetProps } from "../../../entities/character/ui/sheet-port";
import { dnd5e } from "../model/dnd5e";
import { selectMobSchema } from "../model/mob";
import { CharacterSheetView } from "./legacy/CharacterSheetView";
import { SrdArchiveButton } from "./SrdBestiary";

// Module-scope components: snapshots/reconnect must never remount local drafts.
export function Dnd5eSheet(props: CharacterSheetProps) {
  return <CharacterSheetView {...props} schema={dnd5e} />;
}
export function MobSheet(props: CharacterSheetProps) {
  const raw = props.character.data.srd_import;
  const hasArchive = raw !== undefined && raw !== null;
  return <CharacterSheetView {...props} schema={selectMobSchema(props.character.data)}
    headerExtra={hasArchive ? <SrdArchiveButton archive={raw} /> : undefined} />;
}
/** Preserve legacy unknown-system UI; this does not resolve a D&D definition. */
export function UnsupportedSheet(props: CharacterSheetProps) {
  return <CharacterSheetView {...props} />;
}
