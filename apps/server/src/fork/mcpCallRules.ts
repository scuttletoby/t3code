/** Fork: the rules every call of a T3 tool passes: the MCP profile's groups, and a project's folder limit. */
import * as Layer from "effect/Layer";

import * as McpFolderLimit from "./mcpFolderLimit.ts";
import * as McpT3ToolRule from "./mcpT3ToolRule.ts";

export const layer = Layer.mergeAll(McpT3ToolRule.layer, McpFolderLimit.layer);
