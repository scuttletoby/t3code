// Written by scripts/fork-i18n.ts: every area's zh texts, in one chunk.
export default Object.assign(
  {},
  ...Object.values(import.meta.glob<object>("./*/zh.json", { eager: true, import: "default" })),
) as object;
