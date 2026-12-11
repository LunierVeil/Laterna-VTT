import assert from "node:assert/strict";
import { after, beforeEach, describe, it } from "node:test";
import { registerHooks } from "node:module";

registerHooks({
  resolve(specifier, context, next) {
    try {
      return next(specifier, context);
    } catch (error) {
      if (specifier.startsWith(".") && !/\.[a-z]+$/i.test(specifier)) {
        return next(specifier + ".ts", context);
      }
      throw error;
    }
  },
});

const storage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
Object.defineProperty(globalThis, "localStorage", {
  configurable: true,
  value: { getItem: () => "on", setItem: () => {} },
});
after(() => {
  if (storage) Object.defineProperty(globalThis, "localStorage", storage);
  else delete (globalThis as any).localStorage;
});

const { useUi } = await import("../src/state/store.ts");
const initial = useUi.getState();
beforeEach(() => {
  useUi.setState(initial, true);
});

describe("PB-12B1 client revocation and projection purge", () => {
  it("replaces Character DTO completely on owner -> reader downgrade without merging private fields", () => {
    const state = useUi.getState();
    state.setCharacters([
      {
        id: "ch-1",
        owner_id: "u-1",
        name: "Hero",
        system: "dnd5e",
        source_format: null,
        access_tier: "owner",
        can_edit: true,
        data: { notes: "Private owner notes", info: { class: "Wizard" } },
      },
    ]);
    state.openCharacter("ch-1");
    assert.equal(useUi.getState().characters["ch-1"].data.notes, "Private owner notes");

    useUi.getState().putCharacter({
      id: "ch-1",
      owner_id: null,
      name: "Hero",
      system: "dnd5e",
      source_format: null,
      access_tier: "reader",
      can_edit: false,
      data: { info: { class: "Wizard" } },
    });

    const updated = useUi.getState().characters["ch-1"];
    assert.equal(updated.access_tier, "reader");
    assert.equal(updated.can_edit, false);
    assert.equal("notes" in updated.data, false);
  });

  it("drops character and closes open sheet on character_revoked / dropCharacter", () => {
    useUi.getState().setCharacters([
      { id: "ch-2", owner_id: null, name: "Temp", system: "mob", source_format: null, data: {} },
    ]);
    useUi.getState().openCharacter("ch-2");
    assert.equal(useUi.getState().openCharacterId, "ch-2");

    useUi.getState().dropCharacter("ch-2");
    assert.equal(useUi.getState().characters["ch-2"], undefined);
    assert.equal(useUi.getState().openCharacterId, null);
  });

  it("purges private projections immediately on security disconnect (1013)", () => {
    useUi.getState().setCharacters([
      { id: "ch-3", owner_id: "u-1", name: "Secret", system: "dnd5e", source_format: null, data: { notes: "X" } },
    ]);
    useUi.getState().openCharacter("ch-3");

    useUi.getState().purgePrivateProjections();
    assert.deepEqual(useUi.getState().characters, {});
    assert.equal(useUi.getState().openCharacterId, null);
    assert.equal(useUi.getState().selected, null);
  });

  it("closes openCharacterId when refreshed catalog omits a revoked character", () => {
    useUi.getState().setCharacters([
      { id: "ch-4", owner_id: "u-1", name: "Revoked", system: "dnd5e", source_format: null, data: {} },
    ]);
    useUi.getState().openCharacter("ch-4");

    useUi.getState().setCharacters([]);
    assert.equal(useUi.getState().openCharacterId, null);
  });
});
