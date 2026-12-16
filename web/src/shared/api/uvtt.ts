import { contextualUrl, request } from "./campaign-context.ts";

export const MAX_UVTT_FILE_BYTES = 36 * 1024 * 1024;

export type UvttDiagnostic = {
  disposition: "supported" | "converted" | "unsupported" | "unknown" | "dropped_invalid" | "blocking";
  path: string;
  code: string;
  reason: string;
};

export type UvttPreviewWall = {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  kind: "wall" | "door";
  door_state: "closed" | "open";
  blocks_movement: boolean;
  blocks_sight: boolean;
  source: "line_of_sight" | "objects_line_of_sight" | "portals";
};

export type UvttPreviewLight = {
  anchor_kind: "scene";
  x: number;
  y: number;
  bright_radius: number;
  dim_radius: number;
  enabled: boolean;
  visibility: "public";
};

export type UvttPreviewResponse = {
  preview_id: string;
  can_confirm: boolean;
  format_version: "0.2" | "0.3";
  width: number;
  height: number;
  grid_size: number;
  lighting_ambient: "none" | null;
  counts: {
    walls: number;
    doors: number;
    lights: number;
    enabled_lights: number;
  };
  walls: UvttPreviewWall[];
  lights: UvttPreviewLight[];
  warnings: UvttDiagnostic[];
  blocking_issues: UvttDiagnostic[];
  loss_report: UvttDiagnostic[];
  preview_image_url: string;
};

export type UvttConfirmRequest = {
  preview_id: string;
  name: string;
  folder_id: string | null;
};

export type UvttConfirmResponse = {
  scene_id: string;
  name: string;
  folder_id: string | null;
  background_url: string;
  width: number;
  height: number;
  grid_size: number;
  walls_count: number;
  lights_count: number;
  idempotent_replay: boolean;
};

function extractErrorMessage(body: unknown, fallback: string): string {
  if (!body || typeof body !== "object") return fallback;
  const record = body as Record<string, unknown>;
  const detail = record.detail;
  if (typeof detail === "string" && detail) return detail;
  if (detail && typeof detail === "object") {
    const nested = detail as Record<string, unknown>;
    if (typeof nested.message === "string" && nested.message) return nested.message;
  }
  return fallback;
}

export async function previewUvtt(file: File, signal?: AbortSignal): Promise<UvttPreviewResponse> {
  if (file.size > MAX_UVTT_FILE_BYTES) {
    throw new Error(`UVTT-файл больше ${MAX_UVTT_FILE_BYTES / 1024 / 1024} МБ`);
  }
  const response = await request("/api/scenes/uvtt/preview", {
    method: "POST",
    body: file,
    signal,
  });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(extractErrorMessage(body, `Не удалось разобрать UVTT (${response.status})`));
  }
  return body as UvttPreviewResponse;
}

export async function confirmUvttImport(
  payload: UvttConfirmRequest,
  signal?: AbortSignal,
): Promise<UvttConfirmResponse> {
  const response = await request("/api/scenes/uvtt/confirm", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal,
  });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(extractErrorMessage(body, `Не удалось импортировать сцену (${response.status})`));
  }
  return body as UvttConfirmResponse;
}

export async function cancelUvttPreview(previewId: string): Promise<void> {
  if (!/^[0-9a-f]{32}$/.test(previewId)) return;
  await request(`/api/scenes/uvtt/preview/${previewId}`, { method: "DELETE" }).catch(() => undefined);
}

export function uvttPreviewImageUrl(preview: UvttPreviewResponse): string {
  if (!/^[0-9a-f]{32}$/.test(preview.preview_id)) {
    throw new Error("Некорректный идентификатор превью UVTT");
  }
  return contextualUrl(`/api/scenes/uvtt/preview/${preview.preview_id}/image`);
}
