import { type EventId, type NodeId, type ThreadId } from "@t3tools/contracts/baseSchemas";
import {
  isOrchestrationV2WorkActive,
  type OrchestrationV2DomainEvent,
  type OrchestrationV2ThreadProjection,
} from "@t3tools/contracts/orchestrationV2";
import { type ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import type * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";

// A native child's command points to its tool node, not directly to the runless root.
// A shell launched in the background has its own entry on the owning session's roster.
export const endRunlessToolCalls = Effect.fn("subagentProjection.endRunlessToolCalls")(function* <
  E,
>(
  input: {
    readonly threadId: ThreadId;
    readonly providerInstanceId: ProviderInstanceId;
    readonly projection: Pick<OrchestrationV2ThreadProjection, "nodes" | "turnItems">;
    readonly status: "completed" | "failed" | "interrupted" | "cancelled";
    readonly completedAt?: DateTime.Utc;
    readonly now: DateTime.Utc;
    readonly emitted: ReadonlyArray<OrchestrationV2DomainEvent>;
    readonly allocateEventId: () => Effect.Effect<EventId, E>;
  },
  rootId: NodeId,
) {
  const { threadId, providerInstanceId, now, completedAt = now } = input;
  const status = input.status === "completed" ? "failed" : input.status;
  const events: Array<OrchestrationV2DomainEvent> = [];
  const tools = new Set<NodeId>();
  for (const node of input.projection.nodes) {
    if (
      node.kind !== "tool_call" ||
      node.runId !== null ||
      node.rootNodeId !== rootId ||
      !isOrchestrationV2WorkActive(node.status)
    )
      continue;
    tools.add(node.id);
    if (input.emitted.some((e) => e.type === "node.updated" && e.payload.id === node.id)) continue;
    events.push({
      id: yield* input.allocateEventId(),
      type: "node.updated",
      threadId,
      providerInstanceId,
      occurredAt: now,
      nodeId: node.id,
      payload: { ...node, status, completedAt },
    });
  }
  if (tools.size === 0) return events;
  for (const item of input.projection.turnItems) {
    if (
      (item.type !== "command_execution" && item.type !== "dynamic_tool") ||
      item.runId !== null ||
      item.nodeId == null ||
      !tools.has(item.nodeId) ||
      !isOrchestrationV2WorkActive(item.status) ||
      input.emitted.some((e) => e.type === "turn-item.updated" && e.payload.id === item.id)
    )
      continue;
    events.push({
      id: yield* input.allocateEventId(),
      type: "turn-item.updated",
      threadId,
      providerInstanceId,
      occurredAt: now,
      nodeId: item.nodeId,
      payload: { ...item, status, completedAt, updatedAt: now },
    });
  }
  return events;
});
