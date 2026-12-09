import type { Token } from "../../../shared/api/protocol";

/** Что нужно карточки токена. Без координат: они меняются на каждом кадре драга. */
export type SelectedToken = Pick<
  Token,
  "id" | "name" | "color" | "owner_id" | "size" | "character_id" | "image_url" | "layer" | "hp" | "instance_state"
>;

/**
 * PB21-B2-F08 / F08a: Fail-closed UI authorization check matching server `_require_token_state_access` / `token_for`.
 * Authorizes GM or a player with a confirmed non-empty `meId` who explicitly owns BOTH the token and its linked mob template.
 * Intentionally does NOT require `instance_state != null`, so migrated legacy mob tokens with
 * `NULL state_json` remain accessible for lazy server initialization on their first mutation.
 */
export function canControlInstanceCombat(params: {
  isGm: boolean;
  meId?: string | null;
  tokenOwnerId: string | null | undefined;
  characterOwnerId: string | null | undefined;
}): boolean {
  if (params.isGm) return true;
  const me = typeof params.meId === "string" ? params.meId.trim() : "";
  if (!me) return false;
  if (!params.tokenOwnerId || !params.characterOwnerId) return false;
  return params.tokenOwnerId === me && params.characterOwnerId === me;
}
