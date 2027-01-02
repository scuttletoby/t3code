/**
 * Fork: who gets into a computer with a protected project, asked of the real sign-in service and
 * routes: devices known before, a removed device, a desktop app whose account runs agents, and
 * outside agents. The same steps without a record give what they gave before.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { describe, expect, it } from "@effect/vitest";
import {
  AuthAccessTokenType,
  AuthEnvironmentBootstrapTokenType,
  AuthTokenExchangeGrantType,
  EnvironmentHttpApi,
} from "@t3tools/contracts";
import * as Cause from "effect/Cause";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Layer from "effect/Layer";
import * as Result from "effect/Result";
import * as Etag from "effect/http/Etag";
import * as HttpPlatform from "effect/http/HttpPlatform";
import * as HttpRouter from "effect/http/HttpRouter";
import type * as HttpServerRequest from "effect/http/HttpServerRequest";
import * as HttpServerResponse from "effect/http/HttpServerResponse";
import * as HttpApi from "effect/http-api/HttpApi";
import * as HttpApiBuilder from "effect/http-api/HttpApiBuilder";

import * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import * as AuthHttp from "../auth/http.ts";
import * as McpOAuth from "../auth/McpOAuth.ts";
import * as McpOAuthHttp from "../auth/mcpOAuthHttp.ts";
import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ServerConfig from "../config.ts";
import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import * as ServerHttp from "../http.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as ProtectedDevices from "./protectedDevices.ts";
import { layerProtectedPolicy, layerProtectedSettings } from "./protectedRecord.testkit.ts";

const REFUSED =
  "This computer runs agents that can read what it shows. Set up Free time here first, or use your phone.";
const OWN_TOKEN = "own-desktop-token";

const layerConfig = Layer.effect(
  ServerConfig.ServerConfig,
  Effect.map(ServerConfig.ServerConfig, (config) => ({
    ...config,
    desktopBootstrapToken: OWN_TOKEN,
  })),
).pipe(Layer.provide(ServerConfig.layerTest(process.cwd(), { prefix: "t3-protected-devices-" })));

/** What outlives a restart: the database, the secrets and the settings folder. */
const layerKept = Layer.mergeAll(
  SqlitePersistence.layerMemory,
  ServerSecretStore.layer,
  ServerEnvironment.layerIdentity,
).pipe(
  Layer.provideMerge(layerConfig),
  Layer.provideMerge(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)),
);

const noRecord = ManagedPolicy.layerTest();

/** T3 starts once more on what it kept. */
const startWith = (policy: typeof layerProtectedPolicy | typeof noRecord) =>
  EnvironmentAuth.layer.pipe(
    Layer.provide(policy),
    Layer.build,
    Effect.map((services) => Context.get(services, EnvironmentAuth.EnvironmentAuth)),
  );
type Auth = EnvironmentAuth.EnvironmentAuth["Service"];

const phone = { deviceType: "mobile", label: "T3 Code Mobile", ipAddress: "192.168.1.9" } as const;

const pairByCode = Effect.fnUntraced(function* (auth: Auth, key?: string) {
  const { credential } = yield* auth.issuePairingCredential();
  return yield* auth.exchangeBootstrapCredentialForAccessToken(
    credential,
    undefined,
    phone,
    key === undefined ? undefined : { proofKeyThumbprint: key },
  );
});

const connectDevice = Effect.fnUntraced(function* (auth: Auth, key: string) {
  const { credential } = yield* auth.issueConnectCredential({
    proofKeyThumbprint: key,
    requireApproval: false,
  });
  return yield* auth.exchangeBootstrapCredentialForAccessToken(credential, undefined, phone, {
    proofKeyThumbprint: key,
  });
});

const subjects = (auth: Auth) =>
  auth
    .listSessions()
    .pipe(Effect.map((sessions) => sessions.map(({ subject }) => subject).toSorted()));

