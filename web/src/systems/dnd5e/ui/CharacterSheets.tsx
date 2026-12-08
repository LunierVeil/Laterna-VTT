import type { CharacterSheetProps } from "../../../entities/character/ui/sheet-port";
import { dnd5e } from "../model/dnd5e";
import { mob, srdMob } from "../model/mob";
import { CharacterSheetView } from "./legacy/CharacterSheetView";
import { SrdArchiveButton } from "./SrdBestiary";
import { isSrdArchive } from "../model/bestiary";

// Module-scope components: snapshots/reconnect must never remount local drafts.
export function Dnd5eSheet(props: CharacterSheetProps) {
  return <CharacterSheetView {...props} schema={dnd5e} />;
}
export function MobSheet(props: CharacterSheetProps) {
  const raw = props.character.data.srd_import;
  const archive = isSrdArchive(raw) ? raw : undefined;
  return <CharacterSheetView {...props} schema={archive ? srdMob : mob}
    headerExtra={archive && <SrdArchiveButton archive={archive} />} />;
}
/** Preserve legacy unknown-system UI; this does not resolve a D&D definition. */
export function UnsupportedSheet(props: CharacterSheetProps) {
  return <CharacterSheetView {...props} />;
}
