// Fork (usage limits display settings, fork issue 2748): pure logic tests for Settings > Fork
// `hiddenUsageWindows` and `usagePlanLabels` helpers.
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProvider } from "@t3tools/contracts/server";
import { describe, expect, it } from "vite-plus/test";

import {
  addHiddenUsageWindowPattern,
  discoverUsageWindows,
  isDiscoveredWindowHidden,
  planLabelPatchForChange,
  removeHiddenUsageWindowPattern,
  toggleHiddenUsageWindow,
  usagePlanLabelRows,
} from "./usageLimitsSettings.logic";

const makeProvider = (input: {
  readonly id: string;
  readonly driver: "antigravity" | "claudeAgent" | "codex";
  readonly displayName: string;
  readonly plan?: string;
  readonly windows?: NonNullable<ServerProvider["usageLimits"]>["windows"];
}): ServerProvider => ({
  instanceId: ProviderInstanceId.make(input.id),
  driver: ProviderDriverKind.make(input.driver),
  displayName: input.displayName,
  enabled: true,
  installed: true,
  version: "1.0.0",
  status: "ready",
  auth: {
    status: "authenticated",
    ...(input.plan ? { label: input.plan } : {}),
  },
  checkedAt: "2026-12-25T12:00:00Z",
  models: [],
  slashCommands: [],
  skills: [],
  ...(input.windows
    ? { usageLimits: { checkedAt: "2026-12-25T12:00:00Z", windows: input.windows } }
    : {}),
});

describe("usageLimitsSettings.logic", () => {
  it("discovers reported windows, formats 300-min Session as 5-hour, and toggles them cleanly", () => {
    const providers = [
      makeProvider({
        id: "ag-1",
        driver: "antigravity",
        displayName: "Antigravity 1",
        plan: "Google account",
        windows: [
          {
            id: "gemini-5h",
            kind: "session",
            label: "Gemini · Session",
            usedPercent: 10,
            windowDurationMins: 300,
          },
          {
            id: "3p-5h",
            kind: "session",
            label: "Claude & GPT (shared) · 5-hour",
            usedPercent: 20,
            windowDurationMins: 300,
          },
        ],
      }),
    ];

    const discovered = discoverUsageWindows(providers);
    expect(discovered.map((w) => `${w.key} => ${w.displayLabel}`)).toEqual([
      "antigravity:3p-5h => Claude & GPT (shared) · 5-hour",
      "antigravity:gemini-5h => Gemini · 5-hour",
    ]);

    const hiddenByPrefix = ["Claude & GPT (shared)"];
    expect(isDiscoveredWindowHidden(discovered[0]!, hiddenByPrefix)).toBe(true);
    expect(isDiscoveredWindowHidden(discovered[1]!, hiddenByPrefix)).toBe(false);

    const afterHide = toggleHiddenUsageWindow([], discovered[0]!, true);
    expect(afterHide).toEqual(["antigravity:3p-5h"]);
    const afterUnhide = toggleHiddenUsageWindow(hiddenByPrefix, discovered[0]!, false);
    expect(afterUnhide).toEqual([]);
  });

  it("validates custom hidden usage window patterns and removes them case-insensitively", () => {
    expect(addHiddenUsageWindowPattern([], "   ")).toEqual({
      ok: false,
      error: "Enter a window name, id, or bucket prefix.",
    });
    const added = addHiddenUsageWindowPattern([], "  Claude & GPT (shared)  ");
    expect(added).toEqual({ ok: true, next: ["Claude & GPT (shared)"] });
    if (added.ok) {
      expect(addHiddenUsageWindowPattern(added.next, "claude & gpt (shared)")).toEqual({
        ok: false,
        error: '"claude & gpt (shared)" is already hidden.',
      });
      expect(removeHiddenUsageWindowPattern(added.next, "CLAUDE & GPT (SHARED)")).toEqual([]);
    }
  });

  it("builds plan label rows, ignores Antigravity Google account auth label, and builds patches", () => {
    const providers = [
      makeProvider({
        id: "ag-1",
        driver: "antigravity",
        displayName: "Antigravity 1",
        plan: "Google account",
      }),
      makeProvider({
        id: "codex-1",
        driver: "codex",
        displayName: "Codex 1",
        plan: "ChatGPT Plus Subscription",
      }),
    ];
    const rows = usagePlanLabelRows(providers, {
      [ProviderInstanceId.make("ag-1")]: "Pro",
      [ProviderInstanceId.make("orphan-1")]: "Max",
    });
    expect(
      rows.map((r) => ({ id: r.instanceId, detected: r.detectedPlan, override: r.override })),
    ).toEqual([
      { id: "ag-1", detected: undefined, override: "Pro" },
      { id: "codex-1", detected: "ChatGPT Plus Subscription", override: "" },
      { id: "orphan-1", detected: undefined, override: "Max" },
    ]);

    expect(planLabelPatchForChange(ProviderInstanceId.make("ag-1"), "  Ultra  ")).toEqual({
      "ag-1": "Ultra",
    });
    expect(planLabelPatchForChange(ProviderInstanceId.make("ag-1"), "   ")).toEqual({
      "ag-1": null,
    });
  });
});
