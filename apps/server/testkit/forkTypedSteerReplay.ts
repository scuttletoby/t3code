import type { ProviderReplayTranscript } from "@t3tools/contracts/orchestrationV2";

import { TYPED_STEER_NOTE } from "../src/fork/typedSteer.ts";
import { MESSAGE_STEERING_STEER_PROMPT } from "./fixtures/shared.ts";

const RECORDED = JSON.stringify(MESSAGE_STEERING_STEER_PROMPT);
const NOTED = JSON.stringify(`${TYPED_STEER_NOTE}\n\n${MESSAGE_STEERING_STEER_PROMPT}`);

const replaceSent = (transcript: ProviderReplayTranscript, from: string, to: string) => ({
  ...transcript,
  entries: transcript.entries.map((entry) =>
    entry.type === "expect_outbound" && entry.frame !== undefined
      ? { ...entry, frame: JSON.parse(JSON.stringify(entry.frame).replaceAll(from, () => to)) }
      : entry,
  ),
});

/**
 * The recordings are older than the note a typed steer carries, so their steer frame expects it here.
 * The registry's agent takes the message as a new prompt after a restart, which has no note.
 */
export const withTypedSteerNote = (transcript: ProviderReplayTranscript) =>
  transcript.provider === "acpRegistry" ? transcript : replaceSent(transcript, RECORDED, NOTED);

/** The recording as it was, for a check that reads its prompts. */
export const withRecordedSteer = (transcript: ProviderReplayTranscript) =>
  replaceSent(transcript, NOTED, RECORDED);
