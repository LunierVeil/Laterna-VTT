/** Server metadata is a precondition. Cookies remain the sole credentials. */
export type CampaignContext = {campaign_id: string; generation: number; csrf: string | null};
let context: CampaignContext | null = null;
let epoch = 0;
const pending = new Set<AbortController>();
const resetListeners = new Set<() => void>();
export const campaignContext = () => context;
export const campaignEpoch = () => epoch;
export const onCampaignReset = (listener: () => void) => {
  resetListeners.add(listener);
  return () => { resetListeners.delete(listener); };
};

export function invalidateGameplayTransport() {
  epoch++;
  for (const controller of pending) controller.abort();
  pending.clear();
}

export function clearCampaignContext() {
  invalidateGameplayTransport();
  context = null;
  for (const listener of resetListeners) listener();
}

export async function bootstrap(): Promise<CampaignContext> {
  const captured = epoch;
  const response = await fetch("/api/bootstrap", {credentials: "same-origin", cache: "no-store"});
  if (!response.ok) throw new Error("Не удалось получить контекст кампании");
  const next: CampaignContext = await response.json();
  if (typeof next.campaign_id !== "string" || !next.campaign_id || !Number.isSafeInteger(next.generation) || next.generation < 0 ||
      next.csrf !== null && typeof next.csrf !== "string") throw new Error("Некорректный контекст кампании");
  if (captured !== epoch) throw new Error("Контекст изменился");
  if (context && (context.campaign_id !== next.campaign_id || context.generation !== next.generation)) {
    clearCampaignContext();
    throw new Error("Кампания сменилась. Войдите снова.");
  }
  context = next;
  return next;
}

export function contextualUrl(url: string): string {
  if (!context) return url;
  const separator = url.includes("?") ? "&" : "?";
  return `${url}${separator}campaign_id=${encodeURIComponent(context.campaign_id)}&generation=${context.generation}`;
}

export async function request(url: string, options: RequestInit = {}): Promise<Response> {
  const captured = epoch;
  const ctx = context ?? await bootstrap();
  if (captured !== epoch) throw new Error("Контекст изменился");
  const controller = new AbortController();
  const abort = () => controller.abort();
  options.signal?.addEventListener("abort", abort, {once: true});
  if (options.signal?.aborted) controller.abort();
  pending.add(controller);
  const headers = new Headers(options.headers);
  headers.set("X-Laterna-Campaign-Id", ctx.campaign_id);
  headers.set("X-Laterna-Campaign-Generation", String(ctx.generation));
  headers.set("X-Laterna-Request", "1");
  if (ctx.csrf) headers.set("X-Laterna-CSRF", ctx.csrf);
  try {
    const response = await fetch(url, {...options, headers, signal: controller.signal, credentials: "same-origin"});
    if (captured !== epoch) throw new Error("Контекст изменился");
    const preauth = ["/api/login", "/api/gm/login", "/api/invite/info", "/api/invite/accept"].includes(url);
    const stale = response.status === 409 && (await response.clone().json().catch(() => ({}))).detail === "stale_context";
    // Reading the error body can race a reset and a newer bootstrap too.
    if (captured !== epoch) throw new Error("Контекст изменился");
    if (stale || !preauth && response.status === 401) {
      clearCampaignContext();
    }
    if (preauth && response.ok) await bootstrap();
    return response;
  } finally {
    pending.delete(controller);
    options.signal?.removeEventListener("abort", abort);
  }
}
