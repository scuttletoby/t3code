import * as NodeFS from "node:fs";
try {
  NodeFS.readFileSync(process.argv[2]);
  console.log("READ as " + process.env.USERNAME);
} catch (e) {
  console.log(`no: ${e.code} as ${process.env.USERNAME}`);
}
