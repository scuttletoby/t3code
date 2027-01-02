// Written by scripts/fork-i18n.ts: every area's ru texts, in one chunk.
export default Object.assign(
  {},
  ...Object.values(import.meta.glob<object>("./*/ru.json", { eager: true, import: "default" })),
) as object;
