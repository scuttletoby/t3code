/**
 * Fork (handoff HO6): the model policy decides a handoff's new session model. The state cases: the
 * policy off, or a settings file from before it, changes nothing; a model inside the rows is kept
 * as given; a policy that cannot be read never picks a model.
 */
import { assert, describe, it } from "@effect/vitest";
import {
  type ModelPolicy,
  type ModelPolicyRow,
  type ModelSelection,
  ProviderDriverKind,
  ProviderInstanceId,
  type ServerProvider,
} from "@t3tools/contracts";

import { handoffModelPlan } from "./handoffModel.ts";

const CLAUDE = ProviderDriverKind.make("claudeAgent");
const CODEX = ProviderDriverKind.make("codex");
const MAIN = ProviderInstanceId.make("claude_main");
const OPUS = "claude-opus-5-5";
const FABLE = "claude-fable-5-2";
const SONNET = "claude-sonnet-5-5";

const provider = (
  instanceId: ProviderInstanceId,
  models: ReadonlyArray<string>,
  driver = CLAUDE,
): ServerProvider => ({
  instanceId,
  driver,
  enabled: true,
  installed: true,
  version: "1.0.0",
  status: "ready",
  auth: { status: "authenticated" },
  checkedAt: "2026-11-29T12:00:00.000Z",
  models: models.map((slug) => ({
    slug,
    name: slug,
    isCustom: false,
    capabilities: null,
    ...(slug === OPUS ? { aliases: ["opus"] } : {}),
  })),
  slashCommands: [],
  skills: [],
});

const providers = [provider(MAIN, [OPUS, FABLE, SONNET])];
const row = (model: string, efforts?: [string, ...string[]], defaultEffort?: string) =>
  ({
    driver: CLAUDE,
    model,
    ...(efforts === undefined ? {} : { efforts }),
    ...(defaultEffort === undefined ? {} : { defaultEffort }),
  }) as ModelPolicyRow;
const enforce = (...allow: ReadonlyArray<ModelPolicyRow>): ModelPolicy => ({
  mode: "enforce",
  allow,
});
const sel = (model: string, effort?: string): ModelSelection => ({
  instanceId: MAIN,
  model,
  ...(effort === undefined ? {} : { options: [{ id: "effort", value: effort }] }),
});

describe("handoffModelPlan", () => {
  it("the policy off, or no policy read: the model is kept with no note", () => {
    for (const policy of [undefined, { mode: "off", allow: [] } as ModelPolicy]) {
      const plan = handoffModelPlan({ policy, providers, selection: sel(SONNET) });
      assert.deepStrictEqual(plan, { selection: sel(SONNET), switched: false });
    }
  });

  it("a model inside the rows is kept as given, read twice the same", () => {
    const input = {
      policy: enforce(row(OPUS, ["high", "xhigh"], "high")),
      providers,
      selection: sel(OPUS, "xhigh"),
    };
    const plan = handoffModelPlan(input);
    assert.deepStrictEqual(plan, { selection: sel(OPUS, "xhigh"), switched: false });
    assert.deepStrictEqual(handoffModelPlan(input), plan);
  });

  it("enforce: an effort outside its row keeps the model at the row's default effort", () => {
    const plan = handoffModelPlan({
      policy: enforce(row(FABLE, ["high"]), row(OPUS, ["high", "xhigh"], "xhigh")),
      providers,
      selection: sel(OPUS, "low"),
    });
    assert.deepStrictEqual(plan.selection, sel(OPUS, "xhigh"));
    assert.strictEqual(plan.switched, true);
    assert.include(plan.note ?? "", `${OPUS} effort low is outside the allowed models`);
    assert.include(
      plan.note ?? "",
      `so this session runs on ${OPUS} effort xhigh, the first allowed model on ${MAIN}.`,
    );
  });

  it("enforce: a model outside the rows moves to the first row this instance lists", () => {
    const plan = handoffModelPlan({
      // Codex's row does not run on a Claude instance; the unlisted model is passed over too.
      policy: enforce(
        { driver: CODEX, model: "gpt-5", efforts: ["high"] } as ModelPolicyRow,
        row("claude-unlisted", ["high"]),
        row(FABLE, ["high", "max"]),
        row(OPUS, ["high"]),
      ),
      providers,
      selection: sel(SONNET, "high"),
    });
    assert.deepStrictEqual(plan.selection, sel(FABLE, "high"));
    assert.strictEqual(plan.switched, true);
    assert.include(plan.note ?? "", `runs on ${FABLE} effort high`);
  });

  it("enforce: a session named by an alias finds its own model's row first", () => {
    const plan = handoffModelPlan({
      policy: enforce(row(FABLE, ["high"]), row(OPUS, ["high", "max"], "max")),
      providers,
      selection: sel("opus", "low"),
    });
    assert.deepStrictEqual(plan.selection, sel(OPUS, "max"));
  });

  it("enforce: a row without efforts runs the model with no effort", () => {
    const plan = handoffModelPlan({
      policy: enforce(row(SONNET)),
      providers,
      selection: sel(OPUS, "high"),
    });
    assert.deepStrictEqual(plan.selection, sel(SONNET));
  });

  it("enforce: no row that runs on the instance keeps the model and says why", () => {
    const plan = handoffModelPlan({
      policy: enforce({ driver: CODEX, model: "gpt-5" } as ModelPolicyRow),
      providers,
      selection: sel(OPUS, "high"),
    });
    assert.deepStrictEqual(plan.selection, sel(OPUS, "high"));
    assert.strictEqual(plan.switched, false);
    assert.include(
      plan.note ?? "",
      `no allowed model runs on ${MAIN}, so this session stays on it.`,
    );
  });

  it("enforce: an instance the registry does not list keeps the model", () => {
    const plan = handoffModelPlan({
      policy: enforce(row(FABLE, ["high"])),
      providers: [],
      selection: sel(OPUS, "high"),
    });
    assert.deepStrictEqual(plan.selection, sel(OPUS, "high"));
    assert.strictEqual(plan.switched, false);
  });

  it("advise: the model is kept, and the note says it is outside", () => {
    const plan = handoffModelPlan({
      policy: { mode: "advise", allow: [row(FABLE, ["high"])] },
      providers,
      selection: sel(OPUS, "high"),
    });
    assert.deepStrictEqual(plan.selection, sel(OPUS, "high"));
    assert.strictEqual(plan.switched, false);
    assert.include(plan.note ?? "", "the policy only advises, so this session stays on it.");
  });

  it("a policy that cannot be read picks no model: the model is kept", () => {
    const plan = handoffModelPlan({
      policy: { mode: "enforce", allow: [], unreadable: { mode: 3 } },
      providers,
      selection: sel(OPUS, "high"),
    });
    assert.deepStrictEqual(plan.selection, sel(OPUS, "high"));
    assert.strictEqual(plan.switched, false);
    assert.include(plan.note ?? "", "the model policy cannot be read");
  });

  it("ultracode as a row's default effort runs xhigh with the ultracode option on", () => {
    const plan = handoffModelPlan({
      policy: enforce(row(OPUS, ["ultracode"])),
      providers,
      selection: sel(OPUS, "low"),
    });
    assert.deepStrictEqual(plan.selection, {
      instanceId: MAIN,
      model: OPUS,
      options: [
        { id: "effort", value: "xhigh" },
        { id: "ultracode", value: true },
      ],
    });
  });
});
