/**
 * Fork: who gets into a computer with a protected project. Only devices the person approved after
 * the project was protected, and no desktop app whose account also runs agents: they can read what
 * it shows. Without a record every function here does nothing.
 */
import {
  CLIENT_AGENTS_QUERY_PARAM,
  type ClientSurface,
  DESKTOP_APP_LABEL,
  protectedReasonText,
} from "@t3tools/contracts";
import { isValidDesktopBootstrapToken } from "@t3tools/shared/desktopBootstrapToken";
import { isLocalLoopbackHost } from "@t3tools/shared/hostClassification";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import type * as HttpServerRequest from "effect/http/HttpServerRequest";

import type * as PairingGrantStore from "../auth/PairingGrantStore.ts";
import type * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import type * as SessionStore from "../auth/SessionStore.ts";
import type * as ServerConfig from "../config.ts";
import type * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import { requestUrl } from "../requestUrl.ts";
import * as ServerSettings from "../serverSettings.ts";
import { refusal } from "./protectedOutside.ts";
import { protectedRecordOf } from "./protectedRecord.ts";

type Policy = Pick<ManagedPolicy.ManagedPolicy["Service"], "document" | "protectedProjects">;

const isProtected = (policy: Parameters<typeof protectedRecordOf>[0]) =>
  protectedRecordOf(policy).kind !== "none";

const DEVICE_REFUSED = protectedReasonText({ key: "device-with-agents" });

/** What a device says about itself. Nothing here is proof: it is the person's own, honest app. */
interface PresentedDevice {
  readonly surface?: string | undefined;
  readonly label?: string | undefined;
  readonly agents?: string | undefined;
  readonly userAgent?: string | undefined;
}

const isDesktopApp = (device: PresentedDevice) =>
  device.surface === ("desktop" satisfies ClientSurface) ||
  device.label === DESKTOP_APP_LABEL ||
  /\belectron\//i.test(device.userAgent ?? "");

/**
 * The rule (design section 9, question 1): a desktop app is let in only when it says that no agents
 * run in its account. An older app says nothing, and that counts as "yes".
 */
const refusesDevice = (device: PresentedDevice) => isDesktopApp(device) && device.agents !== "no";

/** The token this server's own desktop app starts with. That app is this computer's own screen. */
const isOwnDesktopToken = Effect.fnUntraced(function* (
  config: Pick<
    ServerConfig.ServerConfig["Service"],
    "desktopBootstrapToken" | "desktopBootstrapSecret"
  >,
  credential: string,
) {
  return config.desktopBootstrapSecret === undefined
    ? config.desktopBootstrapToken !== undefined && config.desktopBootstrapToken === credential
    : yield* isValidDesktopBootstrapToken(
        config.desktopBootstrapSecret,
        credential,
        yield* Clock.currentTimeMillis,
      );
});

/** Why this device may not turn `credential` into a session, or undefined. Spends nothing. */
export const signInRefusal = Effect.fn("ProtectedDevices.signInRefusal")(function* (
  policy: Policy,
  config: Parameters<typeof isOwnDesktopToken>[0],
  credential: string,
  device: PresentedDevice,
) {
  if (!isProtected(policy) || !refusesDevice(device)) return undefined;
  return (yield* isOwnDesktopToken(config, credential)) ? undefined : DEVICE_REFUSED;
});

/** Sessions only this computer's own app and command line get. */
const OWN_SUBJECTS: ReadonlySet<string> = new Set(["desktop-bootstrap", "cli", "fork:cli"]);

/**
 * Why this socket may not open, or undefined. Asked at each connection, as agents can start in a
 * desktop's account after it signed in. A client that does not say what it is, is refused.
 */
