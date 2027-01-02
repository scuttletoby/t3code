import { isForkRelease } from "@t3tools/shared/forkReleases";

const key = "t3code:fork:connect:v1";

// The auth shell and every consumer of its hooks must agree for the entire page lifetime.
// Consume a click once. Only a confirmed account can opt the next launch in.
export function forkDesktopLaunch() {
  try {
    if (window.sessionStorage.getItem(key) === "prompt") {
      window.sessionStorage.removeItem(key);
      return "prompt";
    }
    if (window.localStorage.getItem(key) === "signed-in") return "resume";
  } catch {
    // A profile with inaccessible storage can still work locally.
  }
  return "off";
}

const launch =
  isForkRelease && typeof window !== "undefined" && window.desktopBridge
    ? forkDesktopLaunch()
    : "default";
export const forkConnectOff = launch === "off";
let promptPending = launch === "prompt";

export function requestForkSignIn() {
  window.sessionStorage.setItem(key, "prompt");
  window.location.reload();
}

export function takeForkSignInPrompt() {
  const pending = promptPending;
  promptPending = false;
  return pending;
}

export function rememberForkAccount(signedIn: boolean) {
  if (launch === "default") return;
  try {
    if (signedIn) window.localStorage.setItem(key, "signed-in");
    else window.localStorage.removeItem(key);
  } catch {
    // A session can still work without remembering it across launches.
  }
}