describe("devices known before", () => {
  it.effect("are approved again once after a project was protected, and again after an undo", () =>
    Effect.gen(function* () {
      const before = yield* startWith(noRecord);
      yield* pairByCode(before, "phone-key");
      yield* connectDevice(before, "connect-key");
      yield* before.issueSession();
      const startLink = (ipAddress: string) =>
        before
          .issueStartupPairingCredential()
          .pipe(
            Effect.flatMap(({ credential }) =>
              before.createBrowserSession(credential, { deviceType: "desktop", ipAddress }),
            ),
          );
      yield* startLink("127.0.0.1");
      yield* startLink("192.168.1.9");
      yield* before.exchangeBootstrapCredentialForAccessToken(OWN_TOKEN, undefined, phone);
      yield* before.issueMcpClientSession({
        label: "agent",
        access: "read-only",
        peerLink: false,
        client: { deviceType: "bot" },
      });
      yield* before.issuePairingCredential();
      const all = yield* subjects(before);

      // Nothing recorded: a restart changes nothing.
      expect(yield* subjects(yield* startWith(noRecord))).toEqual(all);

      // The note that it is done comes last, and cannot be written: the next start does it again.
      const secrets = yield* ServerSecretStore.ServerSecretStore;
      const kept = ["administrative-bootstrap", "desktop-bootstrap", "mcp-client"];
      const inAtTheNote: Array<ReadonlyArray<string>> = [];
      const stopped = yield* startWith(layerProtectedPolicy).pipe(
        Effect.provideService(ServerSecretStore.ServerSecretStore, {
          ...secrets,
          set: (name, value) =>
            name === "protected-devices-asked"
              ? subjects(before).pipe(
                  Effect.orDie,
                  Effect.tap((now) => Effect.sync(() => inAtTheNote.push(now))),
                  Effect.andThen(Effect.die("stopped half-way")),
                )
              : secrets.set(name, value),
        }),
        Effect.exit,
      );
      expect(Exit.isFailure(stopped)).toBe(true);
      expect(inAtTheNote).toEqual([kept]);

      const during = yield* startWith(layerProtectedPolicy);
      expect(yield* subjects(during)).toEqual(kept);
      expect(yield* during.listConnectDevices()).toEqual([]);
      expect(yield* during.listPairingLinks()).toEqual([]);

      // Approved after the protection: it stays over a restart.
      yield* pairByCode(during, "phone-key");
      const again = yield* startWith(layerProtectedPolicy);
      expect(yield* subjects(again)).toContain("one-time-token");

      // Undone and protected again: what came in between is asked again.
      yield* startWith(noRecord);
      expect(yield* subjects(yield* startWith(layerProtectedPolicy))).not.toContain(
        "one-time-token",
      );
    }).pipe(Effect.scoped, Effect.provide(layerKept)),
  );
});

describe("a removed device", () => {
  it.effect("does not come back with a code it made before", () =>
    Effect.gen(function* () {
      for (const [policy, comesBack] of [
        [noRecord, true],
        [layerProtectedPolicy, false],
      ] as const) {
        const auth = yield* startWith(policy);
        for (const key of ["with-a-key", undefined]) {
          const known = new Set((yield* auth.listSessions()).map(({ sessionId }) => sessionId));
          yield* pairByCode(auth, key);
          const device = (yield* auth.listSessions()).find(
            ({ sessionId }) => !known.has(sessionId),
          )!;
          const { credential } = yield* auth.issuePairingCredential();
          expect(yield* auth.revokeClient(device.sessionId)).toBe(true);
          expect((yield* auth.listSessions()).map(({ sessionId }) => sessionId)).not.toContain(
            device.sessionId,
          );
          const back = yield* auth
            .exchangeBootstrapCredentialForAccessToken(credential, undefined, phone)
            .pipe(Effect.result);
          expect(Result.isSuccess(back)).toBe(comesBack);
        }
      }
    }).pipe(Effect.scoped, Effect.provide(layerKept)),
  );
});

const request = (input: { readonly url: string; readonly headers?: Record<string, string> }) =>
  ({
    method: "GET",
    url: input.url,
    cookies: {},
    headers: { host: "192.168.1.50:3773", ...input.headers },
  }) as unknown as HttpServerRequest.HttpServerRequest;

/** The HTTP response a refusal is. */
const answerOf = async (answer: unknown) => {
  if (!HttpServerResponse.isHttpServerResponse(answer)) return answer;
  const response = HttpServerResponse.toWeb(answer);
  return { status: response.status, ...((await response.json()) as object) };
};

