import { describe, expect, it, vi } from "vite-plus/test";

import { CALM_HOME_ENABLED_KEY, createCalmHomeStore } from "./calmHomeStore";

function memoryBackend(initial: Record<string, string> = {}) {
  const values = new Map(Object.entries(initial));
  return {
    values,
    getItemSync: (key: string) => values.get(key) ?? null,
    setItemSync: (key: string, value: string) => void values.set(key, value),
  };
}

describe("calm home store", () => {
  it("reads a device that never set the switch as off", () => {
    const store = createCalmHomeStore(() => memoryBackend());
    expect(store.get(CALM_HOME_ENABLED_KEY)).toBe(false);
  });

  it("reads a bad or half-written value as off", () => {
    const store = createCalmHomeStore(() => memoryBackend({ [CALM_HOME_ENABLED_KEY]: "tr" }));
    expect(store.get(CALM_HOME_ENABLED_KEY)).toBe(false);
  });

  it("reads an unreadable store as off", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const store = createCalmHomeStore(() => {
      throw new Error("native module missing");
    });
    expect(store.get(CALM_HOME_ENABLED_KEY)).toBe(false);
    warn.mockRestore();
  });

  it("saves the switch and tells listeners", () => {
    const backend = memoryBackend();
    const store = createCalmHomeStore(() => backend);
    const listener = vi.fn();
    store.subscribe(listener);
    store.set(CALM_HOME_ENABLED_KEY, true);
    expect(backend.values.get(CALM_HOME_ENABLED_KEY)).toBe("true");
    expect(store.get(CALM_HOME_ENABLED_KEY)).toBe(true);
    expect(listener).toHaveBeenCalledTimes(1);
  });

  it("keeps the stored value when a save fails", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const backend = memoryBackend({ [CALM_HOME_ENABLED_KEY]: "false" });
    const store = createCalmHomeStore(() => ({
      getItemSync: backend.getItemSync,
      setItemSync: () => {
        throw new Error("disk full");
      },
    }));
    store.set(CALM_HOME_ENABLED_KEY, true);
    expect(store.get(CALM_HOME_ENABLED_KEY)).toBe(false);
    warn.mockRestore();
  });
});
