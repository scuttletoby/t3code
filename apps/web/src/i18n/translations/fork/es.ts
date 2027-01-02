// Written by scripts/fork-i18n.ts: every area's es texts, in one chunk.
export default Object.assign(
  {},
  ...Object.values(import.meta.glob<object>("./*/es.json", { eager: true, import: "default" })),
) as object;
