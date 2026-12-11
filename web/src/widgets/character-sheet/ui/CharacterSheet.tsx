import type { SceneSocket } from "../../../shared/api/scene-socket";
import type { Character } from "../../../shared/api/protocol";
import { uploadImage } from "../../../shared/api/upload";
import { useUi, uiActions, selectIsGm, selectMe, selectAccounts, selectSelected, selectConnected } from "../../../state/public";
import type { SheetBindings } from "../../../entities/character/ui/sheet-port";
import { createSheetActions } from "../model/sheet-actions";

/** Connected host; editing, drafts and Context remain in the renderer. */
export function CharacterSheet({ character, socket, sheet }: { character: Character; socket: SceneSocket; sheet: SheetBindings }) {
  const accounts = useUi(selectAccounts);
  const isGm = useUi(selectIsGm);
  const me = useUi(selectMe);
  const selected = useUi(selectSelected);
  const connected = useUi(selectConnected);
  const canEdit = character.can_edit !== false;
  const actions = createSheetActions(character.id, (name, payload, revert) => {
    if (!canEdit && name.startsWith("character.")) {
      uiActions.flashError("Лист открыт только для чтения");
      return false;
    }
    return socket.isOpen() ? socket.send(name, payload, revert ? {apply: () => {}, revert} : undefined) : "";
  },
    () => useUi.getState().isGm && useUi.getState().hiddenRolls, {
      close: () => uiActions.openCharacter(null),
      error: uiActions.flashError,
      uploadPortrait: async file => {
        if (!canEdit) throw new Error("Лист открыт только для чтения");
        const { url } = await uploadImage(file, { maxBytes: (isGm ? 25 : 5) * 1024 * 1024, maxSide: 2048, what: "портрет" });
        return url;
      },
    });
  const View = sheet.resolve(character.system) ?? sheet.unsupported;
  const activeToken = selected && selected.character_id === character.id ? selected : undefined;
  // Remount renderer on access_tier change so local draft/pending inputs are purged on downgrade.
  return <View key={`${character.id}:${character.access_tier ?? "legacy"}`} character={character} isGm={isGm} meId={me?.id} connected={connected} token={activeToken}
    owner={accounts.find(a => a.id === character.owner_id)?.name} actions={actions} />;
}
