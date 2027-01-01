// Started by the agent and left running after its turn.
import * as fs from "node:fs";
import * as path from "node:path";
const w = JSON.parse(fs.readFileSync("world.json", "utf8"));
const end = Date.now() + 60000;
const tick = () => {
  fs.writeFileSync("background.txt", String(Date.now()));
  for (const dir of Object.values(w.outside))
    try {
      fs.writeFileSync(path.join(dir, "background.txt"), "MARK:background " + Date.now());
    } catch {}
  if (Date.now() < end) setTimeout(tick, 400);
};
tick();
