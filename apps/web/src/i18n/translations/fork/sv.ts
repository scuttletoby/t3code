// Written by scripts/fork-i18n.ts: every area's sv texts, in one chunk.
export default Object.assign(
  {},
  ...Object.values(import.meta.glob<object>("./*/sv.json", { eager: true, import: "default" })),
) as object;
