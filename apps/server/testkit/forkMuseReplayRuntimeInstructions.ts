import type { ProviderReplayTranscript } from "@t3tools/contracts/orchestrationV2";
import { withAgentWorkflowInstructions } from "@t3tools/provider-core/server/runtimeInstructions";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function materializeMuseReplayRuntimeInstructions(
  transcript: ProviderReplayTranscript,
): ProviderReplayTranscript {
  return {
    ...transcript,
    entries: transcript.entries.map((entry) => {
      if (entry.type !== "expect_outbound" || !isRecord(entry.frame)) return entry;
      const { frame } = entry;
      if (frame.method !== "turn/start" || !isRecord(frame.params)) return entry;
      const { input } = frame.params;
      if (!Array.isArray(input)) return entry;
      const [notes, ...otherParts]: readonly unknown[] = input;
      if (!isRecord(notes) || notes.type !== "text" || typeof notes.text !== "string") return entry;
      const text = withAgentWorkflowInstructions(notes.text);
      if (text === notes.text) return entry;
      const params = { ...frame.params, input: [{ ...notes, text }, ...otherParts] };
      return { ...entry, frame: { ...frame, params } };
    }),
  };
}
