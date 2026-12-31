import * as Console from "effect/Console";
import * as Predicate from "effect/Predicate";
import { Flag } from "effect/cli";
import * as Effect from "effect/Effect";
import type * as Boot from "../cloud/bootService.ts";
import type { ServiceReconcileResult } from "./service.ts";

type Service = Boot.BootService["Service"];
export const bootFlag = Flag.Boolean("always-on").pipe(
  Flag.withDescription(
    "Windows only. Run at boot and while signed out. Windows asks for your password.",
  ),
  Flag.withDefault(false),
);
export const hostFlag = bootFlag.pipe(
  Flag.withDescription(
    "Windows only. Publish this environment through T3 Connect, sign in from any browser and run at boot while signed out.",
  ),
);
const asBootService = (service: Service): Service => ({
  ...service,
  status: service.status.pipe(Effect.map((s) => (s.alwaysOn ? s : { ...s, current: false }))),
  install: (options) => service.install({ ...options, alwaysOn: true }),
});
export const convertToBoot = (service: Service, options: Parameters<Service["install"]>[0]) =>
  service
    .install(options)
    .pipe(
      Effect.map(
        (plan) =>
          ({ changed: true, previouslyInstalled: true, plan }) satisfies ServiceReconcileResult,
      ),
    );

export const networkHelp =
  "Check DNS and outbound HTTPS (443) to T3 Connect and GitHub, and allow outbound Cloudflare Tunnel traffic on port 7844. Run the same command again.";
const explainHostFailure = (error: unknown) => {
  if (!Predicate.hasProperty(error, "_tag") || typeof error._tag !== "string") return Effect.void;
  if (/^(CloudCli|RelayClient|HttpClient)/.test(error._tag)) return Console.error(networkHelp);
  if (
    error._tag === "BootServiceCommandError" &&
    Predicate.hasProperty(error, "step") &&
    typeof error.step === "string"
  )
    return Console.error(
      error.step.includes("download")
        ? networkHelp
        : "Use an administrator PowerShell under your own account. Check Task Scheduler and Log on as a batch job, then rerun the same command.",
    );
  return Effect.void;
};

export const withBootMode = <A, E, R>(
  run: Effect.Effect<A, E, R>,
  service: typeof Boot.BootService,
) => Effect.updateService(Effect.tapError(run, explainHostFailure), service, asBootService);
