// Written by scripts/fork-i18n.ts: every area's pt-BR texts, in one chunk.
export default Object.assign(
  {},
  ...Object.values(import.meta.glob<object>("./*/pt-BR.json", { eager: true, import: "default" })),
) as object;
