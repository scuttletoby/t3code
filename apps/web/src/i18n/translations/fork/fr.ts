// Written by scripts/fork-i18n.ts: every area's fr texts, in one chunk.
export default Object.assign(
  {},
  ...Object.values(import.meta.glob<object>("./*/fr.json", { eager: true, import: "default" })),
) as object;
