/**
 * Fork (model policy, issue 876): an orchestrator runs with an effort written in its own thread
 * settings, never the provider's default. Is a thread whose model has an effort control and names
 * no effort reported, and is every other thread (an effort named, no control, a model this machine
 * does not list) left alone?
 */
import { ProviderInstanceId } from "@t3tools/contracts";
import { describe, expect, it } from "@effect/vitest";

import { OPTION_CASE_PROVIDERS } from "./modelPolicyOptions.testkit.ts";
import { orchestratorEffortProblem } from "./orchestratorEffort.ts";

const KIRO = ProviderInstanceId.make("kiro");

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

  it("reports a thread whose only option is no effort", () => {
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
});
