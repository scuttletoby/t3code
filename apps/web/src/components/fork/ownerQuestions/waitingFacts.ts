/** Fork (issue 3290): what each connected machine knows of its waiting rows (`waitingFacts`). */
import type { EnvironmentId, WaitingFacts } from "@t3tools/contracts";

import { ownerViewCache } from "../ownerViews/ownerViewCache.logic";
import { readOwnerView, watchOwnerMachines } from "../ownerViews/ownerViewsApi";

const sends = new Set<EnvironmentId>();
const UNREADABLE: WaitingFacts = { signedOutSince: {}, questionChecks: { state: "unreadable" } };

/** `null`: that machine's T3 Code does not send them. One that did before is unreadable now. */
export const waitingFacts = ownerViewCache(
  async (environmentId, { signal }): Promise<WaitingFacts | null> => {
    const answer = await readOwnerView(environmentId, { view: "waitingFacts" }, { signal });
    if (answer === "not_run") return null;
    if (answer === null) return sends.has(environmentId) ? UNREADABLE : null;
    sends.add(environmentId);
    return answer.facts;
  },
  watchOwnerMachines,
);
