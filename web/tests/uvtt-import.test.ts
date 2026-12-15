import { beforeEach, test } from "node:test";
import assert from "node:assert/strict";
import { bootstrap, clearCampaignContext } from "../src/shared/api/campaign-context.ts";
import {
  cancelUvttPreview,
  confirmUvttImport,
  MAX_UVTT_FILE_BYTES,
  previewUvtt,
  uvttPreviewImageUrl,
  type UvttPreviewResponse,
} from "../src/shared/api/uvtt.ts";

beforeEach(async (t) => {
  clearCampaignContext();
  const prime = t.mock.method(globalThis, "fetch", async () =>
    Response.json({ campaign_id: "camp-1", generation: 4, csrf: "csrf-token" }),
  );
  await bootstrap();
  prime.mock.restore();
});

test("previewUvtt rejects files exceeding 36 MiB without making an HTTP request", async (t) => {
  const fetchMock = t.mock.method(globalThis, "fetch", async () => {
    throw new Error("must not fetch");
  });
  const bigFile = new File(["x"], "huge.uvtt", { type: "application/json" });
  Object.defineProperty(bigFile, "size", { value: MAX_UVTT_FILE_BYTES + 1 });
  await assert.rejects(previewUvtt(bigFile), /больше 36 МБ/);
  assert.equal(fetchMock.mock.callCount(), 0);
});

test("previewUvtt posts raw UVTT file with campaign context headers and extracts nested errors", async (t) => {
  const previewDoc: UvttPreviewResponse = {
    preview_id: "a".repeat(32),
    can_confirm: true,
    format_version: "0.3",
    width: 200,
    height: 120,
    grid_size: 20,
    lighting_ambient: null,
    counts: { walls: 1, doors: 0, lights: 0, enabled_lights: 0 },
    walls: [],
    lights: [],
    warnings: [],
    blocking_issues: [],
    loss_report: [],
    preview_image_url: `/api/scenes/uvtt/preview/${"a".repeat(32)}/image?campaign_id=camp-1&generation=4`,
  };
  const file = new File(['{"format":0.3}'], "dungeon.dd2vtt", { type: "application/json" });
  const fetchMock = t.mock.method(globalThis, "fetch", async () => Response.json(previewDoc));

  const res = await previewUvtt(file);
  assert.equal(res.preview_id, "a".repeat(32));
  assert.equal(fetchMock.mock.callCount(), 1);
  const [url, init] = fetchMock.mock.calls[0].arguments as [string, RequestInit];
  assert.equal(url, "/api/scenes/uvtt/preview");
  assert.equal(init.method, "POST");
  assert.equal(init.body, file);
  const headers = new Headers(init.headers);
  assert.equal(headers.get("X-Laterna-Campaign-Id"), "camp-1");
  assert.equal(headers.get("X-Laterna-Campaign-Generation"), "4");
  assert.equal(headers.get("X-Laterna-CSRF"), "csrf-token");
  assert.equal(
    uvttPreviewImageUrl(res),
    `/api/scenes/uvtt/preview/${"a".repeat(32)}/image?campaign_id=camp-1&generation=4`,
  );

  const errMock = t.mock.method(globalThis, "fetch", async () =>
    Response.json({ detail: { message: "Число стен превышает лимит" } }, { status: 422 }),
  );
  await assert.rejects(previewUvtt(file), { message: "Число стен превышает лимит" });
  assert.equal(errMock.mock.callCount(), 1);
});

test("confirmUvttImport sends JSON body and clears context on 409 stale_context", async (t) => {
  const fetchOk = t.mock.method(globalThis, "fetch", async () =>
    Response.json({
      scene_id: "scene-1",
      name: "Сцена",
      folder_id: null,
      background_url: `/uploads/${"b".repeat(32)}.png`,
      width: 200,
      height: 120,
      grid_size: 20,
      walls_count: 2,
      lights_count: 1,
      idempotent_replay: false,
    }),
  );
  const confirmed = await confirmUvttImport({
    preview_id: "a".repeat(32),
    name: "Сцена",
    folder_id: null,
  });
  assert.equal(confirmed.scene_id, "scene-1");
  const [url, init] = fetchOk.mock.calls[0].arguments as [string, RequestInit];
  assert.equal(url, "/api/scenes/uvtt/confirm");
  assert.equal(init.method, "POST");
  assert.equal(
    init.body,
    JSON.stringify({ preview_id: "a".repeat(32), name: "Сцена", folder_id: null }),
  );

  t.mock.method(globalThis, "fetch", async () =>
    Response.json({ detail: "stale_context" }, { status: 409 }),
  );
  await assert.rejects(
    confirmUvttImport({ preview_id: "a".repeat(32), name: "Сцена", folder_id: null }),
    { message: "stale_context" },
  );
});

test("cancelUvttPreview issues DELETE only for valid 32-hex preview IDs", async (t) => {
  const fetchMock = t.mock.method(globalThis, "fetch", async () => Response.json({ ok: true }));
  await cancelUvttPreview("invalid-id");
  assert.equal(fetchMock.mock.callCount(), 0);
  await cancelUvttPreview("c".repeat(32));
  assert.equal(fetchMock.mock.callCount(), 1);
  const [url, init] = fetchMock.mock.calls[0].arguments as [string, RequestInit];
  assert.equal(url, `/api/scenes/uvtt/preview/${"c".repeat(32)}`);
  assert.equal(init.method, "DELETE");
});

test("uvttPreviewImageUrl rejects malformed preview_id values", () => {
  assert.throws(
    () =>
      uvttPreviewImageUrl({
        preview_id: "../etc/passwd",
        can_confirm: false,
        format_version: "0.3",
        width: 200,
        height: 120,
        grid_size: 20,
        lighting_ambient: null,
        counts: { walls: 0, doors: 0, lights: 0, enabled_lights: 0 },
        walls: [],
        lights: [],
        warnings: [],
        blocking_issues: [],
        loss_report: [],
        preview_image_url: "",
      }),
    /Некорректный идентификатор превью UVTT/,
  );
});
