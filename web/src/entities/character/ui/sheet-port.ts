import type { ComponentType } from "react";
import type { Character } from "../../../shared/api/protocol";
import type { SelectedToken } from "../../token/model/selection";

/** Command callbacks only; no transport or client state in system renderers. */
export interface SheetOps {
  list: (path: string, op: "add" | "update" | "remove", extra: { item?: object; item_id?: string; changes?: object }) => boolean | void;
  counter: (path: string, delta: number, maxPath?: string) => boolean | void;
  roll?: (formula: string, label: string) => boolean | void;
}
export interface SheetActions extends SheetOps {
  /** Return value is dispatch only; revert follows the matching command error or transport reset. */
  set: (path: string, value: unknown, revert?: () => void) => boolean | void;
  setMany: (changes: Record<string, unknown>) => boolean | void;
  roll: (formula: string, label: string) => boolean | void;
  rename: (name: unknown) => boolean | void;
  remove: () => boolean | void;
  reimport: () => boolean | void;
  say: (text: string) => boolean | void;
  close: () => void;
  error: (message: string) => void;
  uploadPortrait: (file: File) => Promise<string>;
  tokenState?: (payload: Record<string, unknown>) => boolean | void;
}
export interface CharacterSheetProps {
  character: Character;
  isGm: boolean;
  meId?: string;
  connected?: boolean;
  owner?: string;
  token?: SelectedToken;
  actions: SheetActions;
}

export interface SheetBindings {
  resolve: (key: string) => ComponentType<CharacterSheetProps> | undefined;
  /** Existing unsupported-system chrome, without a default schema. */
  unsupported: ComponentType<CharacterSheetProps>;
}
