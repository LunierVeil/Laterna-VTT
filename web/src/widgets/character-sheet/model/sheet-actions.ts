import type { SheetActions } from "../../../entities/character/ui/sheet-port";

const DISCONNECTED_MSG = "Нет связи с сервером — дождитесь переподключения";

/** Connected host supplies the live hidden-roll preference, not a captured snapshot. */
export function createSheetActions(id: string, send: (name: string, payload: Record<string, unknown>, revert?: () => void) => string | false | void,
  hidden: () => boolean, local: Pick<SheetActions, "close" | "error" | "uploadPortrait">): SheetActions {
  const dispatch = (name: string, payload: Record<string, unknown>, revert?: () => void): boolean => {
    const sent = revert ? send(name, payload, revert) : send(name, payload);
    if (sent === false) return false;
    if (sent === "") {
      local.error(DISCONNECTED_MSG);
      return false;
    }
    return true;
  };
  return {
    ...local,
    set: (path, value, revert) => dispatch("character.update", { id, set: { [path]: value } }, revert),
    setMany: changes => dispatch("character.update", { id, set: changes }),
    rename: name => dispatch("character.update", { id, name: name ?? "" }),
    remove: () => dispatch("character.delete", { id }),
    reimport: () => dispatch("character.reimport", { id }),
    say: text => dispatch("chat.say", { text }),
    roll: (formula, label) => dispatch("dice.roll", { formula, label, hidden: hidden() }),
    list: (path, op, extra) => dispatch("character.list", { id, path, op, ...extra }),
    counter: (path, delta, maxPath) => dispatch("character.counter", { id, path, delta, ...(maxPath ? { max_path: maxPath } : {}) }),
    tokenState: payload => dispatch("token.state", payload),
  };
}
