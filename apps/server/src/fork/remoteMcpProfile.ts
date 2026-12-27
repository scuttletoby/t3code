/**
 * Fork: a task delegated to a linked machine carries its parent's MCP profile, or the narrower one
 * the call names for it (`narrowMcpProfile`), checked within the parent's. A profile narrower
 * than `all` goes only to a Claude instance on a machine whose fork/forkFeatures.ts route says it
 * applies one; any other is refused here, before anything is sent, never run with more.
 */
import { type EnvironmentId } from "@t3tools/contracts/baseSchemas";
import {
  OrchestratorMcpCapabilitiesInput,
  OrchestratorMcpCapabilitiesResult,
  OrchestratorMcpFailure,
} from "@t3tools/contracts/orchestratorMcp";
import {
  type ProviderDriverKind,
  type ProviderInstanceId,
} from "@t3tools/contracts/providerInstance";
import { MCP_CARRIED_ASSISTANT_WORK, MCP_PROFILE_ASSISTANT } from "@t3tools/contracts/settings";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Tool from "effect/ai/Tool";
import * as HttpClient from "effect/http/HttpClient";

import type * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import {
  type LineageThread,
  makeStarterPickCheck,
  makeThreadMcpProfileRoleReads,
} from "./claudeMcpProfile.ts";
import { remoteStarterPick } from "./delegateMcpProfile.ts";
import { makeOutsideInputCarry } from "./outsideInputMarks.ts";
import { readForkFeatures } from "./forkFeatures.ts";
import {
  MCP_PROFILE_REMOTE_DRIVERS,
  type McpProfileCarried,
  carryMcpProfile,
  isEveryMcpTool,
} from "./mcpProfile.ts";
import { REMOTE_KEY_PREFIX, makeStarterPickStore } from "./starterMcpProfiles.ts";

/** `orchestrator_capabilities` there, as peer/RemoteDelegation.ts describes it: its providers. */
const RemoteCapabilitiesTool = Tool.make("orchestrator_capabilities", {
  parameters: OrchestratorMcpCapabilitiesInput,
  success: OrchestratorMcpCapabilitiesResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
});

/**
 * What a delegation adds to the `delegatedFrom` it sends: the parent's resolved profile. Refuses
 * the task when the parent's profile cannot be worked out, or when it is narrower than `all` and the
 * linked machine does not say it applies a carried profile (it runs an older T3, is set to refuse,
 * or cannot be asked), or the instance there runs a provider that does not apply one.
 */
