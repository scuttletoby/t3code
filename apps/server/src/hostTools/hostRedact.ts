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
  /\b(Authorization["']?\s*[:=]\s*["']?Basic\s+)[A-Za-z0-9+/]{8,}=*/giu,
  // A URL's user and password, to the last "@": the password can hold "@" and "/". A port before a path
  // ("http://localhost:5173/@vite") is no password.
  /(:\/\/)[^\s/@:]+:(?!\d{1,5}\/)(?:(?!:\/\/)[^\s"'<>])*@/gu,
  // Any other user part, to the last "@" before the path.
  /(:\/\/)[^\s/]+@/gu,
  // A JWT. Group 1 takes the word up to its first "eyJ", so a word is scanned once however many it holds.
  /(?<![\w-])((?:(?!(?<![A-Za-z0-9])eyJ)[\w-])*)(?<![A-Za-z0-9])eyJ[\w-]+\.[\w-]+\.[\w-]+/gu,
  /(?<![A-Za-z0-9])(?:sk-|[spr]k_(?:live|test)_|gh[pousr]_|github_pat_|glpat-|xox[abprs]-|xapp-|npm_|hf_|AIza|AKIA|ASIA)[A-Za-z0-9_-]{8,}/gu,
];

/** A part of a text to redact, from `start` up to `end`. */
export interface RedactSpan {
  readonly start: number;
  readonly end: number;
}

/** Where a text holds a token shape. Every shape is looked for in the text as given, so no match hides another. */
export function tokenSpans(text: string): {
  readonly spans: ReadonlyArray<RedactSpan>;
  /** The text ends inside a private key: its END is missing. */
  readonly openKey: boolean;
} {
  const spans: RedactSpan[] = [];
  let openKey = false;
  for (const match of text.matchAll(KEY_BLOCK)) {
    spans.push({ start: match.index, end: match.index + match[0].length });
    if (match[1] === undefined) openKey = true;
  }
  for (const shape of TOKEN_SHAPES) {
    for (const match of text.matchAll(shape)) {
      spans.push({
        start: match.index + (match[1]?.length ?? 0),
        end: match.index + match[0].length,
      });
    }
  }
  return { spans, openKey };
}

/** The text from `from` on, with every span replaced by `[redacted]`; spans that overlap become one. */
export function redactSpans(text: string, spans: ReadonlyArray<RedactSpan>, from = 0): string {
  let out = "";
  let at = from;
  let previousEnd = -1;
  for (const { start, end } of spans.toSorted((a, b) => a.start - b.start)) {
    if (end <= at) continue;
    if (start > at) out += text.slice(at, start);
    if (start >= previousEnd) out += REDACTED;
    at = end;
    previousEnd = end;
  }
  return out + text.slice(at);
}

/**
 * A redactor for texts that belong together, in order (the lines of one window): a private key that one text opens
 * stays redacted through the next texts until its END. Each text must be whole: a token or a key's BEGIN line split
 * over two texts is not seen, so join the raw chunks of a process's output first (as `hostNamed.ts` does).
 */
export function tokenRedactor(): (text: string) => string {
  let inKey = false;
  return (text) => {
    let rest = text;
    let lead = "";
    if (inKey) {
      const end = KEY_END.exec(text);
      if (end === null) return text === "" ? "" : REDACTED;
      lead = REDACTED;
      rest = text.slice(end.index + end[0].length);
    }
    const { spans, openKey } = tokenSpans(rest);
    inKey = openKey;
    return lead + redactSpans(rest, spans);
  };
}

/** The text with every token shape replaced by `[redacted]` (a bearer's or a URL's lead-in is kept). */
export const redactTokenShapes = (text: string): string => tokenRedactor()(text);
