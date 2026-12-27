import { ClientSettingsSchema, DEFAULT_CLIENT_SETTINGS } from "@t3tools/contracts/settings";
import { afterEach, beforeEach, expect, it, vi } from "vite-plus/test";

import {
  __resetClientSettingsPersistenceForTests,
  ensureClientSettingsHydrated,
  getClientSettings,
  persistClientSettingsPatch,
} from "~/hooks/useSettings";
import { FOLLOW_UP_RESET_KEY } from "./followUpDefaultReset";

const SETTINGS_KEY = "t3code:client-settings:v1";
const store = new Map<string, string>();
let refusesSettings = false;

const save = (fields: object) =>
  store.set(SETTINGS_KEY, JSON.stringify({ ...DEFAULT_CLIENT_SETTINGS, ...fields }));
const saved = () => JSON.parse(store.get(SETTINGS_KEY) ?? "{}").followUpBehavior;
const marker = () => store.get(FOLLOW_UP_RESET_KEY);

/** One start of the app, until the reset has settled. */
async function start() {
  __resetClientSettingsPersistenceForTests();
  await ensureClientSettingsHydrated().catch(() => undefined);
  for (let turn = 0; turn < 20; turn++) await Promise.resolve();
}

beforeEach(() => {
  store.clear();
  refusesSettings = false;
  save({ followUpBehavior: "queue" });
  vi.stubGlobal("window", {
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    localStorage: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => {
        if (refusesSettings && key === SETTINGS_KEY) throw new Error("full");
        store.set(key, value);
      },
    },
  });
  vi.spyOn(console, "error").mockImplementation(() => undefined);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("switches an old saved Queue to Steer once, and never undoes a later pick", async () => {
  await start();
  expect([saved(), getClientSettings().followUpBehavior]).toEqual(["steer", "steer"]);

  await persistClientSettingsPatch({ followUpBehavior: "queue" });
  await start();
  expect(saved()).toBe("queue");

  // An older client rewrites the whole settings object; the marker is not in it.
  expect(Object.keys(ClientSettingsSchema.fields)).not.toContain(FOLLOW_UP_RESET_KEY);
  save({ followUpBehavior: "queue", timestampFormat: "12-hour" });
  await start();
  expect(saved()).toBe("queue");
});

it("repeats a reset that stopped half-way, but not over a pick made in between", async () => {
  refusesSettings = true;
  await start();
  expect([saved(), marker()]).toEqual(["queue", "started"]);

  refusesSettings = false;
  await start();
  expect([saved(), marker()]).toEqual(["steer", "done"]);

  save({ followUpBehavior: "queue" });
  store.set(FOLLOW_UP_RESET_KEY, "started");
  __resetClientSettingsPersistenceForTests();
  await persistClientSettingsPatch({ followUpBehavior: "queue" });
  await start();
  expect(saved()).toBe("queue");
});

it("only writes the marker on a new install and changes nothing it cannot read", async () => {
  store.clear();
  await start();
  expect([...store]).toEqual([[FOLLOW_UP_RESET_KEY, "done"]]);

  store.clear();
  store.set(SETTINGS_KEY, '{"followUpBehavior":"queue","wordWrap":"invalid"}');
  const before = [...store];
  await start();
  expect([...store]).toEqual(before);
});
