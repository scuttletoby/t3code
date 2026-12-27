import { describe, expect, it, vi } from "vite-plus/test";

import { entryScript, pageIsBusy, reloadForNewBuild } from "./liveWebReload";

const page = (hash: string) =>
  `<!doctype html><script>boot()</script><script type="module" crossorigin src="/assets/index-${hash}.js"></script>`;
const deps = (over: Partial<Parameters<typeof reloadForNewBuild>[0]> = {}) => {
  const kept = new Map<string, string>();
  return {
    loaded: entryScript(page("old")),
    fetchPage: async () => page("new"),
    busy: () => false,
    hidden: () => true,
    storage: {
      getItem: (key: string) => kept.get(key) ?? null,
      setItem: (key: string, value: string) => void kept.set(key, value),
    },
    reload: vi.fn(),
    ...over,
  };
};

const emptyBody = () => ({ [Symbol.dispose]: () => document.body.replaceChildren() });

describe("reloadForNewBuild", () => {
  it("reloads a background tab once when its server serves another build", async () => {
    const tab = deps();
    expect(await reloadForNewBuild(tab)).toBe(true);
    // Still the old build after the reload (a stale copy on the way): no loop.
    expect(await reloadForNewBuild(tab)).toBe(false);
    expect(tab.reload).toHaveBeenCalledTimes(1);
  });

  it("leaves the tab alone on the same build, in view, with work on it, or with the server away", async () => {
    for (const over of [
      { fetchPage: async () => page("old") },
      { hidden: () => false },
      { busy: () => true },
      { fetchPage: () => Promise.reject(new Error("restarting")) },
      { fetchPage: async () => "<html>another page</html>" },
      { loaded: null },
    ]) {
      const tab = deps(over);
      expect(await reloadForNewBuild(tab)).toBe(false);
      expect(tab.reload).not.toHaveBeenCalled();
    }
  });
});

describe("pageIsBusy", () => {
  it("sees unsaved work, typed text and an open dialog", () => {
    using _body = emptyBody();
    expect(pageIsBusy()).toBe(false);

    const guard = (event: Event) => event.preventDefault();
    window.addEventListener("beforeunload", guard);
    expect(pageIsBusy()).toBe(true);
    window.removeEventListener("beforeunload", guard);

    const answer = document.body.appendChild(document.createElement("textarea"));
    expect(pageIsBusy()).toBe(false);
    answer.value = "half an answer";
    expect(pageIsBusy()).toBe(true);
    answer.remove();

    const dialog = document.body.appendChild(document.createElement("div"));
    dialog.setAttribute("role", "dialog");
    expect(pageIsBusy()).toBe(true);
  });
});
