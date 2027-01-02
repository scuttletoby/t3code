/** Fork: the switches a protected project closes, and that nothing moves without one. */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import {
  DEFAULT_SERVER_SETTINGS,
  managedCapabilityDenial,
  type ManagedPolicyDocument,
  ServerSettingsError,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";

import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import { movesRefusedHere, unlessCopyRefused, withOutsideClosed } from "./protectedOutside.ts";
import { protectedPolicy } from "./protectedRecord.testkit.ts";

const SENTENCE = "This computer has a protected project, so T3 does not allow";
/** As a person may have set them before. */
const opened = {
  ...DEFAULT_SERVER_SETTINGS,
  requireConnectDeviceApproval: false,
  guestSharingEnabled: true,
  agentFeedback: { ...DEFAULT_SERVER_SETTINGS.agentFeedback, mode: "auto" },
} satisfies typeof DEFAULT_SERVER_SETTINGS;

it.layer(NodeServices.layer)("the ways out of a computer with a protected project", (it) => {
  it.effect("are switched off, and no setting opens them", () =>
    Effect.gen(function* () {
      const policy = yield* protectedPolicy();
      const now = policy.settings.applyLocks(opened);
      expect(now.requireConnectDeviceApproval).toBe(true);
      expect(now.guestSharingEnabled).toBe(false);
      expect(now.agentFeedback.mode).toBe("off");
      for (const [path, patch] of [
        ["requireConnectDeviceApproval", { requireConnectDeviceApproval: false }],
        ["guestSharingEnabled", { guestSharingEnabled: true }],
        ["agentFeedback.mode", { agentFeedback: opened.agentFeedback }],
      ] as const) {
        expect(policy.settings.vetWrite(now, { ...now, ...patch }, patch)).toEqual({
          _tag: "Locked",
          path,
        });
      }
      expect(managedCapabilityDenial(policy.summary, "linkedEnvironments")).toBe(
        `${SENTENCE} linked environments here.`,
      );
      expect(managedCapabilityDenial(policy.summary, "webhookTasks")).toBe(
        `${SENTENCE} webhook tasks here.`,
      );
      // T3 Connect stays, for approved devices.
      expect(managedCapabilityDenial(policy.summary, "connect")).toBeUndefined();
      expect(ManagedPolicy.deniedBy(policy, "webhookTasks")).toBeDefined();
      expect(
        new ServerSettingsError({
          settingsPath: "settings.json",
          operation: "write-managed-setting",
          managedSetting: "guestSharingEnabled",
          managedBy: policy.summary?.organization,
        }).message,
      ).toBe("This computer has a protected project, so guestSharingEnabled cannot be changed.");
    }),
  );

  it.effect("stay closed whatever a company's policy says, and keep its other rules", () =>
    Effect.gen(function* () {
      const policy = yield* protectedPolicy({
        organization: "Example Corp",
        settings: {
          requireConnectDeviceApproval: { value: false, locked: true },
          agentFeedback: { value: opened.agentFeedback, locked: false },
          "storageCleanup.logsAfterDays": { value: 30, locked: true },
        },
        limits: { webhookTasks: true, linkedEnvironments: true, previewTunnel: false },
      });
      const now = policy.settings.applyLocks(opened);
      expect(now.requireConnectDeviceApproval).toBe(true);
      expect(now.agentFeedback.mode).toBe("off");
      expect(now.storageCleanup.logsAfterDays).toBe(30);
      expect(policy.summary?.limits).toEqual({
        webhookTasks: false,
        linkedEnvironments: false,
        previewTunnel: false,
      });
    }),
  );

  it.effect("are as they were without a record", () =>
    Effect.gen(function* () {
      const document: ManagedPolicyDocument = {
        schemaVersion: 1,
        organization: "Example Corp",
        limits: { webhookTasks: true },
      };
      for (const policy of [
        yield* ManagedPolicy.fromDocument("/test/policy.json", undefined),
        yield* ManagedPolicy.fromDocument("/test/policy.json", document),
      ]) {
        expect(withOutsideClosed(policy)).toBe(policy);
        expect(policy.settings.applyLocks(opened)).toEqual(opened);
        expect(ManagedPolicy.deniedBy(policy, "webhookTasks")).toBeUndefined();
        yield* movesRefusedHere(policy);
        const list = Effect.succeed([]);
        expect(unlessCopyRefused(policy, { cwd: "/work" })(list)).toBe(list);
      }
    }),
  );

  it.effect("include moving a thread, and the files a copy to another machine takes along", () =>
    Effect.gen(function* () {
      const moved = yield* movesRefusedHere(yield* protectedPolicy()).pipe(Effect.flip);
      expect(moved.message).toBe(`${SENTENCE} moving threads between machines here.`);
      const refused = yield* unlessCopyRefused(yield* protectedPolicy(), { cwd: "/work" })(
        Effect.succeed([]),
      ).pipe(Effect.flip);
      expect(refused.detail).toBe(`${SENTENCE} copying projects to other machines here.`);
    }),
  );
});
