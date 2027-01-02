import { describe, expect, it } from "@effect/vitest";
import { EnvironmentId, type ProtectedSide, type ServerConfig } from "@t3tools/contracts";
import * as Option from "effect/Option";
import { AsyncResult, Atom, AtomRegistry } from "effect/reactivity";

import { AVAILABLE_CONNECTION_STATE, PrimaryConnectionTarget } from "../connection/model.ts";
import type { EnvironmentCatalogState } from "../state/connections.ts";
import {
  createEnvironmentPresentationAtoms,
  createEnvironmentSummaryAtoms,
} from "../state/presentation.ts";

const id = (name: string) => EnvironmentId.make(name);
const work = (key: string, ...targets: ReadonlyArray<string>): ProtectedSide => ({
  side: "work",
  key,
  freeTime: targets.map((target) => ({ environmentId: id(target), key: `key-${target}` })),
});
const freeTime = (key: string, of: string): ProtectedSide => ({ side: "free-time", key, work: of });

/** The names in the person's list, where each machine gives its own label and statement. */
const namesOf = (machines: Record<string, readonly [string, (ProtectedSide | undefined)?]>) => {
  const catalog = Atom.make<EnvironmentCatalogState>({
    isReady: true,
    entries: new Map(
      Object.entries(machines).map(([name, [label]]) => [
        id(name),
        {
          target: new PrimaryConnectionTarget({
            environmentId: id(name),
            label,
            httpBaseUrl: "https://example.test",
            wsBaseUrl: "wss://example.test",
          }),
          enabled: true,
          profile: Option.none(),
        },
      ]),
    ),
  });
  const config = Atom.family((name: EnvironmentId) =>
    Atom.make({
      environment: { capabilities: {}, platform: {} },
      protectedSide: machines[name]?.[1],
    } as ServerConfig),
  );
  const state = Atom.make(AsyncResult.success(AVAILABLE_CONNECTION_STATE));
  const presentations = createEnvironmentPresentationAtoms({
    catalogValueAtom: catalog,
    stateAtom: () => state,
    serverConfigValueAtom: config,
  });
  const summaries = createEnvironmentSummaryAtoms({
    catalogValueAtom: catalog,
    presentationAtom: presentations.presentationAtom,
  });
  const registry = AtomRegistry.make();
  try {
    const names = registry.get(summaries.identitiesAtom).map(({ label }) => label);
    expect(registry.get(summaries.environmentsAtom).map((one) => one.environmentLabel)).toEqual(
      names,
    );
    return {
      names,
      sameEntries: [...registry.get(catalog).entries].every(
        ([name, entry]) => registry.get(presentations.presentationAtom(name))?.entry === entry,
      ),
    };
  } finally {
    registry.dispose();
  }
};

describe("the names of Work and Free time", () => {
  it("come from Work, whatever Free time calls itself", () => {
    expect(
      namesOf({
        w: ["Office server", work("key-w", "f")],
        f: ["Office server - Work", freeTime("key-f", "key-w")],
      }).names,
    ).toEqual(["Office server - Work", "Office server - Free time"]);
  });

  it("carry Free time also when it denies it, says nothing, or calls another machine so", () => {
    for (const [said, laptop] of [
      [undefined, "Laptop"],
      [work("key-f"), "Laptop"],
      // A machine that is itself called Free time may be right about another one.
      [work("key-f", "laptop"), "Laptop - Free time or Work, not known which"],
    ] as const) {
      const { names } = namesOf({
        w: ["Office server", work("key-w", "f")],
        f: ["My Work", said],
        laptop: ["Laptop"],
      });
      expect(names).toEqual(["Office server", "Office server - Free time", laptop]);
    }
  });

  it("are not lost when one computer's Free time answers with another computer's name", () => {
    const unknown = /Free time or Work, not known which$/;
    // Work on W saw its Free time f prove its own key under the name of L, which has a Free time g.
    const misled: ProtectedSide = {
      side: "work",
      key: "key-w",
      freeTime: [{ environmentId: id("l"), key: "key-f" }],
    };
    for (const said of [undefined, work("key-g"), work("key-g", "l")]) {
      const { names } = namesOf({
        w: ["Office server", misled],
        l: ["Lab", work("key-l", "g")],
        g: ["My Work", said],
      });
      expect(names[0]).toBe("Office server");
      expect(names[1]).toMatch(/^Lab - /);
      expect(names[1]).toMatch(unknown);
      expect(names[2]).toMatch(unknown);
    }
    // One that says it itself keeps the plain word.
    expect(
      namesOf({
        w: ["Office server", misled],
        l: ["Lab", work("key-l", "g")],
        g: ["Lab", freeTime("key-g", "key-l")],
      }).names,
    ).toEqual(["Office server", "Lab - Free time or Work, not known which", "Lab - Free time"]);
  });

  it("never say Work for a machine that only claims it", () => {
    const { names } = namesOf({
      f: ["Server", work("key-f", "w")],
      w: ["Office server", work("key-w", "f")],
    });
    for (const name of names) expect(name).toMatch(/Free time or Work, not known which$/);
    // The key it was told for the other one does not fit.
    expect(
      namesOf({
        w: ["Office server", work("key-w", "f")],
        f: ["Server", freeTime("another", "key-w")],
      }).names[0],
    ).toBe("Office server");
  });

  it("are the machines' own without a protected project, with the same entries as before", () => {
    expect(namesOf({ a: ["Laptop"], b: ["Server"] })).toEqual({
      names: ["Laptop", "Server"],
      sameEntries: true,
    });
  });
});
