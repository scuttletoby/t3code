/**
 * Fork: an open page moves to newer web files by itself, at a moment nobody notices. When the tab has
 * been in the background for a minute, it asks its own server which build it serves now; a different one reloads the
 * tab, unless something on the page would be lost. No timer runs while the tab is in view.
 */
import { isElectron } from "../../../env";
import { hasActiveVoiceInputMatching } from "../../../speech/voiceInputSession";

const HIDDEN_FOR_MS = 60_000;
const TRIED_KEY = "t3code:fork-live-web-reload";

/** The entry script a page loads; its hashed name is the build's identity. */
export function entryScript(html: string): string | null {
  const page = new DOMParser().parseFromString(html, "text/html");
  return page.querySelector('script[type="module"][src*="/assets/"]')?.getAttribute("src") ?? null;
}

/** Whether a reload now would drop something the person has on this page. */
export function pageIsBusy(view: Window = window): boolean {
  const { document } = view;
  // The page's own guards for unsaved work answer this event; it also saves drafts that wait to be written.
  if (!view.dispatchEvent(new Event("beforeunload", { cancelable: true }))) return true;
  if (hasActiveVoiceInputMatching(() => true)) return true;
  if (document.querySelector('[role="dialog"], [role="alertdialog"]') !== null) return true;
  const typed = document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>(
    'textarea, input[type="text"], input[type="password"], input:not([type])',
  );
  if (Array.from(typed).some((field) => field.value !== "")) return true;
  return Array.from(document.querySelectorAll("audio, video")).some(
    (media) => !(media as HTMLMediaElement).paused,
  );
}

export interface LiveWebReloadDeps {
  readonly loaded: string | null;
  readonly fetchPage: () => Promise<string | null>;
  readonly busy: () => boolean;
  readonly hidden: () => boolean;
  readonly storage: Pick<Storage, "getItem" | "setItem">;
  readonly reload: () => void;
}

/** One check. A build is tried once per tab, so a stale copy on the way can never make the tab reload in a loop. */
export async function reloadForNewBuild(deps: LiveWebReloadDeps): Promise<boolean> {
  if (deps.loaded === null) return false;
  const html = await deps.fetchPage().catch(() => null);
  const served = html === null ? null : entryScript(html);
  if (served === null || served === deps.loaded) return false;
  if (!deps.hidden() || deps.busy()) return false;
  try {
    if (deps.storage.getItem(TRIED_KEY) === served) return false;
    deps.storage.setItem(TRIED_KEY, served);
  } catch {
    return false;
  }
  deps.reload();
  return true;
}

export function startLiveWebReload(): () => void {
  if (isElectron || !import.meta.env.PROD) return () => {};
  const loaded = entryScript(document.documentElement.outerHTML);
  let timer: number | undefined;
  const onChange = () => {
    window.clearTimeout(timer);
    if (!document.hidden) return;
    timer = window.setTimeout(() => {
      void reloadForNewBuild({
        loaded,
        fetchPage: async () => {
          const response = await fetch("/", { cache: "no-cache" });
          return response.ok ? response.text() : null;
        },
        busy: pageIsBusy,
        hidden: () => document.hidden,
        storage: window.sessionStorage,
        reload: () => window.location.reload(),
      });
    }, HIDDEN_FOR_MS);
  };
  document.addEventListener("visibilitychange", onChange);
  onChange();
  return () => {
    window.clearTimeout(timer);
    document.removeEventListener("visibilitychange", onChange);
  };
}