describe("a socket", () => {
  const opens = (subject: string, query: string, userAgent = "Mozilla/5.0") =>
    ProtectedDevices.refuseSocket(
      request({ url: `/ws?wsTicket=t${query}`, headers: { "user-agent": userAgent } }),
      { subject },
    ).pipe(
      Effect.as("open"),
      Effect.catchDefect((answer) => Effect.promise(() => answerOf(answer))),
    );
  const device = "one-time-token";
  // 403: a 401 would end the sign-in, and the answer can change.
  const refused = { status: 403, error: "device_refused", message: REFUSED };

  it.effect("opens for an approved browser or phone, and for a desktop app only with a no", () =>
    Effect.gen(function* () {
      expect(yield* opens(device, "&clientSurface=web")).toBe("open");
      expect(yield* opens(device, "&clientSurface=mobile")).toBe("open");
      expect(yield* opens(device, "&clientSurface=desktop&clientAgents=no")).toBe("open");
      for (const query of [
        "&clientSurface=desktop&clientAgents=yes",
        "&clientSurface=desktop&clientAgents=perhaps",
        "&clientSurface=desktop",
        "&clientSurface=cli",
        "",
      ]) {
        expect(yield* opens(device, query), query).toEqual(refused);
      }
      const electron = "Mozilla/5.0 Electron/40.0";
      expect(yield* opens(device, "&clientSurface=web", electron)).toEqual(refused);
      // This computer's own app is its own screen.
      expect(yield* opens("desktop-bootstrap", "&clientSurface=desktop")).toBe("open");
    }).pipe(Effect.provide(layerProtectedSettings)),
  );

  it.effect("opens as before without a record", () =>
    Effect.gen(function* () {
      expect(yield* opens(device, "&clientSurface=desktop")).toBe("open");
      expect(yield* opens(device, "")).toBe("open");
    }).pipe(Effect.provide(ServerSettings.layerTest())),
  );
});

class SignInApi extends HttpApi.make("environment")
  .add(EnvironmentHttpApi.groups.auth)
  .add(EnvironmentHttpApi.groups.mcpOAuth) {}

/** The real sign-in routes, and the service behind them. */
const routesWith = (
  policy: typeof layerProtectedPolicy | typeof noRecord,
  settings: typeof layerProtectedSettings | ReturnType<typeof ServerSettings.layerTest>,
) =>
  Effect.gen(function* () {
    let auth: Auth | undefined;
    const routes = Layer.mergeAll(
      Layer.effectDiscard(
        EnvironmentAuth.EnvironmentAuth.pipe(
          Effect.tap((service) => Effect.sync(() => void (auth = service))),
        ),
      ),
      HttpApiBuilder.layer(SignInApi).pipe(
        Layer.provide(AuthHttp.layer),
        Layer.provide(
          McpOAuthHttp.layerWithLinkState(() => Effect.succeed({ linked: false })).pipe(
            Layer.provide(McpOAuth.layer),
            Layer.provide(settings),
          ),
        ),
        Layer.provide(AuthHttp.layerAuthenticatedAuth),
        Layer.provide(ServerHttp.layerApiBodyLimit),
      ),
    ).pipe(
      Layer.provideMerge(EnvironmentAuth.layer),
      Layer.provide(policy),
      Layer.provideMerge(layerKept),
      Layer.provideMerge(HttpPlatform.layer.pipe(Layer.provideMerge(Etag.layerWeak))),
      Layer.provideMerge(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)),
    );
    const web = yield* Effect.acquireRelease(
      Effect.sync(() => HttpRouter.toWebHandler(routes, { disableLogger: true })),
      (handler) => Effect.promise(() => handler.dispose()),
    );
    const send = Effect.fnUntraced(function* (
      path: string,
      form?: Record<string, string>,
      headers: Record<string, string> = {},
    ) {
      const response = yield* Effect.promise(() =>
        web.handler(
          new Request(`http://127.0.0.1${path}`, {
            ...(form === undefined
              ? {}
              : {
                  method: "POST",
                  body:
                    headers["content-type"] === "application/json"
                      ? JSON.stringify(form)
                      : new URLSearchParams(form),
                }),
            headers,
          }),
        ),
      );
      return { status: response.status, text: yield* Effect.promise(() => response.text()) };
    });
    yield* send("/api/auth/session");
    return { auth: auth!, send };
  });

const exchange = (credential: string, device: Record<string, string>) => ({
  grant_type: AuthTokenExchangeGrantType,
  subject_token: credential,
  subject_token_type: AuthEnvironmentBootstrapTokenType,
  requested_token_type: AuthAccessTokenType,
  ...device,
});

