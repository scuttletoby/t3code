// oxlint-disable-next-line effecttsgo/node-builtin-import -- Unbundled Node and the server build read both files as text.
import * as NodeFS from "node:fs";

declare const __T3CODE_PI_MCP_EXTENSION__: string;

const FOLDER_IMPORT = 'import { folderGuard } from "./forkFolderExtension.ts";\n';

/** mcpExtension.ts with forkFolderExtension.ts in it, as Pi loads one file without T3's sources. */
export function piExtensionText() {
  const read = (name: string) =>
    NodeFS.readFileSync(new URL(name, import.meta.url), "utf8").replaceAll("\r\n", "\n");
  const main = read("./mcpExtension.ts");
  if (!main.includes(FOLDER_IMPORT))
    throw new Error("mcpExtension.ts does not import the folder guard");
  const shared = new Set(main.split("\n").filter((line) => /^import .*;$/.test(line)));
  const guard = read("./forkFolderExtension.ts")
    .split("\n")
    .filter((line) => !shared.has(line))
    .join("\n")
    .replace(/^export /gm, "");
  return main.replace(FOLDER_IMPORT, "") + "\n" + guard;
}

/** For the server's build, which puts the text in the bundle. */
export const piExtensionDefine = (): Record<string, string> => ({
  __T3CODE_PI_MCP_EXTENSION__: JSON.stringify(piExtensionText()),
});

// Unbundled Node has no such build step, so mcpExtensionSource.ts finds the same text here.
if (typeof __T3CODE_PI_MCP_EXTENSION__ !== "string")
  Object.assign(globalThis, { ["__T3CODE_PI_MCP_EXTENSION__"]: piExtensionText() });
