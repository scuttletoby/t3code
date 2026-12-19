/**
 * Fork (issue 1824): the calls to the app's own server (the primary environment) for commands an
 * agent guard refused: list the pending ones, and a person's Approve or Decline.
 */
import {
  GUARD_APPROVAL_DECIDE_PATH,
  GUARD_APPROVALS_PATH,
  type GuardApproval,
  GuardApprovalDecideAnswer,
  type GuardApprovalDecision,
  GuardApprovals,
} from "@t3tools/contracts";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";

import { primaryFetch } from "../playtest/playtestApi";

const decodeList = Schema.decodeUnknownOption(GuardApprovals);
const decodeDecide = Schema.decodeUnknownOption(GuardApprovalDecideAnswer);

/** The pending requests; `null` when they cannot be read (an older server, a refused call). */
export async function readGuardApprovals(
  options: { readonly signal?: AbortSignal } = {},
): Promise<GuardApprovals | null> {
  try {
    const response = await primaryFetch(GUARD_APPROVALS_PATH, {
      method: "GET",
      ...(options.signal ? { signal: options.signal } : {}),
    });
    if (!response.ok) return null;
    return Option.getOrNull(decodeList(await response.json()));
  } catch {
    return null;
  }
}

/**
 * A person's tap, with the command hash and folder the page showed: the server refuses it when the
 * request changed since. Throws when the server could not be asked or answered something else.
 */
export async function decideGuardApproval(
  shown: Pick<GuardApproval, "id" | "commandSha256" | "cwd">,
  decision: GuardApprovalDecision,
): Promise<GuardApprovalDecideAnswer> {
  const response = await primaryFetch(GUARD_APPROVAL_DECIDE_PATH, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      id: shown.id,
      decision,
      commandSha256: shown.commandSha256,
      cwd: shown.cwd,
    }),
  });
  if (!response.ok) throw new Error(`The server answered ${response.status}.`);
  const answer = decodeDecide(await response.json());
  if (Option.isNone(answer)) throw new Error("The server's answer could not be read.");
  return answer.value;
}
