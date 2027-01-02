// Written by scripts/fork-i18n.ts: every area's ja texts, in one chunk.
export default Object.assign(
  {},
  ...Object.values(import.meta.glob<object>("./*/ja.json", { eager: true, import: "default" })),
) as object;
