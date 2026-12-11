import { campaignContext, campaignEpoch, request } from "../../shared/api/campaign-context";
import { useCallback, useEffect, useState } from "react";
import { useUi, selectSessionEpoch } from "../../state/public";
import { projectionActions } from "../../state/bridge";
import type { Character, SceneInfo, UserInfo } from "../../shared/api/protocol";

const GM_SCENE = "lanterna.gmScene";
let cancelCharacters: (() => void) | undefined;

/** One authoritative catalog read, fenced by session and owning transport.
 * Live WS writes received while HTTP is pending win over its captured DTO.
 */
export function loadCharacters(isCurrent: () => boolean = projectionActions.captureSession()): {cancel: () => void; settled: Promise<void>; changed: (id: string) => void} {
  const controller = new AbortController();
  const touched = new Set<string>();
  let pending = true;
  const projections = projectionActions.captureProjections();
  const session = projectionActions.captureSession(), epoch = campaignEpoch();
  const active = () => !controller.signal.aborted && projections() && session() && isCurrent() && campaignEpoch() === epoch;
  const cancel = () => {pending = false; touched.clear(); controller.abort();};
  const changed = (id: string) => {if (pending && active()) touched.add(id);};
  if (!active()) return {cancel, settled: Promise.resolve(), changed};
  cancelCharacters?.();
  cancelCharacters = cancel;
  const before = useUi.getState().characters;
  const settled = (async () => {
    try {
      const response = await request("/api/characters", {signal: controller.signal});
      if (!response.ok) throw new Error(`/api/characters: ${response.status}`);
      const list: Character[] = await response.json();
      if (!active()) return;
      const next: Record<string, Character> = Object.fromEntries(list.map(character => [character.id, character]));
      const live = useUi.getState().characters;
      for (const id of new Set([...Object.keys(before), ...Object.keys(live), ...touched])) {
        if (!touched.has(id) && live[id] === before[id]) continue;
        if (live[id]) next[id] = live[id];
        else delete next[id];
      }
      const open = useUi.getState().openCharacterId;
      if (open && !next[open]) projectionActions.dropCharacter(open);
      projectionActions.setCharacters(Object.values(next));
    } catch (error) {
      if (active()) throw error;
    } finally {
      pending = false;
      touched.clear();
      if (cancelCharacters === cancel) cancelCharacters = undefined;
    }
  })();
  return {cancel, settled, changed};
}

/** Cancellation saves work; the epoch also rejects responses that ignore abort. */
export function loadCampaignData(onScene: (id: string) => void): {cancel: () => void; settled: Promise<void>} {
  const controller = new AbortController();
  const current = projectionActions.captureSession(), projections = projectionActions.captureProjections();
  const active = () => !controller.signal.aborted && current() && projections();
  const read = async (url: string) => {
    const response = await request(url, {signal: controller.signal});
    if (!response.ok) throw new Error(`${url}: ${response.status}`);
    return response.json();
  };
  const catalog = loadCharacters(active);
  const characters = catalog.settled.catch(error => {if (active()) console.error("не получил листы", error);});
  const campaign = read("/api/campaign")
    .then((campaign: {active_scene_id: string; scenes?: SceneInfo[]}) => {
      if (!active()) return;
      const saved = localStorage.getItem(`${GM_SCENE}:${campaignContext()?.campaign_id ?? ""}`);
      const allowed = campaign.scenes?.some(scene => scene.id === saved);
      onScene(allowed ? saved! : campaign.active_scene_id);
    })
    .catch(error => {if (active()) console.error("не получил кампанию", error);});
  return {cancel: () => {controller.abort(); catalog.cancel();}, settled: Promise.all([characters, campaign]).then(() => {})};
}

/** The route belongs to a session epoch, not merely to a possibly reused user id. */
export function useCampaignScene(
  me: UserInfo | null,
  resetRolls: () => void,
  setLoginNotice: (notice: string | null) => void,
) {
  const epoch = useUi(selectSessionEpoch);
  const [route, setRoute] = useState<{epoch: number; id: string | null}>({epoch, id: null});
  const sceneId = me && route.epoch === epoch ? route.id : null;
  useEffect(() => {
    resetRolls();
    if (!me) {
      setRoute({epoch, id: null});
      return;
    }
    setLoginNotice(null);
    return loadCampaignData(id => setRoute({epoch, id})).cancel;
  }, [epoch]);

  const setSceneId = useCallback((id: string) => {
    if (useUi.getState().sessionEpoch === epoch && useUi.getState().me) setRoute({epoch, id});
  }, [epoch]);
  const openScene = useCallback((id: string) => {
    if (useUi.getState().sessionEpoch !== epoch || !useUi.getState().me) return;
    localStorage.setItem(`${GM_SCENE}:${campaignContext()?.campaign_id ?? ""}`, id);
    setRoute({epoch, id});
  }, [epoch]);

  return { sceneId, setSceneId, openScene };
}
