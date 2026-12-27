import { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { markRunsNewestBuild } from "@t3tools/contracts/rpc";
import { type ServerConfig } from "@t3tools/contracts/server";
import type { ServerUpdateState } from "@t3tools/client-runtime/state/server";
import { describe, expect, it } from "vite-plus/test";

import {
  type ServerUpdateMachine,
  serverUpdatesNeedYou,
  serverUpdatesTitle,
} from "./serverUpdates.logic";

const laptop = EnvironmentId.make("laptop");
const server = EnvironmentId.make("server");
const APP = "0.1.14";

type Capabilities = Pick<ServerConfig, "environment">["environment"]["capabilities"];

const config = (
  environmentId: EnvironmentId,
  serverVersion: string,
  capabilities: Partial<Capabilities> = { serverSelfUpdate: "boot-service" },
): Pick<ServerConfig, "environment"> => ({
  environment: {
    environmentId,
    label: "unused",
    platform: { os: "linux", arch: "x64" },
    serverVersion,
    capabilities: { repositoryIdentity: true, ...capabilities },
  },
});

const idle: ServerUpdateState = { status: "idle" };

const machine = (
  environmentId: EnvironmentId,
  label: string,
  serverVersion: string,
  overrides: Partial<ServerUpdateMachine> = {},
): ServerUpdateMachine => ({
  environmentId,
  label,
  connected: true,
  serverConfig: config(environmentId, serverVersion),
  state: idle,
  ...overrides,
});

describe("serverUpdatesNeedYou", () => {
  it("lists each connected machine whose server is behind this app, in the order given", () => {
    const view = serverUpdatesNeedYou(
      [machine(server, "Server", "0.1.12"), machine(laptop, "Laptop", APP)],
      APP,
    );
    expect(view).toEqual({
      rows: [
        {
          environmentId: server,
          machineLabel: "Server",
          kind: "behind",
          serverVersion: "0.1.12",
          targetVersion: APP,
          route: "here",
          step: `Update it from here; Server restarts its server on ${APP}.`,
          state: null,
        },
      ],
    });
  });

  it("lists nothing for a server on this app's version, ahead of it, or with no newer build", () => {
    expect(
      serverUpdatesNeedYou(
        [
          machine(server, "Server", APP),
          machine(laptop, "Laptop", "0.1.15"),
          machine(EnvironmentId.make("mac"), "Mac", "0.1.12", {
            serverConfig: markRunsNewestBuild(config(EnvironmentId.make("mac"), "0.1.12")),
          }),
        ],
        APP,
      ).rows,
    ).toEqual([]);
  });

  it("says how a machine that cannot update itself, or whose desktop app holds it, is updated", () => {
    const view = serverUpdatesNeedYou(
      [
        machine(server, "Server", "0.1.12", {
          serverConfig: config(server, "0.1.12", { serverInstallation: { kind: "npx" } }),
        }),
        machine(laptop, "Laptop", "0.1.12", {
          serverConfig: config(laptop, "0.1.12", { serverSelfUpdate: "desktop-managed" }),
        }),
      ],
      APP,
    );
    expect(view.rows.map(({ route, step }) => ({ route, step }))).toEqual([
      {
        route: "manual",
        step: "It cannot update itself: copy the command, run it on Server, then restart t3 there.",
      },
      {
        route: "desktop-app",
        step: "Update the T3 Code desktop app on Laptop; its server updates with it.",
      },
    ]);
  });

  it("updates a desktop-managed server from here when its desktop app takes the update", () => {
    const view = serverUpdatesNeedYou(
      [
        machine(laptop, "Laptop", "0.1.12", {
          serverConfig: config(laptop, "0.1.12", {
            serverSelfUpdate: "desktop-managed",
            desktopAppUpdate: true,
          }),
        }),
      ],
      APP,
    );
    expect(view.rows.map((row) => row.route)).toEqual(["here"]);
  });

  it("keeps a failed update listed (a dismissed banner does not hide it) until the server reaches it", () => {
    const failed: ServerUpdateState = {
      status: "failed",
      stage: "installing",
      fromVersion: "0.1.12",
      targetVersion: APP,
      message: "Disk full.",
    };
    const stillBehind = serverUpdatesNeedYou(
      [machine(server, "Server", "0.1.12", { state: failed })],
      APP,
    );
    expect(stillBehind.rows).toEqual([
      expect.objectContaining({ kind: "failed", targetVersion: APP, state: failed }),
    ]);
    const reachedOtherwise = serverUpdatesNeedYou(
      [machine(server, "Server", APP, { state: failed })],
      APP,
    );
    expect(reachedOtherwise.rows).toEqual([]);
  });

  it("shows a running update with its own target and no step to take", () => {
    const running: ServerUpdateState = {
      status: "running",
      stage: "downloading",
      fromVersion: "0.1.12",
      targetVersion: "0.1.13",
    };
    const view = serverUpdatesNeedYou(
      [machine(server, "Server", "0.1.12", { state: running })],
      APP,
    );
    expect(view.rows).toEqual([
      expect.objectContaining({
        kind: "running",
        targetVersion: "0.1.13",
        step: "Server is updating to 0.1.13.",
        state: running,
      }),
    ]);
  });

  it("lists nothing for a machine not connected now, or whose config or update state has not arrived", () => {
    const view = serverUpdatesNeedYou(
      [
        machine(server, "Server", "0.1.12", { connected: false }),
        machine(laptop, "Laptop", "0.1.12", { serverConfig: null }),
        machine(EnvironmentId.make("desk"), "Desk", "0.1.12", { state: undefined }),
      ],
      APP,
    );
    expect(view.rows).toEqual([]);
  });
});

describe("serverUpdatesTitle", () => {
  it("counts the rows", () => {
    const one = serverUpdatesNeedYou([machine(server, "Server", "0.1.12")], APP).rows;
    expect(serverUpdatesTitle(one)).toBe("1 T3 update on your machines");
    expect(serverUpdatesTitle([...one, ...one])).toBe("2 T3 updates on your machines");
  });
});
