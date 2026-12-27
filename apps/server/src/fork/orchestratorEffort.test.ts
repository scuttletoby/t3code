/**
 * Fork (model policy, issue 876): an orchestrator runs with an effort written in its own thread
 * settings, never the provider's default. Is a thread whose model has an effort control and names
 * no effort reported, and is every other thread (an effort named, no control, a model this machine
 * does not list) left alone?
 */
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProvider } from "@t3tools/contracts/server";
import { describe, expect, it } from "@effect/vitest";

import { OPTION_CASE_PROVIDERS } from "./modelPolicyOptions.testkit.ts";
import { orchestratorEffortProblem } from "./orchestratorEffort.ts";

const KIRO = ProviderInstanceId.make("kiro");
const CLAUDE = ProviderInstanceId.make("claudeAgent");
const OPENCODE = ProviderInstanceId.make("opencode");

const select = (id: string, choices: ReadonlyArray<string>, currentValue: string) => ({
  id,
  label: id,
  type: "select" as const,
  options: choices.map((choice) => ({ id: choice, label: choice })),
  currentValue,
});

const listed = (
  instanceId: ProviderInstanceId,
  models: ReadonlyArray<{ readonly slug: string; readonly descriptors: ReadonlyArray<unknown> }>,
): ServerProvider =>
  ({
    instanceId,
    driver: ProviderDriverKind.make(instanceId),
    enabled: true,
    installed: true,
    version: "test",
    status: "ready",
    auth: { status: "authenticated" },
    checkedAt: "2026-11-29T12:00:00.000Z",
    models: models.map(({ slug, descriptors }) => ({
      slug,
      name: slug,
      isCustom: false,
      capabilities: { optionDescriptors: [...descriptors] },
    })),
    slashCommands: [],
    skills: [],
  }) as unknown as ServerProvider;

/**
 * Catalogs as the drivers build them: a Claude model whose manifest turns ultracode on by default
 * (ClaudeModelCatalog.ts `withUltracodeToggle`), a Claude model outside its catalog with the
 * `default` choice that sends no effort, and an OpenCode model whose `variant` offers no variant.
 */
const DRIVER_PROVIDERS: ReadonlyArray<ServerProvider> = [
  listed(CLAUDE, [
    {
      slug: "claude-ultra",
      descriptors: [
        select("effort", ["medium", "high", "xhigh"], "xhigh"),
        { id: "ultracode", label: "Ultracode", type: "boolean", currentValue: true },
      ],
    },
    {
      slug: "claude-outside",
      descriptors: [select("effort", ["default", "low", "high"], "default")],
    },
  ]),
  listed(OPENCODE, [
    {
      slug: "oc-model",
      descriptors: [select("variant", ["t3:default", "low", "high"], "t3:default")],
    },
  ]),
];

describe("orchestratorEffortProblem", () => {
  it("reports a thread whose model has an effort control and names no effort", () => {
    const problem = orchestratorEffortProblem(OPTION_CASE_PROVIDERS, {
      instanceId: KIRO,
      model: "kiro-model",
    });
    expect(problem).toContain("no effort set");
    expect(problem).toContain("kiro-model");
    expect(problem).toContain("model picker");
    expect(
      orchestratorEffortProblem(OPTION_CASE_PROVIDERS, {
        instanceId: KIRO,
        model: "kiro-model",
        options: [],
      }),
    ).toBe(problem);
  });

  it("reports a thread whose only option is one the policy does not read as an effort", () => {
    expect(
      orchestratorEffortProblem(OPTION_CASE_PROVIDERS, {
        instanceId: KIRO,
        model: "kiro-model",
        options: [{ id: "temperature", value: "high" }],
      }),
    ).toContain("no effort set");
  });

  it("leaves a thread that names an effort alone", () => {
    expect(
      orchestratorEffortProblem(OPTION_CASE_PROVIDERS, {
        instanceId: KIRO,
        model: "kiro-model",
        options: [{ id: "reasoningEffort", value: "high" }],
      }),
    ).toBeNull();
  });

  it("leaves a model with no effort control, or one this machine does not list, alone", () => {
    expect(
      orchestratorEffortProblem(OPTION_CASE_PROVIDERS, { instanceId: KIRO, model: "other-model" }),
    ).toBeNull();
    expect(
      orchestratorEffortProblem(OPTION_CASE_PROVIDERS, {
        instanceId: ProviderInstanceId.make("gone"),
        model: "kiro-model",
      }),
    ).toBeNull();
    expect(orchestratorEffortProblem([], { instanceId: KIRO, model: "kiro-model" })).toBeNull();
  });

  it("reports a model's ultracode default with no options, not an explicit ultracode", () => {
    const ultra = (options?: ReadonlyArray<{ id: string; value: string | boolean }>) =>
      orchestratorEffortProblem(DRIVER_PROVIDERS, {
        instanceId: CLAUDE,
        model: "claude-ultra",
        ...(options === undefined ? {} : { options }),
      });
    // The catalog's default is no effort the thread names: it could change under the thread.
    expect(ultra()).toContain("no effort set");
    expect(ultra([])).toContain("no effort set");
    expect(ultra([{ id: "ultracode", value: false }])).toContain("no effort set");
    expect(ultra([{ id: "ultracode", value: true }])).toBeNull();
    expect(ultra([{ id: "effort", value: "high" }])).toBeNull();
  });

  it("reports a driver's own no-effort choice: Claude's default, OpenCode's no variant", () => {
    const claude = (value: string) =>
      orchestratorEffortProblem(DRIVER_PROVIDERS, {
        instanceId: CLAUDE,
        model: "claude-outside",
        options: [{ id: "effort", value }],
      });
    expect(claude("default")).toContain("no effort set");
    expect(claude("high")).toBeNull();
    const openCode = (options?: ReadonlyArray<{ id: string; value: string }>) =>
      orchestratorEffortProblem(DRIVER_PROVIDERS, {
        instanceId: OPENCODE,
        model: "oc-model",
        ...(options === undefined ? {} : { options }),
      });
    // OpenCode reads its effort from `variant`, which no catalog marks as a reasoning control.
    expect(openCode()).toContain("no effort set");
    expect(openCode([{ id: "variant", value: "t3:default" }])).toContain("no effort set");
    expect(openCode([{ id: "variant", value: "high" }])).toBeNull();
  });

  it("leaves a model whose effort control offers only the no-effort choice alone", () => {
    const onlyDefault = [
      listed(OPENCODE, [
        { slug: "oc-plain", descriptors: [select("variant", ["t3:default"], "t3:default")] },
      ]),
    ];
    expect(
      orchestratorEffortProblem(onlyDefault, { instanceId: OPENCODE, model: "oc-plain" }),
    ).toBeNull();
  });
});
