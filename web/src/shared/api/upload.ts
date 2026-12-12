import { request } from "./campaign-context.ts";
/**
 * Загрузка картинки на сервер: карта сцены, картинка токена.
 *
 * Размер в пикселях узнаём до отправки - слишком большую отсекаем сразу,
 * а не после того, как она легла на сервер. Тип и размер в байтах сервер
 * проверяет сам (по сигнатуре, а не по имени файла).
 */
export async function uploadImage(
  file: File,
  limits: { maxBytes: number; maxSide: number; what: string },
): Promise<{ url: string; width: number; height: number }> {
  if (file.size > limits.maxBytes) throw new Error(`файл больше ${limits.maxBytes / 1024 / 1024} МБ`);
  let width: number, height: number;
  try {
    const bmp = await createImageBitmap(file);
    ({ width, height } = bmp);
    bmp.close();
  } catch {
    throw new Error("это не картинка или формат не поддерживается");
  }
  if (width > limits.maxSide || height > limits.maxSide) {
    throw new Error(`${limits.what} ${width}×${height}, максимум ${limits.maxSide} по стороне - уменьши`);
  }
  // Сессия уходит cookie, права сервер проверяет сам.
  const res = await request("/api/uploads", { method: "POST", body: file });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || `загрузка не удалась (${res.status})`);
  return { url: body.url, width, height };
}

/**
 * Адрес загруженной картинки или null. Портрет лежит в данных листа, а их
 * сервер проверяет только по форме - произвольный URL там возможен. Чужой
 * адрес в <img> заставил бы браузеры всех ходить на чужой сервер.
 */
export function safeUpload(value: unknown): string | null {
  return typeof value === "string" && /^\/uploads\/[0-9a-f]{32}\.(png|jpg|webp)$/.test(value) ? value : null;
}

/** Shared source-only derivative: no character identity or framing transforms. */
export function protectedThumbnail(value: unknown): string | null {
  const source = safeUpload(value);
  return source ? `/api/media/${source.slice('/uploads/'.length)}/thumbnail` : null;
}
