import { gameplayDefaults, interactionDefaults, campaignDefaults } from "./defaults";
import type { GameplaySlice, SliceCreator } from "./model";

/** Existing gameplay defaults/actions; cross-domain partial updates retain their original order. */
export const createGameplaySlice: SliceCreator<GameplaySlice> = (set) => ({
  ...gameplayDefaults(),
  beginScene: () => set({
    combat: null, sceneName: "", gridSize: 70, background: null,
    users: [], connected: false, myPermissions: null, selected: null, selectionCount: 0,
    selectionEditable: 0, chaining: false, zoom: 1,
  }),
  setMessages: (messages) => set({ messages }),
  pushMessage: (m) => set((s) => ({ messages: [...s.messages, m].slice(-200) })),
  setScene: (sceneName, gridSize, background) => set({ sceneName, gridSize, background }),
  setCharacters: (list) =>
    set((s) => {
      const next = Object.fromEntries(list.map((c) => [c.id, c]));
      return {
        characters: next,
        openCharacterId: s.openCharacterId && next[s.openCharacterId] ? s.openCharacterId : null,
      };
    }),
  putCharacter: (c) => set((s) => ({ characters: { ...s.characters, [c.id]: c } })),
  dropCharacter: (id) =>
    set((s) => {
      const { [id]: _, ...rest } = s.characters;
      return { characters: rest, openCharacterId: s.openCharacterId === id ? null : s.openCharacterId };
    }),
  purgePrivateProjections: () => set({ ...gameplayDefaults(), ...interactionDefaults(), ...campaignDefaults(), connected: false }),
  setCombat: (combat) => set({ combat })
});
