/**
 * Fork: measures the tools the fork adds (`McpHttpServer.layerForkTools`) the same way
 * AgentContextBudget.test.ts measures upstream's, against the fork's own budget file. Upstream's
 * agentContextBudget.json and its CI check stay upstream's.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import { buildRuntimeInstructions } from "@t3tools/provider-core/server/runtimeInstructions";
import type * as Tool from "effect/ai/Tool";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as McpServer from "effect/ai/McpServer";

import { bytesInRuntime } from "../fork/forkAgentWorkflowBudget.ts";
import { FORK_INPUT_FIELDS, withoutForkInputFields } from "../fork/forkToolInputFields.ts";
import { advertisedJsonSchema } from "../mcp/advertisedJsonSchema.ts";
import * as ForkToolsTestkit from "../mcp/toolkits/waits/forkTools.testkit.ts";
import { AttachmentToolkit } from "../mcp/toolkits/attachment/tools.ts";
import { OrchestratorToolkit } from "../mcp/toolkits/orchestrator/tools.ts";
import { ProjectToolkit } from "../mcp/toolkits/project/tools.ts";
import { ThreadToolkit } from "../mcp/toolkits/thread/tools.ts";
import { ThreadManagementService } from "../orchestration-v2/ThreadManagementService.ts";
import { PeerForwarding } from "../peer/PeerForwarding.ts";
import { RemoteDelegation } from "../peer/RemoteDelegation.ts";
import { Playtest } from "../playtest/PlaytestLayer.ts";
import { ProjectService } from "../project/ProjectService.ts";
import { ProviderRegistry } from "../provider/ProviderRegistry.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import { LaneStore } from "../fork/lanes/LaneStore.ts";
import { LANE_TOOLS } from "../fork/lanes/laneToolsVisibility.ts";
import { HOST_READ_TOOLS } from "../hostTools/hostReadTools.ts";
import { CODEX_SAFE_POINT_TOOL } from "../fork/codexSafePoint.ts";
import { Waits } from "../waits/WaitWorker.ts";
import budget from "./forkAgentContextBudget.json" with { type: "json" };
import { BackgroundPolicy } from "../background/BackgroundPolicy.ts";
import { SessionStore } from "../auth/SessionStore.ts";

// Registration only stores tool definitions, so the handlers' services are never called.
const toolHandlerServices = Layer.mergeAll(
  Layer.mock(ThreadManagementService)({}),
  Layer.mock(Waits)({}),
  Layer.mock(LaneStore)({}),
  Layer.mock(BackgroundPolicy)({}),
  Layer.mock(SessionStore)({ cookieName: "unused", legacyCookieName: undefined }),
  Layer.mock(RemoteDelegation)({}),
  Layer.mock(PeerForwarding)({}),
  Layer.mock(Playtest)({ filePath: "unused" }),
  Layer.mock(ProjectService)({}),
  Layer.mock(ProviderRegistry)({}),
  Layer.mock(ServerSettingsService)({}),
).pipe(Layer.provideMerge(NodeServices.layer));

const utf8Bytes = (text: string) => Buffer.byteLength(text, "utf8");

const layerForkTools = ForkToolsTestkit.layer.pipe(Layer.provide(toolHandlerServices));

it.effect("fork tool context matches the fork's committed budget", () =>
  Effect.gen(function* () {
    const mcp = yield* McpServer.McpServer;
    // The model sees these fields. outputSchema and annotations are protocol metadata.
    const bytesOf = (tools: typeof mcp.tools) =>
      utf8Bytes(
        JSON.stringify(
          tools.map(({ tool }) => ({
            name: tool.name,
            description: tool.description,
            inputSchema: tool.inputSchema,
          })),
        ),
      );
    // The lane tools are sent only while server.lanes.enabled is on (off by default): the T3 tool
    // rule leaves them out of tools/list (mcpT3ToolFilter.test.ts), so they are counted apart.
    const lanes = mcp.tools.filter(({ tool }) => LANE_TOOLS.has(tool.name));
    expect(lanes.map(({ tool }) => tool.name).toSorted()).toEqual([...LANE_TOOLS].toSorted());
    // The host tools are sent only to a thread whose project hostTools allows (none by default):
    // the T3 tool rule leaves them out of tools/list (hostToolsVisibility.ts), so they are counted apart.
    const host = mcp.tools.filter(({ tool }) => HOST_READ_TOOLS.has(tool.name));
    expect(host.map(({ tool }) => tool.name).toSorted()).toEqual([...HOST_READ_TOOLS].toSorted());
    // The safe-point hook and the peer-only receiver are never listed to models.
    expect(mcp.tools.some(({ tool }) => tool.name === CODEX_SAFE_POINT_TOOL)).toBe(true);
    expect(mcp.tools.some(({ tool }) => tool.name === "t3_thread_receive_attachments")).toBe(true);
    const measured = {
      mcpToolListJsonBytes: bytesOf(
        mcp.tools.filter(
          ({ tool }) =>
            !LANE_TOOLS.has(tool.name) &&
            !HOST_READ_TOOLS.has(tool.name) &&
            tool.name !== CODEX_SAFE_POINT_TOOL &&
            tool.name !== "t3_thread_receive_attachments",
        ),
      ),
      laneToolsJsonBytesWhenLanesOn: bytesOf(lanes),
      hostToolsJsonBytesWhenAllowed: bytesOf(host),
    };

    expect(
      measured,
      "Set forkAgentContextBudget.json to the measured value. Before you cut text to fit, run the evals that cover it (evals/README.md).",
    ).toEqual({
      mcpToolListJsonBytes: budget.mcpToolListJsonBytes,
      laneToolsJsonBytesWhenLanesOn: budget.laneToolsJsonBytesWhenLanesOn,
      hostToolsJsonBytesWhenAllowed: budget.hostToolsJsonBytesWhenAllowed,
    });
  }).pipe(Effect.provide(layerForkTools)),
);

/** The upstream tools the fork adds input fields to (fork/forkToolInputFields.ts), as advertised. */
const upstreamTools: ReadonlyMap<string, Tool.Any> = new Map(
  [
    ...Object.values(AttachmentToolkit.tools),
    ...Object.values(OrchestratorToolkit.tools),
    ...Object.values(ThreadToolkit.tools),
    ...Object.values(ProjectToolkit.tools),
  ].map((tool) => [tool.name, tool as Tool.Any]),
);

