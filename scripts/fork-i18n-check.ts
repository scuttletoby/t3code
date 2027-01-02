// oxlint-disable effecttsgo/node-builtin-import -- It only reads the program's name.
// Fork: upstream's i18n-check.ts imports this, and imports run first. Run as the program, its check is
// done here, upstream's language files and the fork's own texts together (fork-i18n.ts), and it ends here.
import * as NodePath from "node:path";

import { check } from "./fork-i18n.ts";

if (NodePath.basename(process.argv[1] ?? "") === "i18n-check.ts") {
  await check(process.argv.slice(2));
  process.exit();
}
