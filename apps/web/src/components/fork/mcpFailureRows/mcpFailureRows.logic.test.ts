// Fork (issue 2101): one "Needs attention" row per failed agent-config server, its projects listed.
import { ProjectId } from "@t3tools/contracts/baseSchemas";
import { describe, expect, it } from "vite-plus/test";

import { onePerServer, projectsOf } from "./mcpFailureRows.logic";

const app = ProjectId.make("project-app");
const site = ProjectId.make("project-site");
const checkouts = new Map([
  [app, { label: "app" }],
  [site, { label: "site" }],
]);
const row = (
  name: string,
  definedBy: "agent" | "project" | "settings",
  projectId: ProjectId | null,
  instanceId = "codex",
) => ({ instanceId, name, definedBy, projectId, canDisable: true });

describe("MCP Needs attention rows", () => {
  it("shows one global agent server failing in several projects once, with its projects", () => {
    const signIn = { threadId: "thread-2" };
    const reported = [
      row("global_mcp", "agent", null),
      { ...row("global_mcp", "agent", app), signIn },
      row("global_mcp", "agent", site),
      // Another provider instance, one project only, and T3-supplied servers keep their rows.
      row("global_mcp", "agent", app, "claude"),
      row("docs_mcp", "project", app),
      row("docs_mcp", "project", site),
      row("search_mcp", "settings", null),
    ];
    const failures = onePerServer(reported);
    expect(reported).toHaveLength(7);
    expect(
      failures.map(({ instanceId, name, projectId }) => [instanceId, name, projectId]),
    ).toEqual([
      ["codex", "global_mcp", null],
      ["claude", "global_mcp", app],
      ["codex", "docs_mcp", app],
      ["codex", "docs_mcp", site],
      ["codex", "search_mcp", null],
    ]);
    expect(failures[0]).toMatchObject({ signIn });
    const label = (name: string, instanceId: string, definedBy: "agent" | "project") =>
      projectsOf(failures, checkouts, name, instanceId, definedBy);
    expect(label("global_mcp", "codex", "agent")).toBe("no project, app, site");
    expect([label("global_mcp", "claude", "agent"), label("docs_mcp", "codex", "project")]).toEqual(
      [null, null],
    );
  });
});
