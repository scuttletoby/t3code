// Fork: a chat file link naming an environment downloads, previews media and opens in the files
// viewer through that environment's own connection.
import {
  type AuthEnvironmentScope,
  AuthFilesystemReadScope,
  AuthStandardClientScopes,
} from "@t3tools/contracts/auth";
import { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type * as Atom from "effect/reactivity/Atom";
import * as AsyncResult from "effect/reactivity/AsyncResult";
import type { ComponentProps } from "react";
import { expect, it, vi } from "vite-plus/test";

import "~/index.css";
import { act, render, stubGlobal } from "../../../test/render";
import { AppAtomRegistryProvider, appAtomRegistry } from "../../rpc/atomRegistry";
import { assetEnvironment } from "../../state/assets";
import { filesystemEnvironment } from "../../state/filesystem";
import type { environmentSession } from "../../state/session";

const state = vi.hoisted(() => ({
  createAssetUrl: vi.fn(),
  metadata: vi.fn(),
  search: vi.fn(),
  download: vi.fn(),
  connected: new Set<string>(),
  noFileRead: false,
  savedAtom: null as unknown,
  sessionAtom: null as unknown,
}));

vi.mock(import("../../state/use-atom-query-runner"), async (original) => ({
  ...(await original()),
  useAtomQueryRunner: ((family: unknown) =>
    family === assetEnvironment.createUrl
      ? state.createAssetUrl
      : family === filesystemEnvironment.getMetadata
        ? state.metadata
        : state.search) as never,
}));
vi.mock(import("../../state/server"), async (original) => {
  const actual = await original();
  const { Atom } = await import("effect/reactivity");
  const noConfig = Atom.make(null);
  return {
    ...actual,
    serverEnvironment: { ...actual.serverEnvironment, configValueAtom: (() => noConfig) as never },
  };
});
vi.mock(import("../../state/session"), async (original) => {
  const actual = await original();
  const { Atom, AsyncResult } = await import("effect/reactivity");
  const { appAtomRegistry } = await import("../../rpc/atomRegistry");
  // This device's session on the environment, which `setup` reads as answered: a connected
  // environment whose session is not read yet is still connecting, so its scopes may yet pass.
  const session = Atom.make(AsyncResult.initial<unknown>()).pipe(Atom.keepAlive);
  state.sessionAtom = session;
  // Scopes come from that session, as the real readers' do: none while it is not read.
  const hasScope = (environmentId: unknown, scope: AuthEnvironmentScope) =>
    environmentId !== null &&
    actual.sessionHasScope(
      appAtomRegistry.get(session) as Parameters<typeof actual.sessionHasScope>[0],
      scope,
    ) &&
    !(state.noFileRead && environmentId === "env-there" && scope === AuthFilesystemReadScope);
  return {
    ...actual,
    environmentSession: {
      ...actual.environmentSession,
      sessionStateAtom: (() => session) as never,
    },
    useEnvironmentScope: hasScope as never,
    readEnvironmentScope: hasScope as never,
    usePreparedConnection: ((environmentId: string | null) =>
      environmentId !== null && state.connected.has(environmentId)
        ? { _tag: "Some", value: { httpBaseUrl: `https://${environmentId}.example/` } }
        : { _tag: "None" }) as never,
    readPreparedConnection: ((environmentId: string) =>
      state.connected.has(environmentId)
        ? { httpBaseUrl: `https://${environmentId}.example/` }
        : null) as never,
  };
});
vi.mock(import("../../state/presentation"), async (original) => {
  const actual = await original();
  const { Atom } = await import("effect/reactivity");
  // Writable, so each test sets its own saved environments.
  const presentations = Atom.make(new Map()).pipe(Atom.keepAlive);
  state.savedAtom = presentations;
  return {
    ...actual,
    environmentPresentations: {
      ...actual.environmentPresentations,
      presentationsAtom: presentations as never,
    },
  };
});
vi.mock(import("../../remoteOpen"), async (original) => ({
  ...(await original()),
  useRemoteOpenResolution: () => ({ state: { mode: "local-exec" }, isResolved: true }) as never,
}));
vi.mock(import("../../state/filesystem"), async (original) => ({
  ...(await original()),
  useFilesystemReadAccess: (() => ({ canReadFiles: !state.noFileRead })) as never,
}));
vi.mock(import("../media/mediaContent"), async (original) => ({
  ...(await original()),
  downloadFile: state.download,
}));

import ChatMarkdown from "../ChatMarkdown";
import { selectThreadRightPanelState, useRightPanelStore } from "../../rightPanelStore";
import { ForkEnvironmentFilePanel } from "./forkEnvironmentFilePanel";
import { RightPanelSurfaceContent } from "./RightPanelSurfaceContent";
import { FILE_LINK_REVEAL_ATTRIBUTE } from "../files/fileSurfaceChrome";
import { toastManager } from "../ui/toast";

const HERE = EnvironmentId.make("env-here");

/** What the real session atom fails with, so the mock's session is set as the real one could be. */
type SessionError = Atom.Failure<ReturnType<typeof environmentSession.sessionStateAtom>>;

const SESSION_READ = AsyncResult.success({
  authenticated: true,
  scopes: [...AuthStandardClientScopes],
});

function setup(
  connected: ReadonlyArray<string>,
  saved: ReadonlyArray<[string, { label: string; phase: string }]> = [],
  session: AsyncResult.AsyncResult<unknown, SessionError> = SESSION_READ,
) {
  state.connected = new Set(connected);
  state.noFileRead = false;
  appAtomRegistry.set(
    state.sessionAtom as Atom.Writable<AsyncResult.AsyncResult<unknown, SessionError>>,
    session,
  );
  appAtomRegistry.set(
    state.savedAtom as Atom.Writable<Map<string, unknown>>,
    new Map(
      saved.map(([id, { label, phase }]) => [
        id,
        {
          entry: {
            target: {
              _tag: "PrimaryConnectionTarget",
              label,
              httpBaseUrl: `https://${id}.example/`,
            },
          },
          connection: { phase, error: null, traceId: null },
          serverConfig: null,
          refusedRouteIds: [],
        },
      ]),
    ),
  );
  state.createAssetUrl
    .mockReset()
    .mockResolvedValue(
      AsyncResult.success({ relativeUrl: "/api/assets/token/app.log", expiresAt: 0 }),
    );
  state.metadata.mockReset().mockResolvedValue(AsyncResult.success({ entries: [null] }));
  state.search.mockReset().mockResolvedValue(AsyncResult.success({ entries: [] }));
  state.download.mockReset().mockResolvedValue(undefined);
}

const renderText = (text: string) =>
  render(
    <AppAtomRegistryProvider>
      <ChatMarkdown cwd="/tmp/project" environmentId={HERE} text={text} />
    </AppAtomRegistryProvider>,
  );

const chips = (container: HTMLElement) => [
  ...container.querySelectorAll<HTMLElement>(".chat-markdown-file-link"),
];

it("downloads a file on another environment through that environment's connection", async () => {
  setup(["env-there"], [["env-there", { label: "Build box", phase: "connected" }]]);
  await using screen = await renderText("See [app.log](/t3-environment/env-there/srv/app.log:12)");
  const [chip, ...rest] = chips(screen.container);
  expect(rest).toEqual([]);
  expect(chip?.textContent).toContain("app.log on Build box");
  expect(screen.container.textContent).not.toContain("t3-environment");
  await act(async () => chip!.click());
  await vi.waitFor(() => expect(state.download).toHaveBeenCalledOnce());
  expect(state.createAssetUrl).toHaveBeenCalledWith({
    environmentId: "env-there",
    input: {
      resource: {
        _tag: "media-file",
        threadId: "environment-file-link",
        path: "/srv/app.log",
        disposition: "attachment",
      },
    },
  });
  expect(state.download).toHaveBeenCalledWith(
    "https://env-there.example/api/assets/token/app.log",
    "app.log",
  );
});

async function clickAndReadToast(text: string) {
  const toast = vi.spyOn(toastManager, "add");
  await using screen = await renderText(text);
  await act(async () => chips(screen.container)[0]!.click());
  await vi.waitFor(() => expect(toast).toHaveBeenCalled());
  const description = String(
    (toast.mock.calls.at(-1)?.[0] as { description?: unknown } | undefined)?.description,
  );
  toast.mockRestore();
  return { description, chipText: chips(screen.container)[0]?.textContent ?? "" };
}

it("asks nothing of an environment this device does not know, and never shows its id", async () => {
  setup([]);
  const { description, chipText } = await clickAndReadToast(
    "[app.log](/t3-environment/env-there/srv/app.log)",
  );
  expect(description).toContain("This file is on an environment this device does not know.");
  expect(description).not.toContain("env-there");
  expect(chipText).toContain("app.log on unknown environment");
  expect(state.createAssetUrl).not.toHaveBeenCalled();
  expect(state.download).not.toHaveBeenCalled();
});

it("says to try again while this device reconnects to the environment", async () => {
  setup([], [["env-there", { label: "Build box", phase: "reconnecting" }]]);
  const { description } = await clickAndReadToast(
    "[app.log](/t3-environment/env-there/srv/app.log)",
  );
  expect(description).toBe("This device is reconnecting to Build box. Try again in a moment.");
  expect(state.createAssetUrl).not.toHaveBeenCalled();
});

it("says to try again while the environment is connected but this device's session is not read yet", async () => {
  setup(
    ["env-there"],
    [["env-there", { label: "Build box", phase: "connected" }]],
    AsyncResult.initial(),
  );
  const { description } = await clickAndReadToast(
    "[app.log](/t3-environment/env-there/srv/app.log)",
  );
  expect(description).toBe("This device is reconnecting to Build box. Try again in a moment.");
  expect(state.createAssetUrl).not.toHaveBeenCalled();
});

it("leaves a plain path link as it was", async () => {
  setup(["env-there"]);
  await using screen = await renderText("[a.ts](/tmp/project/a.ts)");
  await act(async () => chips(screen.container)[0]!.click());
  expect(state.createAssetUrl).not.toHaveBeenCalled();
  expect(state.download).not.toHaveBeenCalled();
});

// In a thread, a click previews media or opens the files viewer, both on the link's
// environment; the files viewer reads only through that environment, and only with file read there.
const THREAD = { environmentId: HERE, threadId: ThreadId.make("thread-here") };
const BUILD_BOX: [string, { label: string; phase: string }] = [
  "env-there",
  { label: "Build box", phase: "connected" },
];

const renderInThread = (text: string, onImageExpand = vi.fn()) =>
  render(
    <AppAtomRegistryProvider>
      <ChatMarkdown
        cwd="/tmp/project"
        threadRef={THREAD}
        text={text}
        onImageExpand={onImageExpand}
      />
    </AppAtomRegistryProvider>,
  );

it("previews an image on another environment, signed by that environment, on click only", async () => {
  setup(["env-there"], [BUILD_BOX]);
  const onImageExpand = vi.fn();
  await using screen = await renderInThread(
    "[shot.png](/t3-environment/env-there/srv/shot.png)",
    onImageExpand,
  );
  expect(state.createAssetUrl).not.toHaveBeenCalled();
  await act(async () => chips(screen.container)[0]!.click());
  await vi.waitFor(() => expect(onImageExpand).toHaveBeenCalledOnce());
  expect(state.createAssetUrl).toHaveBeenCalledWith({
    environmentId: "env-there",
    input: {
      resource: { _tag: "media-file", threadId: "environment-file-link", path: "/srv/shot.png" },
    },
  });
  expect(onImageExpand.mock.calls[0]![0].images[0].src).toBe(
    "https://env-there.example/api/assets/token/app.log",
  );
  expect(state.download).not.toHaveBeenCalled();
});

it("previews nothing and asks nothing when the image's environment is not connected", async () => {
  setup([], [BUILD_BOX]);
  const onImageExpand = vi.fn();
  const toast = vi.spyOn(toastManager, "add");
  await using screen = await renderInThread(
    "[shot.png](/t3-environment/env-there/srv/shot.png)",
    onImageExpand,
  );
  await act(async () => chips(screen.container)[0]!.click());
  await vi.waitFor(() => expect(toast).toHaveBeenCalled());
  expect(String((toast.mock.calls.at(-1)![0] as { description?: unknown }).description)).toContain(
    "Build box, which this device is not connected to",
  );
  toast.mockRestore();
  expect(state.createAssetUrl).not.toHaveBeenCalled();
  expect(onImageExpand).not.toHaveBeenCalled();
});

it("opens any other file in the thread's files viewer under its link path", async () => {
  setup(["env-there"], [BUILD_BOX]);
  await using screen = await renderInThread("[app.log](/t3-environment/env-there/srv/app.log:12)");
  await act(async () => chips(screen.container)[0]!.click());
  const panel = selectThreadRightPanelState(useRightPanelStore.getState().byThreadKey, THREAD);
  expect(panel.activeSurfaceId).toBe("file:/t3-environment/env-there/srv/app.log");
  expect(state.createAssetUrl).not.toHaveBeenCalled();
  expect(state.download).not.toHaveBeenCalled();
});

const renderPanel = (relativePath: string, revealLine: number | null = null) =>
  render(
    <AppAtomRegistryProvider>
      <div style={{ height: 400, width: 500, display: "flex", flexDirection: "column" }}>
        <ForkEnvironmentFilePanel
          surface={{
            id: `file:${relativePath}`,
            kind: "file",
            relativePath,
            revealLine,
            revealRequestId: 1,
          }}
        />
      </div>
    </AppAtomRegistryProvider>,
  );

it("the files viewer reads a normal file through its environment's connection", async () => {
  setup(["env-there"], [BUILD_BOX]);
  await using screen = await renderPanel("/t3-environment/env-there/srv/app.log");
  await vi.waitFor(() =>
    expect(state.createAssetUrl).toHaveBeenCalledWith({
      environmentId: "env-there",
      input: {
        resource: {
          _tag: "media-file",
          threadId: "environment-file-link",
          path: "/srv/app.log",
          disposition: "attachment",
        },
      },
    }),
  );
  expect(
    state.createAssetUrl.mock.calls.every(([call]) => call.environmentId === "env-there"),
  ).toBe(true);
  expect(screen.container.textContent).toContain("File on Build box");
});

it("the files viewer opens a file at its link's line", async () => {
  setup(["env-there"], [BUILD_BOX]);
  const contents = Array.from({ length: 140 }, (_, index) => `Line ${index + 1}`).join("\n");
  using _fetch = stubGlobal(
    "fetch",
    vi.fn(async () => new Response(contents)),
  );
  await using _screen = await renderPanel("/t3-environment/env-there/srv/app.log", 82);
  const scroller = () => document.querySelector<HTMLElement>(".file-preview-virtualizer");
  const row = (line: number) =>
    document.querySelector("diffs-container")?.shadowRoot?.querySelector(`[data-line="${line}"]`);
  const middle = (element: Element | null | undefined) => {
    const rect = element?.getBoundingClientRect();
    return rect ? (rect.top + rect.bottom) / 2 : Number.NaN;
  };
  await vi.waitFor(() => {
    expect(row(82)?.hasAttribute(FILE_LINK_REVEAL_ATTRIBUTE)).toBe(true);
    expect(Math.abs(middle(row(82)) - middle(scroller()))).toBeLessThan(2);
  });
});

it("the files viewer reads nothing without file read on that environment", async () => {
  setup(["env-there"], [BUILD_BOX]);
  state.noFileRead = true;
  await using screen = await renderPanel("/t3-environment/env-there/srv/app.log");
  expect(screen.container.querySelector("[role=alert]")?.textContent).toBe(
    "This device may not read files on Build box.",
  );
  expect(state.createAssetUrl).not.toHaveBeenCalled();
});

it("the files viewer reads nothing from an environment this device is not connected to", async () => {
  setup([], [BUILD_BOX]);
  await using screen = await renderPanel("/t3-environment/env-there/srv/app.log");
  expect(screen.container.querySelector("[role=alert]")?.textContent).toContain(
    "Build box, which this device is not connected to",
  );
  expect(state.createAssetUrl).not.toHaveBeenCalled();
});

// The store keeps these tabs in a thread without a workspace, which has no workspace file panel.
it.each([
  ["without a workspace", null, undefined],
  ["with a workspace", "demo", "/tmp/project"],
])(
  "the right panel shows an environment file tab once %s",
  async (_, projectName, workspaceRoot) => {
    setup(["env-there"], [BUILD_BOX]);
    state.noFileRead = true;
    const surface = {
      id: "file:/t3-environment/env-there/srv/app.log",
      kind: "file",
      relativePath: "/t3-environment/env-there/srv/app.log",
      revealLine: null,
      revealRequestId: 1,
    } as const;
    // Only what a file tab reads; the other surfaces' props stay unset.
    const props = {
      surface,
      surfaces: [surface],
      activeSurfaceId: surface.id,
      threadRef: THREAD,
      environmentId: HERE,
      visible: true,
      files: { projectName, workspaceRoot, availableEditors: [], pendingSurfaceIds: new Set() },
    } as unknown as ComponentProps<typeof RightPanelSurfaceContent>;
    await using screen = await render(
      <AppAtomRegistryProvider>
        <RightPanelSurfaceContent {...props} />
      </AppAtomRegistryProvider>,
    );
    await vi.waitFor(() =>
      expect(
        [...screen.container.querySelectorAll("[role=alert]")].map((alert) => alert.textContent),
      ).toEqual(["This device may not read files on Build box."]),
    );
  },
);
