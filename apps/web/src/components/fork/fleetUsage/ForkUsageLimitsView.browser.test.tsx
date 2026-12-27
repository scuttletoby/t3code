// Fork (usage limits redesign, fork issue 2748): browser tests covering 1-plan, 2-plan, 8-plan,
// and 32-plan cards, 4-color pace pill + Pace popover, silent slice hover + rail spotlight,
// [+N] more expand/collapse + overflow preview, and hover-bridge Upcoming resets popover.
import { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProviderUsageWindow } from "@t3tools/contracts/providerUsageLimits";
import { type ServerProvider } from "@t3tools/contracts/server";
import type { LimitPresentations } from "@t3tools/shared/usageLimits";
import { describe, expect, it } from "vite-plus/test";
import { userEvent } from "vite-plus/test/browser";

import "~/index.css";
import { render } from "../../../../test/render";
import { ForkUsageLimitsView } from "./ForkUsageLimitsView";

const NOW = Date.parse("2026-12-25T23:00:00Z");
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const ENV_ID = EnvironmentId.make("env-1");

function makeProvider(input: {
  readonly id: string;
  readonly driver: "claudeAgent" | "codex" | "antigravity";
  readonly displayName: string;
  readonly email: string;
  readonly plan?: string;
  readonly windows: readonly ServerProviderUsageWindow[];
  readonly credits?: number;
}): ServerProvider {
  return {
    instanceId: ProviderInstanceId.make(input.id),
    driver: ProviderDriverKind.make(input.driver),
    displayName: input.displayName,
    enabled: true,
    installed: true,
    version: "1.0.0",
    status: "ready",
    auth: {
      status: "authenticated",
      email: input.email,
      ...(input.plan ? { label: input.plan } : {}),
    },
    checkedAt: new Date(NOW).toISOString(),
    models: [],
    slashCommands: [],
    skills: [],
    usageLimits: {
      checkedAt: new Date(NOW).toISOString(),
      windows: [...input.windows],
      ...(input.credits
        ? { resetCredits: { availableCount: input.credits, nextCreditId: "credit-1" } }
        : {}),
    },
  };
}

function presentationsOf(providers: readonly ServerProvider[]): LimitPresentations {
  return new Map([
    [
      ENV_ID,
      {
        entry: { target: { label: "Primary" } },
        serverConfig: { providers: [...providers] },
      },
    ],
  ]);
}

