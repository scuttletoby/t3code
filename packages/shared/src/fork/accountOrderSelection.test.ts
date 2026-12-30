import {
  DEFAULT_SERVER_SETTINGS,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  type ServerProvider,
  type ServerSettings,
} from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import { exhaustedUsageWindow, resolveNewThreadModelSelection } from "../usageLimits.ts";

const now = Date.parse("2026-09-03T12:00:00.000Z");
const fresh = "2026-09-03T11:50:00.000Z";
const resetsAt = "2026-09-03T14:00:00.000Z";
const model = "claude-opus-5-5";
const projectId = ProjectId.make("project-1");
const id = (value: string) => ProviderInstanceId.make(value);

function account(
  instanceId: string,
  usedPercent: number | null,
  overrides: Partial<ServerProvider> = {},
): ServerProvider {
  return {
    instanceId: id(instanceId),
    driver: ProviderDriverKind.make("claudeAgent"),
    enabled: true,
    installed: true,
    version: null,
    status: "ready",
    auth: { status: "authenticated" },
    checkedAt: fresh,
    models: [{ slug: model, name: "Opus 5.5", isCustom: false, capabilities: null }],
    slashCommands: [],
    skills: [],
    ...(usedPercent === null
      ? {}
      : {
          usageLimits: {
            checkedAt: fresh,
            credentialFingerprint: `fp-${instanceId}`,
            windows: [{ id: "weekly", kind: "weekly", label: "Weekly", usedPercent, resetsAt }],
          },
        }),
    ...overrides,
  } as ServerProvider;
}

const settingsWith = (patch: Partial<ServerSettings>): ServerSettings => ({
  ...DEFAULT_SERVER_SETTINGS,
  accountOrder: [id("work"), id("home"), id("spare")],
  providerInstances: Object.fromEntries(
    ["work", "home", "spare"].map((name) => [
      id(name),
      { driver: ProviderDriverKind.make("claudeAgent"), enabled: true, config: {} },
    ]),
  ),
  ...patch,
});

const resolve = (
  providers: readonly ServerProvider[],
  settings: ServerSettings | undefined,
  extra: {
    readonly explicit?: boolean;
    readonly now?: number;
    readonly fallback?: boolean;
    readonly settings?: unknown;
  } = {},
) => {
  const selection = { instanceId: id("work"), model };
  return resolveNewThreadModelSelection({
    defaultSelection: selection,
    ...(extra.explicit ? { explicitSelection: selection } : {}),
    fallbackSelection: extra.fallback ? { instanceId: id("codex"), model: "gpt-6" } : null,
    providers,
    now: extra.now ?? now,
    ...(settings ? { settings } : {}),
    projectId,
  });
};

const spentWork = account("work", 100);
const openHome = account("home", 40);
const openSpare = account("spare", 10);

const otherModelLimit = {
  id: "seven_day_fable",
  kind: "weekly",
  label: "Weekly · Fable",
  usedPercent: 100,
  resetsAt,
} as const;

