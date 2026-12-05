/**
 * Fork: the "Waiting on you" page's calls to its own server for steps only a person at that
 * machine can take: list the open ones, and Done. Auth as the app's other HTTP calls: the session
 * cookie when the page is served by that server, else the desktop's bearer token.
 */
import {
  NEEDS_YOU_STEP_DONE_PATH,
  NEEDS_YOU_STEPS_PATH,
  NeedsYouStepDoneAnswer,
  NeedsYouSteps,
} from "@t3tools/contracts";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";

import { readDesktopPrimaryBearerToken } from "../../../environments/primary/desktopAuth";
import { resolvePrimaryEnvironmentHttpUrl } from "../../../environments/primary/target";

const decodeSteps = Schema.decodeUnknownOption(NeedsYouSteps);
const decodeDone = Schema.decodeUnknownOption(NeedsYouStepDoneAnswer);

function sameOriginBrowserPrimary(): boolean {
  if (
    typeof window === "undefined" ||
    window.desktopBridge !== undefined ||
    !window.location.origin.startsWith("http")
  ) {
    return false;
  }
  return new URL(resolvePrimaryEnvironmentHttpUrl("/")).origin === window.location.origin;
}

async function primaryFetch(path: string, init: RequestInit): Promise<Response> {
  const url = resolvePrimaryEnvironmentHttpUrl(path);
  if (sameOriginBrowserPrimary()) return fetch(url, { ...init, credentials: "include" });
  const token = await readDesktopPrimaryBearerToken();
  const headers = new Headers(init.headers);
  if (token) headers.set("authorization", `Bearer ${token}`);
  return fetch(url, { ...init, headers, credentials: "omit" });
}

/**
 * The primary machine's open steps; `null` when they cannot be read (an older server without the
 * route, a refused or failed call, an answer of another shape).
 */
export async function readNeedsYouSteps(
  options: { readonly signal?: AbortSignal } = {},
): Promise<NeedsYouSteps | null> {
  try {
    const response = await primaryFetch(NEEDS_YOU_STEPS_PATH, {
      method: "GET",
      ...(options.signal ? { signal: options.signal } : {}),
    });
    if (!response.ok) return null;
    return Option.getOrNull(decodeSteps(await response.json()));
  } catch {
    return null;
  }
}

/** A person's Done. Throws when the server could not be asked or answered something else. */
export async function markNeedsYouStepDone(id: string): Promise<NeedsYouStepDoneAnswer> {
  const response = await primaryFetch(NEEDS_YOU_STEP_DONE_PATH, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ id }),
  });
  if (!response.ok) throw new Error(`The server answered ${response.status}.`);
  const answer = decodeDone(await response.json());
  if (Option.isNone(answer)) throw new Error("The server's answer could not be read.");
  return answer.value;
}
