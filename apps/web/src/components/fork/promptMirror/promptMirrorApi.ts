/**
 * Fork (prompt mirror): the web app's prompt mirror call to its own server (the primary environment):
 * what a parent thread's open delegated tasks wait on. A thread on another environment has none.
 * Auth as the app's other HTTP calls (environments/primary/httpLayer.ts): the session cookie when
 * the page is served by that server, else the desktop's bearer token.
 */
import { PROMPT_MIRROR_PATH, PromptMirror, type ScopedThreadRef } from "@t3tools/contracts";
import * as Schema from "effect/Schema";

import { readDesktopPrimaryBearerToken } from "../../../environments/primary/desktopAuth";
import { resolvePrimaryEnvironmentHttpUrl } from "../../../environments/primary/target";
import { readPrimaryEnvironmentId } from "../../../state/environments";

const decodeMirror = Schema.decodeUnknownOption(PromptMirror);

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

async function primaryGet(
  path: string,
  searchParams: Record<string, string>,
  signal: AbortSignal | undefined,
): Promise<Response> {
  const url = resolvePrimaryEnvironmentHttpUrl(path, searchParams);
  const init = signal === undefined ? {} : { signal };
  if (sameOriginBrowserPrimary()) return fetch(url, { ...init, credentials: "include" });
  const token = await readDesktopPrimaryBearerToken();
  const headers = new Headers();
  if (token) headers.set("authorization", `Bearer ${token}`);
  return fetch(url, { ...init, headers, credentials: "omit" });
}

/** A read of the parent's cards. */
export type PromptMirrorRead =
  /** The thread is on another environment: this app cannot ask its server. */
  | { readonly type: "elsewhere" }
  /**
   * An older server without the route, a refused or failed call, an answer of another shape, or no
   * primary environment known yet (read again later: the thread may be on it).
   */
  | { readonly type: "failed" }
  | { readonly type: "read"; readonly mirror: PromptMirror };

export async function readPromptMirror(
  threadRef: ScopedThreadRef,
  options: { readonly signal?: AbortSignal } = {},
): Promise<PromptMirrorRead> {
  const primary = readPrimaryEnvironmentId();
  if (primary === null) return { type: "failed" };
  if (primary !== threadRef.environmentId) return { type: "elsewhere" };
  try {
    const response = await primaryGet(
      PROMPT_MIRROR_PATH,
      { threadId: threadRef.threadId },
      options.signal,
    );
    if (!response.ok) return { type: "failed" };
    const mirror = decodeMirror(await response.json());
    if (mirror._tag === "None" || mirror.value.threadId !== threadRef.threadId) {
      return { type: "failed" };
    }
    return { type: "read", mirror: mirror.value };
  } catch {
    return { type: "failed" };
  }
}