export const makeCarry = Effect.fn("RemoteMcpProfile.makeCarry")(function* (
  links: Pick<PeerLinks.PeerLinks["Service"], "resolve">,
) {
  const reads = yield* makeThreadMcpProfileRoleReads;
  const { check: checkPick } = yield* makeStarterPickCheck();
  const store = yield* makeStarterPickStore;
  const http = yield* HttpClient.HttpClient;
  const forwarding = yield* PeerForwarding.PeerForwarding;
  const outsideInput = yield* makeOutsideInputCarry();
  return Effect.fn("RemoteMcpProfile.carry")(function* (
    parent: LineageThread,
    scope: McpInvocationContext.McpThreadInvocationScope,
    /**
     * With `driverKind` and no `providerInstanceId`, peer/RemoteDelegation.ts picked the instance
     * there from the instances it lists for that driver.
     */
    target: {
      readonly environmentId: EnvironmentId;
      readonly driverKind?: ProviderDriverKind | undefined;
      readonly providerInstanceId?: ProviderInstanceId | undefined;
    },
    /** The provider instance there the launch names: where the task would run. */
    instanceId: ProviderInstanceId,
    /** The call's input: its `narrowMcpProfile`, a narrower profile for the task. */
    input: {
      readonly narrowMcpProfile?: string | undefined;
      readonly clientRequestId?: string | undefined;
    },
  ) {
    const { environmentId } = target;
    // A parent marked outside input sends nothing: the machine there holds no mark of it.
    yield* outsideInput.refuse(
      parent,
      "a task delegated to another machine",
      "Delegate the task on this machine (its sub-agent keeps the mark through this thread).",
      "the task was not sent",
    );
    const unknown = (refusal: { readonly reason: string }) =>
      new OrchestratorMcpFailure({
        code: "invalid_request",
        message: `This thread's MCP profile cannot be worked out, so it cannot delegate a task to another machine. ${refusal.reason}`,
      });
    // Per clientRequestId the first pick sent stands: a retry naming none carries it again, one
    // naming another is refused before anything is asked or sent.
    const key =
      store !== undefined && input.clientRequestId !== undefined
        ? `${REMOTE_KEY_PREFIX}${encodeURIComponent(scope.requestNamespace)}:${encodeURIComponent(input.clientRequestId)}`
        : undefined;
    const asked = input.narrowMcpProfile?.trim() ?? "";
    const pick = key === undefined ? asked : yield* remoteStarterPick.resolve(store!, key, asked);
    const recorded = Effect.suspend(() =>
      key === undefined
        ? Effect.void
        : Effect.flatMap(DateTime.now, (now) =>
            remoteStarterPick.record(store!, key, pick, {
              parentThreadId: parent.id,
              recordedAt: DateTime.formatIso(now),
            }),
          ),
    );
    let mcpProfile: McpProfileCarried;
    if (pick === "") {
      const { profileFor, assistantThreadId } = yield* reads.pipe(Effect.mapError(unknown));
      const resolved = yield* profileFor(parent).pipe(Effect.mapError(unknown));
      // The active assistant starts work on linked machines with that machine's own profile (just
      // like local delegation), carrying `assistant-work` so updated peers apply the owner rule
      // without cutting built-in or T3 tools down to `assistant`.
      mcpProfile =
        resolved.assistantLineage &&
        parent.id === assistantThreadId &&
        resolved.name === MCP_PROFILE_ASSISTANT
          ? { name: MCP_CARRIED_ASSISTANT_WORK, servers: "all", t3Tools: "all" }
          : carryMcpProfile(resolved);
    } else {
      // The pick, within the parent's profile, is what is sent: the machine there cuts the task to
      // it, never to the parent's wider one. Checked before anything is asked or sent.
      const checked = yield* checkPick(parent, pick, false).pipe(Effect.mapError(unknown));
      const picked = checked.pick;
      if (!picked.ok) {
        return yield* new OrchestratorMcpFailure(
          picked.problem === "wider"
            ? {
                code: "capability_denied",
                message: `This thread's MCP profile is "${checked.base.name}", and narrowMcpProfile "${pick}" keeps ${picked.parts} that one does not, so the task was not sent: a pick may only take tools away. Pick a profile within "${checked.base.name}", or omit narrowMcpProfile.`,
              }
            : {
                code: "invalid_request",
                message: `${picked.message} So narrowMcpProfile "${pick}" cannot be given to the task and it was not sent: name a profile from Settings here, or omit narrowMcpProfile.`,
              },
        );
      }
      // Keep the picked profile intact on the receiver: carry as `assistant` only when the pick is
      // `assistant`, else `assistant-work` so the receiver keeps the picked set and still applies
      // the owner rule.
      mcpProfile = {
        name: !checked.base.assistantLineage
          ? picked.name
          : picked.name === MCP_PROFILE_ASSISTANT
            ? MCP_PROFILE_ASSISTANT
            : MCP_CARRIED_ASSISTANT_WORK,
        ...picked.profile,
      };
    }
    // `all` takes nothing away there, so it runs on any provider (Claude, Codex, Antigravity) and
    // on machines that refuse narrower carried profiles; updated peers still recognize
    // `assistant-work` and apply the owner rule.
    if (isEveryMcpTool(mcpProfile)) {
      yield* recorded;
      return { mcpProfile };
    }
    const peer = yield* links
      .resolve(environmentId)
      .pipe(
        Effect.mapError(
          (error) =>
            new OrchestratorMcpFailure({ code: "orchestration_error", message: error.message }),
        ),
      );
    const features = yield* readForkFeatures(http, {
      url: peer.url,
      token: peer.token,
      timeout: PeerLinks.probeTimeout(peer.url),
    }).pipe(
      Effect.mapError(
        () =>
          // oxlint-disable-next-line t3code/require-error-cause -- the message is all the reader may see; the fork kept it so before this rule.
          new OrchestratorMcpFailure({
            code: "orchestration_error",
            message: `${peer.link.label} did not answer whether it applies a carried MCP profile, so the task was not sent.`,
          }),
      ),
    );
    if (features.mcpProfileCarry === false) {
      return yield* new OrchestratorMcpFailure({
        code: "capability_denied",
        message: `${peer.link.label} does not take a task that carries a narrower MCP profile now (its mcpCarriedProfiles is "refuse", or its settings cannot be read), so the task was not sent: ${pick === "" ? "this thread's profile" : "the task's picked profile"} is "${mcpProfile.name}". Delegate the task on this machine, or have the owner set mcpCarriedProfiles to "apply" on ${peer.link.label}.`,
      });
    }
    if (features.mcpProfileCarry !== true) {
      return yield* new OrchestratorMcpFailure({
        code: "capability_denied",
        message: `${peer.link.label} runs a T3 Code version that does not apply ${pick === "" ? "this thread's" : "the task's picked"} MCP profile ("${mcpProfile.name}") to a task, so the task was not sent: there it would get every MCP server that machine's own profile allows. Update T3 Code on ${peer.link.label}, or delegate the task on this machine.`,
      });
    }
    // Only Claude applies a profile there. With no instance named, upstream picked one from that
    // machine's list by this driver, so the list is not asked twice. A named instance is passed on
    // even when unlisted, so it is looked up here. Its turn is checked again there as it starts.
    const pickedByDriver = target.providerInstanceId === undefined ? target.driverKind : undefined;
    const driverKind =
      pickedByDriver ??
      (yield* forwarding.call(scope, RemoteCapabilitiesTool, environmentId, {})).providers.find(
        (provider) => provider.providerInstanceId === instanceId,
      )?.driverKind;
    if (driverKind === undefined || !MCP_PROFILE_REMOTE_DRIVERS.has(driverKind)) {
      return yield* new OrchestratorMcpFailure({
        code: "capability_denied",
        message: `${
          driverKind === undefined
            ? `${peer.link.label} lists no provider instance ${instanceId}, so it cannot be told whether the task's provider applies`
            : `Provider instance ${instanceId} on ${peer.link.label} uses driver ${driverKind}, which does not apply`
        } ${pick === "" ? "this thread's" : "the task's picked"} MCP profile ("${mcpProfile.name}"), so the task was not sent: there it would get every MCP server and T3 tool. Pass a Claude instance there (target.driverKind "claudeAgent"), or delegate the task on this machine.`,
      });
    }
    // Recorded only now, after every check there passed: a refused call leaves nothing.
    yield* recorded;
    return { mcpProfile };
  });
});
