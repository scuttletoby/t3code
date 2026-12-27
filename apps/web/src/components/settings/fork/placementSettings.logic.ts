/**
 * Fork (placement row P9): what the Settings panel for `placement` and `placementNeeds` reads and
 * writes. The schemas are contracts' (packages/contracts/src/placement.ts), so a value this panel
 * takes is one the server takes; the server checks a `factsCommand` against its own OS again.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own settings are English only; upstream's translation catalogs hold no fork keys. */
import { type ExecutionEnvironmentPlatformOs } from "@t3tools/contracts/environment";
import {
  DEFAULT_PLACEMENT_SETTINGS,
  PlacementFactsCommand,
  PlacementLabels,
  type PlacementMode,
  type PlacementNeeds,
  PlacementNeverGroup,
  type PlacementSettings,
  type PlacementSettingsPatch,
  type PlacementWeight,
  placementFactsCommandSaveRefusal,
} from "@t3tools/contracts/settings";
import * as Schema from "effect/Schema";

export const PLACEMENT_MODE_OPTIONS: ReadonlyArray<{
  readonly value: PlacementMode;
  readonly label: string;
  readonly description: string;
}> = [
  {
    value: "off",
    label: "Off",
    description: "Off: no rule picks a machine; an agent names one, as upstream's do.",
  },
  {
    value: "advise",
    label: "Advise",
    description:
      "Advise: each new delegate_task reply says where a worktree child would run and why, and which machines were left out by which rule. Nothing is moved.",
  },
  {
    value: "enforce",
    label: "Enforce",
    description:
      "Enforce: a worktree child whose call names no machine is sent to the machine the rules pick, from the parent's pushed commit. A retry goes to the same machine.",
  },
];

export const PLACEMENT_WEIGHT_OPTIONS: ReadonlyArray<{
  readonly value: PlacementWeight;
  readonly label: string;
}> = [
  { value: "prefer", label: "Prefer" },
  { value: "normal", label: "Normal" },
  { value: "less", label: "Less" },
  { value: "manual", label: "Manual only" },
];

const decodeLabels = Schema.decodeUnknownSync(PlacementLabels);
const decodeNeverGroup = Schema.decodeUnknownSync(PlacementNeverGroup);
const decodeFactsCommand = Schema.decodeUnknownSync(PlacementFactsCommand);

/** A schema's refusal on one line, without the schema's own dump. */
const firstLine = (error: unknown): string =>
  (error instanceof Error ? error.message : String(error)).split("\n")[0]!.trim();

/** Labels as the panel's text box shows them: comma-separated. */
export function placementLabelsText(labels: ReadonlyArray<string>): string {
  return labels.join(", ");
}

/** The text box's labels (commas or spaces between them), in the stored form, or why not. */
export function parsePlacementLabels(
  text: string,
): { readonly labels: ReadonlyArray<string> } | { readonly error: string } {
  const words = text.split(/[\s,]+/u).filter((word) => word.length > 0);
  try {
    return { labels: decodeLabels(words) };
  } catch (error) {
    return { error: `Not saved: ${firstLine(error)}.` };
  }
}

/** `never` groups as the text box shows them: one group per line. */
export function placementNeverText(never: ReadonlyArray<ReadonlyArray<string>>): string {
  return never.map(placementLabelsText).join("\n");
}

/** One group per non-empty line, each of two or more different labels, or why not. */
export function parsePlacementNever(
  text: string,
): { readonly never: ReadonlyArray<ReadonlyArray<string>> } | { readonly error: string } {
  const lines = text.split("\n").map((line, index) => ({ line: line.trim(), number: index + 1 }));
  const never: Array<ReadonlyArray<string>> = [];
  for (const { line, number } of lines) {
    if (line.length === 0) continue;
    const words = line.split(/[\s,]+/u).filter((word) => word.length > 0);
    try {
      never.push(decodeNeverGroup(words));
    } catch (error) {
      return { error: `Not saved: line ${number}: ${firstLine(error)}.` };
    }
  }
  if (never.length > 32) return { error: "Not saved: at most 32 groups." };
  return { never };
}

