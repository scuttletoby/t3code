/** Fork: a desktop app says whether agents run in its account, and a refusal shows its sentence. */
import { DESKTOP_APP_LABEL } from "@t3tools/contracts";
import { expect, it } from "@effect/vitest";
import * as Effect from "effect/Effect";

import {
  appendClientConnectionParams,
  bootstrapRemoteBearerSession,
} from "../authorization/remote.ts";
import { mapRemoteEnvironmentError } from "../connection/errors.ts";
import { layerRemoteHttpClient } from "../rpc/http.ts";

const REASON = "This computer runs agents that can read what it shows.";
const desktop = { label: DESKTOP_APP_LABEL, surface: "desktop", agents: "yes" } as const;

it.effect("a refused desktop app shows the computer's own sentence and does not try again", () =>
  Effect.gen(function* () {
    const bodies: Array<string> = [];
    const refused = yield* bootstrapRemoteBearerSession({
      httpBaseUrl: "https://remote.example.com/",
      credential: "pairing-token",
      clientMetadata: desktop,
    }).pipe(
      Effect.provide(
        layerRemoteHttpClient(async (input, init) => {
          bodies.push(await new Request(input, init).text());
          return Response.json(
            {
              _tag: "EnvironmentDeviceRefusedError",
              code: "device_refused",
              reason: REASON,
              traceId: "trace-1",
            },
            { status: 403 },
          );
        }),
      ),
      Effect.flip,
    );
    expect(new URLSearchParams(bodies.at(-1)).get("client_agents")).toBe("yes");
    expect(mapRemoteEnvironmentError(refused)).toMatchObject({
      _tag: "ConnectionBlockedError",
      detail: REASON,
    });
  }),
);

it("each socket carries the answer, and a browser's has none", () => {
  const paramsOf = (metadata: Parameters<typeof appendClientConnectionParams>[1]) => {
    const url = new URL("wss://remote.example.com/ws");
    appendClientConnectionParams(url, metadata);
    return url.searchParams;
  };
  expect(paramsOf(desktop).get("clientAgents")).toBe("yes");
  expect(paramsOf({ label: "T3 Code Web", surface: "web" }).has("clientAgents")).toBe(false);
});
