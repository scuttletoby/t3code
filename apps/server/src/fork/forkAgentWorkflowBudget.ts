import { AGENT_WORKFLOW_INSTRUCTIONS } from "@t3tools/provider-core/server/runtimeInstructions";

const workflow = ` ${AGENT_WORKFLOW_INSTRUCTIONS}`;

export const bytesInRuntime = (text: string): number =>
  text.includes(`${workflow}</runtime_info>`) ? Buffer.byteLength(workflow, "utf8") : 0;

export function exclude(
  measured: { claudeSystemAppendBytes: number; codexAdditionalContextBytes: number },
  claude: string,
  codex: string,
): void {
  measured.claudeSystemAppendBytes -= bytesInRuntime(claude);
  measured.codexAdditionalContextBytes -= bytesInRuntime(codex);
}
