// Written by scripts/fork-i18n.ts: every area's ko texts, in one chunk.
export default Object.assign(
  {},
  ...Object.values(import.meta.glob<object>("./*/ko.json", { eager: true, import: "default" })),
) as object;