describe("new thread drafts follow the account order", () => {
  it("skips only the Antigravity family whose week displays zero until its reset", () => {
    const weekly = {
      id: "gemini-weekly",
      label: "Weekly",
      kind: "weekly",
      usedPercent: 99.67,
      resetsAt,
    } as const;
    const provider = account("work", null, {
      driver: ProviderDriverKind.make("antigravity"),
      usageLimits: { checkedAt: fresh, windows: [weekly] },
    });
    expect(exhaustedUsageWindow(provider, now, "gemini-pro")?.resetsAt).toBe(resetsAt);
    expect(exhaustedUsageWindow(provider, now, "claude-opus")).toBeUndefined();
    expect(exhaustedUsageWindow(provider, Date.parse(resetsAt), "gemini-pro")).toBeUndefined();
  });

  it.each([
    ["the default pick is spent: first account with room", [spentWork, openHome], {}, "home"],
    ["an explicit pick is never moved", [spentWork, openHome], { explicit: true }, null],
    ["no settings: no order", [spentWork, openHome], { settings: undefined }, null],
    [
      "no order and failover off",
      [spentWork, openHome],
      { settings: settingsWith({ accountOrder: [], accountFailover: false }) },
      null,
    ],
    [
      "automatic failover (default) moves with two accounts and no hand-written order",
      [spentWork, openHome],
      { settings: settingsWith({ accountOrder: [] }) },
      "home",
    ],
    [
      "automatic failover skips noLimits (API key) accounts unless listed in accountOrder",
      [spentWork, account("home", null)],
      {
        settings: settingsWith({
          accountOrder: [],
          usagePacing: { [id("home")]: { reservePercent: 0, burnFirst: false, noLimits: true } },
        }),
      },
      null,
    ],
    [
      "automatic failover does nothing with only one account",
      [spentWork],
      { settings: settingsWith({ accountOrder: [] }) },
      null,
    ],
    [
      "the project's own empty order moves nothing",
      [spentWork, openHome],
      {
        settings: settingsWith({
          projectSettingsOverrides: { [projectId]: { accountOrder: [] } },
        } as Partial<ServerSettings>),
      },
      null,
    ],
    [
      "the project's own order wins over the server's",
      [spentWork, openHome, openSpare],
      {
        settings: settingsWith({
          projectSettingsOverrides: { [projectId]: { accountOrder: [id("spare"), id("home")] } },
        } as Partial<ServerSettings>),
      },
      "spare",
    ],
    ["the default pick has room", [account("work", 99), openHome], {}, null],
    [
      "the owner's reserve makes 90% spent",
      [account("work", 90), openHome],
      {
        settings: settingsWith({
          usagePacing: { [id("work")]: { reservePercent: 10, burnFirst: false, noLimits: false } },
        }),
      },
      "home",
    ],
    [
      "a stale reading of the default pick moves nothing",
      [
        account("work", 100, {
          usageLimits: { ...spentWork.usageLimits!, checkedAt: "2026-09-03T11:00:00.000Z" },
        }),
        openHome,
      ],
      {},
      null,
    ],
    [
      "a passed reset moves nothing",
      [spentWork, openHome],
      { now: Date.parse("2026-09-03T15:00:00Z") },
      null,
    ],
    [
      "another model's full allowance does not move the default pick",
      [
        account("work", 10, {
          usageLimits: {
            checkedAt: fresh,
            windows: [...openSpare.usageLimits!.windows, otherModelLimit],
          },
        }),
        openHome,
      ],
      {},
      null,
    ],
    [
      "an account reporting only another model's allowance has no known room",
      [
        spentWork,
        account("home", null, {
          usageLimits: { checkedAt: fresh, windows: [{ ...otherModelLimit, usedPercent: 0 }] },
        }),
        openSpare,
      ],
      {},
      "spare",
    ],
    ["a spent target is skipped", [spentWork, account("home", 100), openSpare], {}, "spare"],
    [
      "a target with no reading is skipped",
      [spentWork, account("home", null), openSpare],
      {},
      "spare",
    ],
    [
      "a target with no reading but marked noLimits has room",
      [spentWork, account("home", null)],
      {
        settings: settingsWith({
          usagePacing: { [id("home")]: { reservePercent: 0, burnFirst: false, noLimits: true } },
        }),
      },
      "home",
    ],
    [
      "the same login is skipped",
      [
        spentWork,
        account("home", 0, {
          usageLimits: { ...account("home", 0).usageLimits!, credentialFingerprint: "fp-work" },
        }),
        openSpare,
      ],
      {},
      "spare",
    ],
    [
      "a target that does not list the model is skipped",
      [spentWork, account("home", 0, { models: [] }), openSpare],
      {},
      "spare",
    ],
    [
      "a signed-out target is skipped",
      [spentWork, account("home", 0, { auth: { status: "unauthenticated" } }), openSpare],
      {},
      "spare",
    ],
    [
      "a target the project switches off is skipped",
      [spentWork, openHome, openSpare],
      {
        settings: settingsWith({
          projectSettingsOverrides: {
            [projectId]: { providerInstances: { [id("home")]: { enabled: false } } },
          },
        } as Partial<ServerSettings>),
      },
      "spare",
    ],
    [
      "another provider is no target",
      [spentWork, account("home", 0, { driver: ProviderDriverKind.make("codex") })],
      {},
      null,
    ],
  ] as const)("%s", (_name, providers, extra, expected) => {
    const settings = "settings" in extra ? extra.settings : settingsWith({});
    const result = resolve(providers, settings, extra);
    if (expected === null) {
      expect(result.fallback).toBeNull();
      expect(result.selection?.instanceId).toBe(id("work"));
    } else {
      expect(result.selection).toEqual({ instanceId: id(expected), model });
      expect(result.fallback).toEqual({ provider: providers[0], resetsAt });
    }
  });

  it("every account spent: upstream's own fallback still runs", () => {
    const codex = account("codex", 0, {
      driver: ProviderDriverKind.make("codex"),
      models: [{ slug: "gpt-6", name: "GPT-6", isCustom: false, capabilities: null }],
    });
    const result = resolve([spentWork, account("home", 100), codex], settingsWith({}), {
      fallback: true,
    });
    expect(result.selection).toEqual({ instanceId: id("codex"), model: "gpt-6" });
  });
});
