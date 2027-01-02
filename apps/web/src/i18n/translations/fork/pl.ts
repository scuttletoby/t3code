// Written by scripts/fork-i18n.ts: every area's pl texts, in one chunk.
export default Object.assign(
  {},
  ...Object.values(import.meta.glob<object>("./*/pl.json", { eager: true, import: "default" })),
) as object;
