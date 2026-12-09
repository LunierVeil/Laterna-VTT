import type { ComponentType } from "react";
import type { Character } from "../../../shared/api/protocol";
import type { SelectedToken } from "../../token/model/selection";

/** Command callbacks only; no transport or client state in system renderers. */
export interface SheetOps {
  list: (path: string, op: "add" | "update" | "remove", extra: { item?: object; item_id?: string; changes?: object }) => void;
  counter: (path: string, delta: number, maxPath?: string) => void;
  roll?: (formula: string, label: string) => void;
}
export interface SheetActions extends SheetOps {
  set: (path: string, value: unknown) => void;
  setMany: (changes: Record<string, unknown>) => void;
  roll: (formula: string, label: string) => void;
  rename: (name: unknown) => void;
  remove: () => void;
  reimport: () => void;
  say: (text: string) => void;
  close: () => void;
  error: (message: string) => void;
  uploadPortrait: (file: File) => Promise<string>;
  tokenState?: (payload: Record<string, unknown>) => void;
}
export interface CharacterSheetProps {
  character: Character;
  isGm: boolean;
  owner?: string;
  token?: SelectedToken;
  actions: SheetActions;
}

export interface SheetBindings {
  resolve: (key: string) => ComponentType<CharacterSheetProps> | undefined;
  /** Existing unsupported-system chrome, without a default schema. */
  unsupported: ComponentType<CharacterSheetProps>;
}