const socketRefusal = (
  policy: Parameters<typeof protectedRecordOf>[0],
  request: HttpServerRequest.HttpServerRequest,
  session: { readonly subject: string },
): string | undefined => {
  if (!isProtected(policy) || OWN_SUBJECTS.has(session.subject)) return undefined;
  const query = Option.getOrUndefined(requestUrl(request))?.searchParams;
  const surface = query?.get("clientSurface") ?? undefined;
  if (surface !== "web" && surface !== "mobile" && surface !== "desktop") return DEVICE_REFUSED;
  return refusesDevice({
    surface,
    agents: query?.get(CLIENT_AGENTS_QUERY_PARAM) ?? undefined,
    userAgent: request.headers["user-agent"],
  })
    ? DEVICE_REFUSED
    : undefined;
};

/** Asked once it is known whose the app's socket is. 403: its sign-in stays good. */
export const refuseSocket = Effect.fn("ProtectedDevices.refuseSocket")(function* (
  request: HttpServerRequest.HttpServerRequest,
  session: { readonly subject: string },
) {
  const policy = yield* ServerSettings.ServerSettingsService;
  const reason = socketRefusal(policy, request, session);
  if (reason !== undefined) return yield* Effect.die(refusal("device_refused", reason));
});

interface Stores {
  readonly sessions: Pick<SessionStore.SessionStore["Service"], "listActive" | "revoke">;
  readonly pairingLinks: Pick<
    PairingGrantStore.PairingGrantStore["Service"],
    "listActive" | "revoke" | "revokeConnectDevicesExcept"
  >;
  readonly secrets: Pick<ServerSecretStore.ServerSecretStore["Service"], "get" | "set" | "remove">;
}

/** Codes a removed device may have made for itself: with them it would be back at once. */
export const revokeOpenCodes = Effect.fn("ProtectedDevices.revokeOpenCodes")(function* (
  policy: Policy,
  pairingLinks: Pick<Stores["pairingLinks"], "listActive" | "revoke">,
) {
  if (!isProtected(policy)) return;
  const codes = (yield* pairingLinks.listActive()).filter(
    (link) => link.subject === "one-time-token",
  );
  yield* Effect.forEach(codes, (link) => pairingLinks.revoke(link.id), { discard: true });
});

/** Present once every device known before the protection is out. */
const DEVICES_ASKED_SECRET = "protected-devices-asked";

/** Outside agents stay signed in and are refused while there is a record, like links. */
const KEPT_SUBJECTS: ReadonlySet<string> = new Set([...OWN_SUBJECTS, "mcp-client"]);

/** The record is surely there. One T3 only could not read closes everything but forgets nobody. */
const isSurelyProtected = (policy: Policy) => {
  const record = protectedRecordOf(policy);
  return (
    policy.document?.protectedProjects !== undefined ||
    (record.kind === "unreadable" && record.because?.key === "windows-record-in-wsl")
  );
};

/**
 * Once after a project was protected: every device known before has to be approved again. The note
 * that it is done comes last, so a start that stops half-way does it again. Without a record the
 * note goes, so protecting again asks again.
 */
export const forgetDevicesKnownBefore = (policy: Policy, secrets: Stores["secrets"]) =>
  Effect.fn("ProtectedDevices.forgetDevicesKnownBefore")(function* (
    sessions: Stores["sessions"],
    pairingLinks: Stores["pairingLinks"],
  ) {
    const asked = Option.isSome(yield* secrets.get(DEVICES_ASKED_SECRET));
    if (!isProtected(policy)) {
      if (asked) yield* secrets.remove(DEVICES_ASKED_SECRET);
      return;
    }
    if (asked || !isSurelyProtected(policy)) return;
    yield* pairingLinks.revokeConnectDevicesExcept(null);
    const before = (yield* sessions.listActive()).filter(
      (session) =>
        !KEPT_SUBJECTS.has(session.subject) &&
        // The start link opens the browser on this computer, which is no other device.
        !(
          session.subject === "administrative-bootstrap" &&
          session.client.ipAddress !== undefined &&
          isLocalLoopbackHost(session.client.ipAddress)
        ),
    );
    yield* Effect.forEach(before, (session) => sessions.revoke(session.sessionId), {
      discard: true,
    });
    yield* secrets.set(DEVICES_ASKED_SECRET, new Uint8Array([1]));
    yield* Effect.logInfo("A project is protected here: every device has to be approved again.", {
      sessions: before.length,
    });
  });
