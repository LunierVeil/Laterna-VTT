import { campaignEpoch, request } from "./campaign-context";

export async function fetchBestiary(signal: AbortSignal): Promise<unknown> {
  const epoch = campaignEpoch();
  const response = await request("/api/bestiary", { signal });
  if (!response.ok) throw new Error("Не удалось открыть бестиарий. Проверьте соединение и доступ.");
  const data: unknown = await response.json();
  if (signal.aborted || campaignEpoch() !== epoch) {
    throw new DOMException("Контекст кампании изменился", "AbortError");
  }
  return data;
}
