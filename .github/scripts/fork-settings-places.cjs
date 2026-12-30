// The report checkout is sparse. Read the two Contents API responses as data.
// Pages that move as a unit need no per-row assignments.
const { readFileSync } = require("node:fs");
function missingPlaces(registry, places) {
  const missing = new Set();
  let count = 0;
  for (const [, id, page] of registry.matchAll(
    /\bid:\s*"([\w-]+)"[^{}]*?\bto:\s*"\/settings\/([\w-]+)"/g,
  )) {
    if (!Object.hasOwn(places, page)) continue;
    count++;
    if (!Object.values(places[page]).some((ids) => ids.includes(id))) {
      missing.add("/settings/" + page + "#" + id);
    }
  }
  if (!count) throw new Error("No settings found on the split pages");
  return [...missing].sort();
}

module.exports = { missingPlaces };

if (require.main === module) {
  const [registry, assignments] = JSON.parse(readFileSync(0, "utf8")).map(({ content }) =>
    Buffer.from(content, "base64").toString("utf8"),
  );
  const places = JSON.parse(assignments);
  const missing = missingPlaces(registry, places);
  if (missing.length) {
    console.log("Assign these new settings to subjects in the web settings row list.\n");
    for (const address of missing) console.log("- `" + address + "`");
  }
}