/** A schema's field names as FORK_INPUT_FIELDS writes them: `list[].field` for an array's items'. */
const fieldNames = (schema: { readonly properties?: object }): ReadonlyArray<string> =>
  Object.entries(schema.properties ?? {}).flatMap(([name, property]) => {
    const items = (property as { readonly items?: { readonly properties?: object } }).items;
    return [name, ...Object.keys(items?.properties ?? {}).map((inner) => `${name}[].${inner}`)];
  });

it("the fork's fields on upstream tools match the fork's committed budget", () => {
  const measured = Object.entries(FORK_INPUT_FIELDS).reduce((bytes, [name, fields]) => {
    const tool = upstreamTools.get(name);
    expect(tool, `${name} is an upstream tool this test reads`).toBeDefined();
    const inputSchema = advertisedJsonSchema(tool!) as { readonly properties?: object };
    // A listed field its tool does not have would hide nothing and drift silently.
    for (const field of fields) expect(fieldNames(inputSchema)).toContain(field);
    const without = withoutForkInputFields({ name, inputSchema }).inputSchema;
    return bytes + utf8Bytes(JSON.stringify(inputSchema)) - utf8Bytes(JSON.stringify(without));
  }, 0);
  expect(
    { upstreamToolForkInputJsonBytes: measured },
    "Set forkAgentContextBudget.json to the measured value. Before you cut text to fit, run the evals that cover it (evals/README.md).",
  ).toEqual({ upstreamToolForkInputJsonBytes: budget.upstreamToolForkInputJsonBytes });
});

it("measures a tool with no fork fields as upstream measures it", () => {
  const tool = { name: "t3_thread_read", inputSchema: { type: "object", properties: { a: {} } } };
  expect(withoutForkInputFields(tool)).toEqual({});
  const delegate = {
    name: "delegate_task",
    inputSchema: {
      type: "object",
      properties: { task: {}, narrowMcpProfile: {} },
      required: ["task"],
    },
  };
  expect(withoutForkInputFields(delegate)).toEqual({
    inputSchema: { type: "object", properties: { task: {} }, required: ["task"] },
  });
  const create = {
    name: "create_threads",
    inputSchema: {
      type: "object",
      properties: {
        threads: {
          type: "array",
          items: { type: "object", properties: { a: {}, outsideInput: {} } },
        },
      },
    },
  };
  expect(withoutForkInputFields(create)).toEqual({
    inputSchema: {
      type: "object",
      properties: { threads: { type: "array", items: { type: "object", properties: { a: {} } } } },
    },
  });
});

it("the shared workflow guidance matches the fork's runtime context budget", () => {
  const runtime = buildRuntimeInstructions({ harness: "Codex" });
  expect(bytesInRuntime(runtime)).toBe(budget.workflowGuidanceBytes);
});
