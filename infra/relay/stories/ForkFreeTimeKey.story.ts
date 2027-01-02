/**
 * Fork: door 31 of protected projects. Free time is linked with `t3 connect --for`. Its agents own
 * that T3, so they have its key: with it they may reach their own entry and nothing of the person.
 */
import { describe, expect, it } from "@effect/vitest";
import { RelayApi } from "@t3tools/contracts/relay";
import * as Effect from "effect/Effect";

import type * as Runner from "../testkit/story/Runner.ts";
import * as Story from "../testkit/story/Story.ts";

/** What needs no sign-in of a person, or proves the host's own key in its body. */
const OPEN_GROUPS = ["health", "metadata", "token", "hostEnrollment", "hooks"];
const OTHER_KEY_GROUPS = ["mobileTelemetry", "accountWebhooks"];

describe("Spec: the key of a host linked with `t3 connect --for`", () => {
  const story = Story.make({ name: "free-time-key" });
  const person = Story.User.ref("user_person", { email: "owner@example.test" });
  const work = Story.Host.ref("env-work", { label: "Office server" });
  const freeTime = Story.Host.ref("env-free-time", { label: "Office server" });

  /** Everything `steps` send as Work then carries the key Free time has. */
  const withFreeTimesKey = Story.do("take Free time's key for Work's calls", (state) =>
    Effect.sync(() => {
      const { environmentCredential } = state.lastResponse!.body as {
        readonly environmentCredential: string;
      };
      expect(environmentCredential).not.toBe(state.getLinkedHost(work).environmentCredential);
      state.setLinkedHost(work, { ...state.getLinkedHost(work), environmentCredential });
      state.setLinkedHost(freeTime, { ...state.getLinkedHost(work) });
    }),
  );
  const tried = new Set<string>();
  const refused = (name: string, call: Runner.StoryStep) => {
    tried.add(name);
    return [
      call,
      Story.response(`${name} is refused for Work`, (res) => {
        expect([401, 403]).toContain(res.status);
      }),
    ];
  };

  it.effect("opens only its own entry, never Work", () =>
    story(
      Story.User.exists(person),
      Story.User.link(person, work),
      Story.Host.requestEnrollment(freeTime),
      Story.ok(),
      Story.User.listHostRequests(person),
      Story.ok(),
      Story.User.approveHostRequest(person, freeTime),
      Story.ok(),
      Story.Host.pollEnrollment(freeTime),
      Story.ok(),
      Story.Host.linkEnrollment(freeTime),
      Story.ok(),
      withFreeTimesKey,

      // The key works: its own entry answers.
      Story.Host.setPreferences(freeTime, { holdWebhooksWhileOffline: true }),
      Story.ok(),

      // Every call a host can make, for Work, even signed by Work's own key.
      ...refused(
        "updateLinkPreferences",
        Story.Host.setPreferences(work, { holdWebhooksWhileOffline: true }),
      ),
      ...refused("wakeHeldHooks", Story.Host.wakeHooks(work)),
      ...refused("publishAgentActivity", Story.Host.publishActivity(work, "thread-1")),
      ...refused(
        "registerManagedEndpointRecovery",
        Story.Host.registerRecovery(work, { cloudUser: person, tunnelId: "tunnel-1" }),
      ),
      ...refused("recoverManagedEndpoint", Story.Host.recoverTunnel(work, { cloudUser: person })),
      ...refused(
        "updateLiveActivityPreference",
        Story.do("Work's live activities", (state) =>
          state
            .http("POST", `/v1/environments/${work.id}/live-activity-preference`, {
              headers: {
                authorization: `Bearer ${state.getLinkedHost(work).environmentCredential}`,
                "content-type": "application/json",
              },
              body: JSON.stringify({ cloudUserId: person.userId, liveActivitiesEnabled: true }),
            })
            .pipe(Effect.asVoid),
        ),
      ),
      Story.expect("no call of a host was left out", () => {
        expect([...tried].sort()).toEqual(Object.keys(RelayApi.groups.server.endpoints).sort());
      }),

      // Every call a person's device can make: list machines, connect to one, approve, unlink.
      Story.do("the person's own calls", (state) =>
        Effect.gen(function* () {
          const key = state.getLinkedHost(work).environmentCredential;
          const groups = Object.entries(RelayApi.groups).filter(
            ([name]) => ![...OPEN_GROUPS, ...OTHER_KEY_GROUPS, "server"].includes(name),
          );
          expect(groups.map(([name]) => name).sort()).toEqual(["client", "dpopClient", "mobile"]);
          for (const [, group] of groups) {
            for (const endpoint of Object.values(group.endpoints)) {
              const path = endpoint.path.replace(":environmentId", work.id).replace(/:\w+/gu, "x");
              for (const scheme of ["Bearer", "DPoP"]) {
                const res = yield* state.http(endpoint.method, path, {
                  headers: {
                    authorization: `${scheme} ${key}`,
                    "content-type": "application/json",
                  },
                  ...(endpoint.method === "GET" ? {} : { body: "{}" }),
                });
                expect(`${endpoint.name} ${res.status}`).toBe(`${endpoint.name} 401`);
              }
            }
          }
        }),
      ),
    ),
  );
});
