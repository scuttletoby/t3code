import { AGENT_WORKFLOW_INSTRUCTIONS } from "@t3tools/provider-core/server/runtimeInstructions";

const workflow = ` ${AGENT_WORKFLOW_INSTRUCTIONS}`;

/**
 * Fork lines inside upstream's orchestration instructions (seam ledger:
 * docs/fork/seams/packages/provider-core/src/server/orchestrationInstructions.ts.json). Their
 * bytes are the fork's, so upstream's agentContextBudget.json stays upstream's. A line edited
 * there and not here stops matching, and upstream's budget test fails until this list follows.
 */
const forkInstructionLines = [
  "- As a subagent or child, never ask the person directly or set `needsUserAction`. Send a step only they can take to `needs_you_step`, a secret to `request_secret`, and anything else to your parent as `NEED: ...` in your result.\n",
];

export const bytesInRuntime = (text: string): number =>
  text.includes(`${workflow}</runtime_info>`) ? Buffer.byteLength(workflow, "utf8") : 0;

const forkInstructionBytes = (text: string): number =>
  forkInstructionLines
    .filter((line) => text.includes(line))
    .reduce((total, line) => total + Buffer.byteLength(line, "utf8"), 0);

export function exclude(
  measured: { claudeSystemAppendBytes: number; codexAdditionalContextBytes: number },
  claude: string,
  codex: string,
): void {
  measured.claudeSystemAppendBytes -= bytesInRuntime(claude) + forkInstructionBytes(claude);
  measured.codexAdditionalContextBytes -= bytesInRuntime(codex) + forkInstructionBytes(codex);
}
