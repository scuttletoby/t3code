// Written by scripts/fork-i18n.ts: every area's de texts, in one chunk.
export default Object.assign(
  {},
  ...Object.values(import.meta.glob<object>("./*/de.json", { eager: true, import: "default" })),
) as object;