describe("ForkUsageLimitsView (1, 2, 8, and 32 plans)", () => {
  it("renders a 1-plan card without a shorthand rail, with static reset pill and Pace popover", async () => {
    const presentations = presentationsOf([
      makeProvider({
        id: "claude-1",
        driver: "claudeAgent",
        displayName: "Account 1",
        email: "a1@example.com",
        plan: "Max",
        windows: [
          {
            id: "seven_day",
            kind: "weekly",
            label: "Weekly",
            usedPercent: 100,
            resetsAt: new Date(NOW + 7 * HOUR + 53 * MINUTE).toISOString(),
            windowDurationMins: 7 * 24 * 60,
          },
          {
            id: "seven_day_fable",
            kind: "weekly",
            label: "Fable",
            usedPercent: 20,
            windowDurationMins: 7 * 24 * 60,
          },
        ],
      }),
    ]);

    await using screen = await render(
      <ForkUsageLimitsView
        presentations={presentations}
        now={NOW}
        settingsOverride={{
          timestampFormat: "24-hour",
          hiddenUsageWindows: ["Fable"],
          usagePlanLabels: {},
          timeZone: "UTC",
        }}
      />,
    );

    // Fable is hidden by setting; only Weekly card remains.
    expect(document.querySelectorAll("[data-testid=fork-usage-window-card]")).toHaveLength(1);
    await expect.element(screen.getByText("Weekly")).toBeVisible();
    expect(screen.getByText("Fable").query()).toBeNull();
    // Single-account card omits the shorthand rail and renders a static reset pill.
    expect(document.querySelector("[data-testid=fork-shorthand-rail]")).toBeNull();
    const resetPill = document.querySelector("[data-testid=fork-reset-pill]");
    expect(resetPill?.tagName).toBe("SPAN");
    expect(resetPill?.textContent).toContain("7h 53m");

    // Pace pill is hot (0% left) and opens the 3-row Pace popover on hover (stays open on hover bridge).
    const pacePill = screen.getByTestId("fork-pace-pill");
    expect(pacePill.element().getAttribute("data-pace-level")).toBe("hot");
    await userEvent.hover(pacePill);
    const pacePopover = screen.getByTestId("fork-pace-popover");
    await expect.element(pacePopover).toBeVisible();
    await userEvent.hover(pacePopover);
    await expect.element(pacePopover).toBeVisible();
    await expect.element(screen.getByText("Depleted")).toBeVisible();
    await expect.element(screen.getByText("Remaining")).toBeVisible();
    await expect.element(screen.getByText("Window left")).toBeVisible();
  });

  it("renders a 2-plan card with silent bar slice hover, shorthand rail spotlight, resets popover, and ResetCredits", async () => {
    const presentations = presentationsOf([
      makeProvider({
        id: "ag-1",
        driver: "antigravity",
        displayName: "Antigravity 1",
        email: "ag1@example.com",
        plan: "Google account",
        credits: 2,
        windows: [
          {
            id: "gemini-weekly",
            kind: "weekly",
            label: "Gemini · Weekly",
            usedPercent: 8,
            resetsAt: new Date(NOW + 50 * HOUR).toISOString(),
            windowDurationMins: 7 * 24 * 60,
          },
        ],
      }),
      makeProvider({
        id: "ag-2",
        driver: "antigravity",
        displayName: "Antigravity 2",
        email: "ag2@example.com",
        plan: "Google account",
        windows: [
          {
            id: "gemini-weekly",
            kind: "weekly",
            label: "Gemini · Weekly",
            usedPercent: 78,
            resetsAt: new Date(NOW + 53 * HOUR).toISOString(),
            windowDurationMins: 7 * 24 * 60,
          },
        ],
      }),
    ]);

    await using screen = await render(
      <ForkUsageLimitsView
        presentations={presentations}
        now={NOW}
        settingsOverride={{
          timestampFormat: "24-hour",
          hiddenUsageWindows: [],
          usagePlanLabels: {},
          timeZone: "UTC",
        }}
      />,
    );

    // Redundant "Gemini · " prefix stripped since all visible windows share it.
    await expect.element(screen.getByText("Weekly")).toBeVisible();
    const slices = document.querySelectorAll("[data-testid=fork-usage-slice]");
    const tags = document.querySelectorAll("[data-testid=fork-rail-tag]");
    expect(slices).toHaveLength(2);
    expect(tags).toHaveLength(2);
    expect(document.querySelector("[data-testid=fork-rail-more]")).toBeNull();

    // Silent bar slice hover highlights the slice and spotlights matching rail tag with NO bar popup.
    await userEvent.hover(slices[0]!);
    expect(slices[0]!.getAttribute("data-lit")).toBe("true");
    expect(tags[0]!.getAttribute("data-lit")).toBe("true");
    expect(tags[1]!.getAttribute("data-lit")).toBeNull();
    expect(document.querySelector("[data-testid=fork-resets-popover]")).toBeNull();

    // Reset pill has +1 badge (50h vs 53h) and opens Upcoming resets popover with NO empty Plan column.
    const resetPill = screen.getByTestId("fork-reset-pill");
    expect(resetPill.element().textContent).toContain("+1");
    await userEvent.hover(resetPill);
    const popover = screen.getByTestId("fork-resets-popover");
    await expect.element(popover).toBeVisible();
    expect(popover.element().querySelectorAll('td[data-col="plan"]')).toHaveLength(0);
    await expect.element(screen.getByText("Antigravity 1").first()).toBeVisible();

    // ResetCredits UI is preserved under the provider section.
    await expect.element(screen.getByTestId("fork-combined-reset-credits")).toBeVisible();
  });

  it("renders an 8-plan card in an 8-column grid with no overflow button and rolling 24h divider", async () => {
    const offsetsHours = [0.7, 1.8, 4.2, 11.7, 26, 38, 80, 126];
    const providers = offsetsHours.map((hrs, idx) =>
      makeProvider({
        id: `work-${idx + 1}`,
        driver: "codex",
        displayName: `Work ${idx + 1}`,
        email: `w${idx + 1}@example.com`,
        plan: idx < 4 ? "ChatGPT Pro 100 Subscription" : "ChatGPT Plus Subscription",
        windows: [
          {
            id: "secondary",
            kind: "weekly",
            label: "Weekly",
            usedPercent: idx >= 6 ? 100 : 40 + idx * 5,
            resetsAt: new Date(NOW + hrs * HOUR).toISOString(),
            windowDurationMins: 7 * 24 * 60,
          },
        ],
      }),
    );

    await using screen = await render(
      <ForkUsageLimitsView
        presentations={presentationsOf(providers)}
        now={NOW}
        settingsOverride={{
          timestampFormat: "24-hour",
          hiddenUsageWindows: [],
          usagePlanLabels: {},
          timeZone: "UTC",
        }}
      />,
    );

    const rail = document.querySelector("[data-testid=fork-shorthand-rail]");
    expect(rail?.getAttribute("data-grid")).toBe("true");
    expect(document.querySelectorAll("[data-testid=fork-rail-tag]")).toHaveLength(8);
    expect(document.querySelector("[data-testid=fork-rail-more]")).toBeNull();

    // Hover reset pill (+7) to verify rolling 24h divider and Plan column.
    const resetPill = screen.getByTestId("fork-reset-pill");
    expect(resetPill.element().textContent).toContain("+7");
    await userEvent.hover(resetPill);
    const popover = screen.getByTestId("fork-resets-popover");
    await expect.element(popover).toBeVisible();
    expect(popover.element().querySelectorAll('tr[data-day-break="true"]')).toHaveLength(1);
    expect(popover.element().querySelectorAll('tr[data-urgency="soon"]')).toHaveLength(4);
    expect(popover.element().querySelectorAll('td[data-col="plan"]').length).toBe(8);
  });

  it("renders a 32-plan dense card with [+25] more expand/collapse, overflow slice preview, and scrollable popover", async () => {
    const providers = Array.from({ length: 32 }, (_, idx) => {
      const n = idx + 1;
      return makeProvider({
        id: `plan-${n}`,
        driver: "claudeAgent",
        displayName: `Plan ${n}`,
        email: `plan${n}@example.com`,
        plan: n <= 12 ? "Max 20x" : n <= 24 ? "Max 5x" : "Pro",
        windows: [
          {
            id: "seven_day",
            kind: "weekly",
            label: "Weekly",
            usedPercent: n <= 18 ? 10 + n * 2 : 100,
            resetsAt: new Date(NOW + (2 + idx * 3) * HOUR).toISOString(),
            windowDurationMins: 7 * 24 * 60,
          },
        ],
      });
    });

    await using screen = await render(
      <ForkUsageLimitsView
        presentations={presentationsOf(providers)}
        now={NOW}
        settingsOverride={{
          timestampFormat: "24-hour",
          hiddenUsageWindows: [],
          usagePlanLabels: {},
          timeZone: "UTC",
        }}
      />,
    );

    // >= 12 active slices => dense bar.
    const bar = document.querySelector("[data-testid=fork-usage-bar]");
    expect(bar?.getAttribute("data-dense")).toBe("true");
    expect(document.querySelectorAll("[data-testid=fork-usage-slice]")).toHaveLength(18);

    // Collapsed 8-column grid shows 7 visible tags + [+25] more button.
    const rail = document.querySelector("[data-testid=fork-shorthand-rail]")!;
    expect(rail.getAttribute("data-grid")).toBe("true");
    expect(rail.getAttribute("data-expanded")).toBe("false");
    const moreBtn = screen.getByTestId("fork-rail-more");
    expect(moreBtn.element().textContent).toContain("+25");
    expect(moreBtn.element().textContent).toContain("more");

    // Hovering an overflow slice (#10, index 9) live-previews its [SH] XX% inside column 8!
    const slices = document.querySelectorAll("[data-testid=fork-usage-slice]");
    const overflowSlice = slices[9]!;
    const overflowShorthand = overflowSlice.getAttribute("data-shorthand")!;
    await userEvent.hover(overflowSlice);
    expect(moreBtn.element().getAttribute("data-lit")).toBe("true");
    expect(moreBtn.element().textContent).toContain(overflowShorthand);

    // Clicking [+25] more expands inline in the same 8-column grid with 0.0px horizontal shift.
    const railTags = document.querySelectorAll("[data-testid=fork-rail-tag]");
    const tag1LeftBefore = railTags[0]!.getBoundingClientRect().left;
    const tag7LeftBefore = railTags[6]!.getBoundingClientRect().left;
    await userEvent.click(moreBtn);
    expect(rail.getAttribute("data-expanded")).toBe("true");
    expect(moreBtn.element().textContent).toBe("Show less");
    expect(Math.abs(railTags[0]!.getBoundingClientRect().left - tag1LeftBefore)).toBeLessThan(0.5);
    expect(Math.abs(railTags[6]!.getBoundingClientRect().left - tag7LeftBefore)).toBeLessThan(0.5);

    // Clicking "Show less" collapses back to [+25] more.
    await userEvent.click(moreBtn);
    expect(rail.getAttribute("data-expanded")).toBe("false");
    expect(moreBtn.element().textContent).toContain("+25");

    // Hovering reset pill (+31) opens scrollable Upcoming resets (32) popover and stays open on hover bridge.
    const resetPill = screen.getByTestId("fork-reset-pill");
    expect(resetPill.element().textContent).toContain("+31");
    await userEvent.hover(resetPill);
    const popover = screen.getByTestId("fork-resets-popover");
    await expect.element(popover).toBeVisible();
    await userEvent.hover(popover);
    await expect.element(popover).toBeVisible();
    await expect.element(screen.getByText("Upcoming resets (32)")).toBeVisible();
    expect(popover.element().querySelector('[data-fork-ul="pop-scroll"]')).not.toBeNull();
  });

  it("draws the share the weekly limit blocks as one striped block at the right end, and says why", async () => {
    const capped = (id: string, weeklyUsed: number, cost?: number) =>
      makeProvider({
        id,
        driver: "antigravity",
        displayName: id,
        email: `${id}@example.com`,
        windows: [
          {
            id: "gemini-5h",
            kind: "session",
            label: "Session",
            usedPercent: 0,
            resetsAt: new Date(NOW + 5 * HOUR).toISOString(),
            windowDurationMins: 300,
            ...(cost === undefined ? {} : { weeklyCostPercent: cost }),
          },
          {
            id: "gemini-weekly",
            kind: "weekly",
            label: "Weekly",
            usedPercent: weeklyUsed,
            resetsAt: new Date(NOW + 90 * HOUR).toISOString(),
            windowDurationMins: 7 * 24 * 60,
          },
        ],
      });
    const view = (providers: readonly ServerProvider[]) => (
      <ForkUsageLimitsView
        presentations={presentationsOf(providers)}
        now={NOW}
        settingsOverride={{ showUsed: false, timestampFormat: "24-hour", timeZone: "UTC" }}
      />
    );
    await using screen = await render(view([capped("plan-1", 97, 25), capped("plan-2", 87, 25)]));

    const bar = document.querySelector("[data-testid=fork-usage-bar]")!.getBoundingClientRect();
    const blocked = document
      .querySelector("[data-testid=fork-usage-blocked]")!
      .getBoundingClientRect();
    expect(Math.abs(blocked.right - bar.right)).toBeLessThan(1);
    expect(blocked.width / bar.width).toBeCloseTo(0.68, 1);
    await expect.element(screen.getByText("68% blocked by the weekly limit")).toBeVisible();

    const slice = document.querySelector("[data-testid=fork-usage-slice]")!;
    await userEvent.hover(slice);
    expect(slice.getAttribute("data-lit")).toBe("true");
    for (const part of ["slice", "blocked", "blocked-legend"]) {
      expect(
        document
          .querySelector(`[data-fork-ul="${part}"]`)!
          .matches("button, [tabindex], [aria-haspopup]"),
      ).toBe(false);
    }

    await screen.rerender(view([capped("plan-1", 97), capped("plan-2", 87)]));
    expect(document.querySelector("[data-testid=fork-usage-blocked]")).toBeNull();
    expect(document.querySelector("[data-testid=fork-blocked-legend]")).toBeNull();
  });
});