/** Node's name for the server's OS, as contracts' path check takes it; unknown: the server checks. */
const NODE_PLATFORM: Record<ExecutionEnvironmentPlatformOs, string | null> = {
  darwin: "darwin",
  linux: "linux",
  windows: "win32",
  unknown: null,
};

/**
 * The facts command the box holds (trimmed; empty is none), or why it cannot be saved: not an
 * absolute path, a control character, or (when the server's OS is known) one it could not run:
 * not a full path there, arguments after it, or on Windows not an `.exe`.
 */
export function parseFactsCommand(
  text: string,
  os: ExecutionEnvironmentPlatformOs | null,
): { readonly factsCommand: string } | { readonly error: string } {
  let factsCommand: string;
  try {
    factsCommand = decodeFactsCommand(text);
  } catch {
    return {
      error:
        "Not saved: give the full path of one program (no arguments, no shell), or leave it empty.",
    };
  }
  const platform = os === null ? null : NODE_PLATFORM[os];
  const problem =
    platform === null ? undefined : placementFactsCommandSaveRefusal(factsCommand, platform);
  return problem === undefined ? { factsCommand } : { error: `Not saved: ${problem}.` };
}

/** The settings file's own text of a value it could not read, or null for a readable one. */
export function unreadablePlacementText(placement: PlacementSettings): string | null {
  return "unreadable" in placement
    ? (JSON.stringify(placement.unreadable) ?? String(placement.unreadable))
    : null;
}

/**
 * The save for one change. Over a value the file could not read, every field on top of the
 * defaults (the server takes only a whole save there), naming the kept text it replaces so the
 * server refuses it once another window fixed the value.
 */
export function placementSavePatch(
  shown: PlacementSettings,
  change: PlacementSettingsPatch,
): PlacementSettingsPatch {
  if (!("unreadable" in shown)) return change;
  const { mode, labels, factsCommand, never, weights } = DEFAULT_PLACEMENT_SETTINGS;
  return { mode, labels, factsCommand, never, weights, ...change, unreadable: shown.unreadable };
}

/** Whether the value is the default one (off, nothing set) and readable. */
export function isDefaultPlacement(placement: PlacementSettings): boolean {
  return (
    unreadablePlacementText(placement) === null &&
    placement.mode === "off" &&
    placement.labels.length === 0 &&
    placement.factsCommand === "" &&
    placement.never.length === 0 &&
    Object.keys(placement.weights).length === 0
  );
}

export interface PlacementWeightRow {
  readonly id: string;
  /** The link's name, or null for a stored weight whose machine is not linked now. */
  readonly name: string | null;
  readonly weight: PlacementWeight;
  readonly stored: boolean;
}

/** One row per linked machine (by name), then each stored weight for a machine not linked now. */
export function placementWeightRows(
  weights: Readonly<Record<string, PlacementWeight>>,
  linked: ReadonlyMap<string, string>,
): ReadonlyArray<PlacementWeightRow> {
  const rows: Array<PlacementWeightRow> = [...linked]
    .map(([id, name]) => ({
      id,
      name,
      weight: weights[id] ?? "normal",
      stored: Object.hasOwn(weights, id),
    }))
    .toSorted((a, b) => a.name!.localeCompare(b.name!));
  for (const [id, weight] of Object.entries(weights)) {
    if (!linked.has(id)) rows.push({ id, name: null, weight, stored: true });
  }
  return rows;
}

/**
 * The weights save for one machine: only that machine's entry, so a weight another window set for
 * another machine meanwhile stays (the server merges per machine). `normal` (what no weight means)
 * and `null` remove the entry.
 */
export function placementWeightPatch(
  id: string,
  weight: PlacementWeight | null,
): NonNullable<PlacementSettingsPatch["weights"]> {
  return { [id]: weight === null || weight === "normal" ? null : weight };
}

/** Needs as the text box shows them; a value the file could not read shows its own text. */
export function placementNeedsView(needs: PlacementNeeds): {
  readonly text: string;
  readonly problem: string | null;
} {
  if (Array.isArray(needs)) return { text: placementLabelsText(needs), problem: null };
  const broken = needs as { readonly unreadable: unknown; readonly problem: string };
  return {
    text: JSON.stringify(broken.unreadable) ?? String(broken.unreadable),
    problem: broken.problem,
  };
}
