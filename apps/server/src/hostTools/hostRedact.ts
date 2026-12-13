// Fork only (host tools, design docs/fork/host-tools.md §6.7 "Redaction everywhere"): token-shape redaction, one list
// for every output path that carries text read on the owner's computer (observe text, titles, diffs; later bridge
// results, `host_run` output and the logs). The text can be hostile, so every shape runs in linear time: no shape may
// start again inside text an earlier start already scanned.

const REDACTED = "[redacted]";

/** A private key block (PEM or PGP). One without its END is redacted to the end of the text; group 1 is the END. */
const KEY_BLOCK =
  /-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?(?:(-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----)|$)/gu;
const KEY_END = /-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----/u;

/** Token shapes (design §4.3 rule 2) besides private keys. Group 1, where a shape has one, is kept. */
const TOKEN_SHAPES: ReadonlyArray<RegExp> = [
  /\b(Bearer\s+)[A-Za-z0-9._~+/-]{16,}=*/giu,
  // A URL's user and password, to the last "@": the password can hold "@" and "/". A port before a path
  // ("http://localhost:5173/@vite") is no password.
  /(:\/\/)[^\s/@:]+:(?!\d{1,5}\/)(?:(?!:\/\/)[^\s"'<>])*@/gu,
  // Any other user part, to the last "@" before the path.
  /(:\/\/)[^\s/]+@/gu,
  // A JWT. Group 1 takes the word up to its first "eyJ", so a word is scanned once however many it holds.
  /(?<![\w-])((?:(?!(?<![A-Za-z0-9])eyJ)[\w-])*)(?<![A-Za-z0-9])eyJ[\w-]+\.[\w-]+\.[\w-]+/gu,
  /(?<![A-Za-z0-9])(?:sk-|[spr]k_(?:live|test)_|gh[pousr]_|github_pat_|glpat-|xox[abprs]-|xapp-|npm_|hf_|AIza|AKIA|ASIA)[A-Za-z0-9_-]{8,}/gu,
];

/**
 * A redactor for texts that belong together, in order (the lines of one window, the chunks of one output): a private
 * key that one text opens stays redacted through the next texts until its END.
 */
export function tokenRedactor(): (text: string) => string {
  let inKey = false;
  return (text) => {
    let out = text;
    if (inKey) {
      const end = KEY_END.exec(text);
      if (end === null) return text === "" ? "" : REDACTED;
      inKey = false;
      out = REDACTED + text.slice(end.index + end[0].length);
    }
    out = out.replace(KEY_BLOCK, (_match, end?: string) => {
      if (end === undefined) inKey = true;
      return REDACTED;
    });
    for (const shape of TOKEN_SHAPES) {
      out = out.replace(shape, (_match, keep?: unknown) =>
        typeof keep === "string" ? keep + REDACTED : REDACTED,
      );
    }
    return out;
  };
}

/** The text with every token shape replaced by `[redacted]` (a bearer's or a URL's lead-in is kept). */
export const redactTokenShapes = (text: string): string => tokenRedactor()(text);
