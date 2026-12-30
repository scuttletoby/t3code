/**
 * Fork (handoff HO6): the model policy decides a handoff's new session model. The state cases: the
 * policy off, or a settings file from before it, changes nothing; a model inside the rows is kept
 * as given; a policy that cannot be read never picks a model.
 */
import { assert, describe, it } from "@effect/vitest";
import {
  DEFAULT_MODEL_POLICY,
  type ModelPolicy,
  type ModelPolicyRow,
  type ModelSelection,
  ProviderDriverKind,
  ProviderInstanceId,
  type ServerProvider,
} from "@t3tools/contracts";

import { withUltracodeToggle } from "../../provider/ClaudeModelCatalog.ts";
import { handoffModelPlan } from "./handoffModel.ts";

const CLAUDE = ProviderDriverKind.make("claudeAgent");
const CODEX = ProviderDriverKind.make("codex");
const OPENCODE = ProviderDriverKind.make("opencode");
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
  it("keeps an inexpensive model without a warning on a new install", () => {
    const selection = sel("claude-haiku-5-5");
    assert.deepStrictEqual(
      handoffModelPlan({ policy: DEFAULT_MODEL_POLICY, providers, selection }),
      {
        selection,
        switched: false,
      },
    );
  });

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
    assert.include(plan.note ?? "", `so this session kept ${OPUS}, effort low -> xhigh.`);
    assert.notInclude(plan.note ?? "", "the first allowed model");
  });

  it("enforce: an agent option the policy cannot check is dropped, and the model is kept", () => {
    // The code lens's probe: an OpenCode thread on `a` with an agent picked.
    const oc = ProviderInstanceId.make("opencode_main");
    const ocProviders = [provider(oc, ["a", "b"], OPENCODE)];
    const ocRow = (model: string) =>
      ({ driver: OPENCODE, model, efforts: ["high"] }) as ModelPolicyRow;
    for (const allow of [[ocRow("a"), ocRow("b")], [ocRow("b"), ocRow("a")], [ocRow("a")]]) {
      const plan = handoffModelPlan({
        policy: enforce(...allow),
        providers: ocProviders,
        selection: {
          instanceId: oc,
          model: "a",
          options: [
            { id: "variant", value: "high" },
            { id: "agent", value: "build" },
          ],
        },
      });
      assert.deepStrictEqual(plan.selection, {
        instanceId: oc,
        model: "a",
        options: [{ id: "variant", value: "high" }],
      });
      assert.strictEqual(plan.switched, true);
      assert.include(plan.note ?? "", "the option agent picks an agent or a mode");
      assert.include(
        plan.note ?? "",
        "so this session kept a, dropped agent: the policy cannot check it.",
      );
      assert.notInclude(plan.note ?? "", "no allowed model runs on");
    }
  });

  it("enforce: an option the model list does not describe is dropped, the effort fixed too", () => {
    const plan = handoffModelPlan({
      policy: enforce(row(FABLE, ["high"]), row(OPUS, ["high"])),
      providers,
      selection: {
        instanceId: MAIN,
        model: OPUS,
        options: [
          { id: "effort", value: "low" },
          { id: "_t3/session-mode", value: "plan" },
          { id: "depth", value: "deep" },
        ],
      },
    });
    assert.deepStrictEqual(plan.selection, sel(OPUS, "high"));
    assert.include(
      plan.note ?? "",
      `so this session kept ${OPUS}, effort low -> high, dropped _t3/session-mode, depth: the policy cannot check them.`,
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

  it("another effort turns ultracode off for a model that has it on by default", () => {
    // The catalog as the Claude driver builds it from a manifest whose effort default is ultracode.
    const ultracodeByDefault = {
      ...provider(MAIN, [OPUS]),
      models: [
        {
          slug: OPUS,
          name: OPUS,
          isCustom: false,
          capabilities: withUltracodeToggle({
            optionDescriptors: [
              {
                id: "effort",
                label: "Effort",
                type: "select",
                currentValue: "ultracode",
                options: ["medium", "high", "xhigh", "ultracode"].map((id) => ({ id, label: id })),
              },
            ],
          }),
        },
      ],
    } as unknown as ServerProvider;
    const plan = handoffModelPlan({
      policy: enforce(row(OPUS, ["high"])),
      providers: [ultracodeByDefault],
      selection: sel(OPUS, "medium"),
    });
    assert.deepStrictEqual(plan.selection, {
      instanceId: MAIN,
      model: OPUS,
      options: [
        { id: "effort", value: "high" },
        { id: "ultracode", value: false },
      ],
    });
    assert.include(
      plan.note ?? "",
      `so this session kept ${OPUS}, effort ultracode, medium -> high.`,
    );
  });
});
