import { useUi as store } from "./store";
import type { UiState } from "./model";

let projectionEpoch = 0;

/** App/session-only projection writer and identity/scene lifecycle boundary. */
export const projectionActions: Pick<UiState, "setPermissions" | "beginScene" | "setMe" | "setConnected" | "setCampaign" | "setUsers" | "setLastInvite" | "setMessages" | "pushMessage" | "setScene" | "setCharacters" | "putCharacter" | "dropCharacter" | "purgePrivateProjections" | "setCombat" | "setSelected" | "setChaining" | "flashError" | "flashNotice" | "openCharacter"> & {
  captureSession: () => () => boolean;
  captureProjections: () => () => boolean;
  onSessionChange: (listener: () => void) => () => void;
} = {
  onSessionChange: listener => store.subscribe((next, previous) => {
    if (next.sessionEpoch !== previous.sessionEpoch) listener();
  }),
  captureProjections: () => {
    const epoch = projectionEpoch;
    return () => epoch === projectionEpoch;
  },
  captureSession: () => {
    const epoch = store.getState().sessionEpoch;
    return () => store.getState().sessionEpoch === epoch;
  },
  beginScene: () => store.getState().beginScene(),
  setMe: (...args) => store.getState().setMe(...args),
  setConnected: (...args) => store.getState().setConnected(...args),
  setPermissions: (...args) => store.getState().setPermissions(...args),
  setCampaign: (...args) => store.getState().setCampaign(...args),
  setUsers: (...args) => store.getState().setUsers(...args),
  setLastInvite: (...args) => store.getState().setLastInvite(...args),
  setMessages: (...args) => store.getState().setMessages(...args),
  pushMessage: (...args) => store.getState().pushMessage(...args),
  setScene: (...args) => store.getState().setScene(...args),
  setCharacters: (...args) => store.getState().setCharacters(...args),
  putCharacter: (...args) => store.getState().putCharacter(...args),
  dropCharacter: (...args) => store.getState().dropCharacter(...args),
  purgePrivateProjections: () => {projectionEpoch++; store.getState().purgePrivateProjections();},
  setCombat: (...args) => store.getState().setCombat(...args),
  setSelected: (...args) => store.getState().setSelected(...args),
  setChaining: (...args) => store.getState().setChaining(...args),
  flashError: (...args) => store.getState().flashError(...args),
  flashNotice: (...args) => store.getState().flashNotice(...args),
  openCharacter: (...args) => store.getState().openCharacter(...args),
};