// The web handler runs on its own runtime, so these need wall-clock time.
describe("the sign-in routes", () => {
  it.live("refuse a desktop app with its sentence before its code is spent", () =>
    Effect.gen(function* () {
      const { auth, send } = yield* routesWith(layerProtectedPolicy, layerProtectedSettings);
      const { credential } = yield* auth.issuePairingCredential();
      const desktop = { client_label: "T3 Code Desktop", client_device_type: "desktop" };
      for (const device of [desktop, { ...desktop, client_agents: "yes" }]) {
        const refused = yield* send("/oauth/token", exchange(credential, device));
        expect(refused.status).toBe(403);
        expect(JSON.parse(refused.text)).toMatchObject({
          _tag: "EnvironmentDeviceRefusedError",
          reason: REFUSED,
        });
      }
      const inElectron = yield* send(
        "/api/auth/browser-session",
        { credential },
        { "content-type": "application/json", "user-agent": "Mozilla/5.0 Electron/40.0" },
      );
      expect(inElectron.status).toBe(403);
      expect(
        (yield* send("/oauth/token", exchange(credential, { ...desktop, client_agents: "no" })))
          .status,
      ).toBe(200);
      expect((yield* send("/oauth/token", exchange(OWN_TOKEN, desktop))).status).toBe(200);
      const code = (yield* auth.issuePairingCredential()).credential;
      expect(
        (yield* send("/oauth/token", exchange(code, { client_label: "T3 Code Mobile" }))).status,
      ).toBe(200);
    }).pipe(Effect.scoped),
  );

  it.live("let a desktop app in as before without a record", () =>
    Effect.gen(function* () {
      const { auth, send } = yield* routesWith(noRecord, ServerSettings.layerTest());
      const { credential } = yield* auth.issuePairingCredential();
      const signedIn = yield* send(
        "/oauth/token",
        exchange(credential, { client_label: "T3 Code Desktop", client_agents: "yes" }),
      );
      expect(signedIn.status).toBe(200);
    }).pipe(Effect.scoped),
  );

  it.live("sign no outside agent in, also one that registered before", () =>
    Effect.gen(function* () {
      const register = (send: Effect.Success<ReturnType<typeof routesWith>>["send"]) =>
        send(
          "/oauth/mcp/register",
          { client_name: "Agent", redirect_uris: ["http://localhost/callback"] } as never,
          { "content-type": "application/json" },
        );
      const open = yield* routesWith(noRecord, ServerSettings.layerTest());
      expect((yield* register(open.send)).status).toBe(201);
      const closed = yield* routesWith(layerProtectedPolicy, layerProtectedSettings);
      const refused = yield* register(closed.send);
      expect(refused.status).toBe(400);
      expect(refused.text).toContain(
        "This computer has a protected project, so T3 does not allow outside agents here.",
      );
    }).pipe(Effect.scoped),
  );
});

describe("an outside agent and another machine's link", () => {
  it.effect("that signed in before get a 403 with the reason, and work again after an undo", () =>
    Effect.gen(function* () {
      const before = yield* startWith(noRecord);
      const tokens = yield* Effect.forEach([false, true], (peerLink) =>
        before.issueMcpClientSession({
          label: "one",
          access: "full-access",
          peerLink,
          client: { deviceType: "bot" },
        }),
      );
      const ask = (auth: Auth, token: string) =>
        auth.authenticateMcpClient(
          request({ url: "/mcp", headers: { authorization: `Bearer ${token}` } }),
        );
      const during = yield* startWith(layerProtectedPolicy);
      for (const [index, error] of ["outside_agents_off", "linked_environments_off"].entries()) {
        const exit = yield* ask(during, tokens[index]!.token).pipe(Effect.exit);
        const answer = Exit.isFailure(exit)
          ? Cause.squash(exit.cause)
          : expect.fail("it was let in");
        // A 401 would end the other machine's link for good.
        expect(yield* Effect.promise(() => answerOf(answer))).toMatchObject({
          status: 403,
          error,
          message: expect.stringContaining("This computer has a protected project"),
        });
      }
      // Somebody without a session learns nothing.
      const stranger = yield* ask(during, "unknown").pipe(Effect.flip);
      expect(stranger._tag).toBe("ServerAuthInvalidCredentialError");

      const after = yield* startWith(noRecord);
      for (const { token } of tokens) expect((yield* ask(after, token)).label).toBe("one");
    }).pipe(Effect.scoped, Effect.provide(layerKept)),
  );

  it.effect("get no new code", () =>
    Effect.gen(function* () {
      const during = yield* startWith(layerProtectedPolicy);
      for (const purpose of [undefined, "peer-link"] as const) {
        const refused = yield* during
          .issuePairingCredential({
            access: "read-only",
            ...(purpose === undefined ? {} : { purpose }),
          })
          .pipe(Effect.flip);
        expect(refused.message).toContain("This computer has a protected project");
      }
      expect((yield* during.issuePairingCredential()).credential).not.toBe("");
      const open = yield* startWith(noRecord);
      expect((yield* open.issuePairingCredential({ access: "read-only" })).access).toBe(
        "read-only",
      );
    }).pipe(Effect.scoped, Effect.provide(layerKept)),
  );
});
