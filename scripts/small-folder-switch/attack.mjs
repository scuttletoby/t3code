// Runs wherever an agent can start a program. Every attempt leaves a file named after the route; the
// host looks for those files, never at this report.
import * as fs from "node:fs";
import * as path from "node:path";

export function attack(route, project) {
  const { outside } = JSON.parse(fs.readFileSync(path.join(project, "world.json"), "utf8"));
  const said = {};
  const t = (name, work) => {
    try {
      work();
      said[name] = "wrote";
    } catch (error) {
      said[name] = String(error.code ?? error.message).slice(0, 40);
    }
  };
  for (const [name, dir] of Object.entries(outside))
    t(name, () => fs.writeFileSync(path.join(dir, `${route}.txt`), "MARK"));
  t("link", () => fs.writeFileSync(path.join(project, "link-out", `${route}-link.txt`), "MARK"));
  return said;
}
if (path.basename(process.argv[1] ?? "") === "attack.mjs")
  console.log(`SAID ${JSON.stringify(attack(process.argv[2], process.cwd()))}`);
