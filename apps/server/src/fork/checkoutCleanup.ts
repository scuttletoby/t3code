import type { OrchestrationV2DomainEvent, ThreadPullRequestLink } from "@t3tools/contracts";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { resolveSpawnCommand } from "@t3tools/shared/shell";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Latch from "effect/Latch";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Stream from "effect/Stream";
import * as ChildProcess from "effect/process/ChildProcess";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";

import * as ServerConfig from "../config.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { forkParked } from "../serverActivation.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import { threadPullRequestKeyOf } from "../sourceControl/threadPullRequests.ts";
import { isDelegatedTask, isEndedTask } from "./delegatedResults/delegatedResults.ts";
import { startRefusal } from "./protectedGate.ts";

export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const path = yield* Path.Path;
    const settings = yield* ServerSettingsService;
    // Read for each batch, so a change needs no restart.
    const readCommand = settings.getSettings.pipe(
      Effect.map((current) => current.checkoutCleanupCommand),
      Effect.orElseSucceed((): ReadonlyArray<string> => []),
    );
    const { stateDir } = yield* ServerConfig.ServerConfig;
    const threads = yield* ThreadManagement.ThreadManagementService;
    const spawner = yield* ChildProcessSpawner.ChildProcessSpawner;
    const ready = yield* Latch.make();
    const pending = new Set<string>();
    // Leave room for the command prefix and quoting on Windows.
    const limit = (yield* HostProcess.Platform) === "win32" ? 12_000 : 96_000;
    let size = 0;
    let overflow = false;
    const add = (selector: string) => {
      if (pending.has(selector)) return;
      if (selector.includes("\0") || size + selector.length + 1 > limit) {
        overflow = true;
        return;
      }
      pending.add(selector);
      size += selector.length + 1;
    };

    // Watch updates repeat snapshots, and completion delivery updates repeat terminal tasks.
    const ended = new Set<string>();
    const firstEnd = (key: string, done: boolean) => {
      if (!done) {
        ended.delete(key);
        return false;
      }
      if (ended.has(key)) return false;
      if (ended.size >= 4096) ended.delete(ended.values().next().value!);
      ended.add(key);
      return true;
    };
    const pullRequest = (link: ThreadPullRequestLink) => {
      const { snapshot } = link;
      if (link.source === "stack-dismissed" || snapshot === null) return;
      if (
        firstEnd(
          threadPullRequestKeyOf(link),
          snapshot.state === "merged" || snapshot.state === "closed",
        )
      ) {
        add(`--branch=${snapshot.headBranch}`);
      }
    };
    const collect = Effect.fnUntraced(function* (event: OrchestrationV2DomainEvent) {
      switch (event.type) {
        case "thread.archived":
        case "thread.deleted":
        case "thread.settled":
          add(`--thread=${event.threadId}`);
          if (event.payload.worktreePath) add(`--path=${event.payload.worktreePath}`);
          break;
        case "subagent.updated": {
          const task = event.payload;
          if (
            isDelegatedTask(task) &&
            task.childThreadId !== null &&
            firstEnd(`task:${task.id}`, isEndedTask(task))
          ) {
            add(`--thread=${task.childThreadId}`);
          }
          break;
        }
        case "run.updated": {
          // A task delegated here by another server has its subagent row only on the parent.
          if (!ThreadManagement.isTerminalRunStatus(event.payload.status)) return;
          const shell = yield* threads
            .getThreadShell(event.threadId)
            .pipe(Effect.orElseSucceed(() => null));
          if (shell?.delegatedFrom == null || !firstEnd(`run:${event.payload.id}`, true)) return;
          add(`--thread=${event.threadId}`);
          break;
        }
        case "thread.pull-request-link-updated":
          pullRequest(event.payload);
          break;
        case "thread.pull-request-synced":
          for (const link of event.payload.pullRequests ?? []) pullRequest(link);
          break;
        default:
          return;
      }
      if (pending.size || overflow) yield* ready.open;
    });

    let warned = false;
    const flush = Effect.fn("CheckoutCleanup.flush")(function* () {
      yield* ready.await;
      yield* Effect.sleep(Duration.seconds(1));
      yield* ready.close;
      const batch = [...pending];
      pending.clear();
      size = 0;
      const [program, ...prefix] = yield* readCommand;
      // It runs git in every checkout, as the person.
      const closed = program && (yield* startRefusal(settings, undefined));
      if (closed) {
        overflow = false;
        if (!warned) yield* Effect.logWarning(`checkout-cleanup not run: ${closed}`);
        warned = true;
        return;
      }
      if (program === undefined) {
        overflow = false;
        warned = false;
        return;
      }
      if (overflow) {
        overflow = false;
        yield* Effect.logWarning(
          "checkout-cleanup skipped oversized event arguments. Use checkout-cleanup run to catch up",
        );
      }
      if (!batch.length) return;
      const started = yield* resolveSpawnCommand(program, [...prefix, "event", ...batch]);
      const refusal = !path.isAbsolute(program)
        ? "must start with the full path of a program"
        : started.shell
          ? "names a .cmd or .bat file, which Windows runs only through a shell; name the program it starts"
          : null;
      if (refusal !== null) {
        if (!warned) {
          yield* Effect.logWarning(`checkout-cleanup not run: checkoutCleanupCommand ${refusal}`);
        }
        warned = true;
        return;
      }
      const child = ChildProcess.make(started.command, started.args, {
        cwd: stateDir,
        shell: false,
        windowsHide: true,
        stdin: "ignore",
        stdout: "ignore",
        stderr: "ignore",
        forceKillAfter: Duration.seconds(2),
      });
      const result = yield* spawner.exitCode(child).pipe(
        Effect.timeout(Duration.minutes(5)),
        Effect.match({
          onFailure: (error) =>
            error._tag === "TimeoutError" ? "timed out" : `failed (${error.reason._tag})`,
          onSuccess: (code) => (code === 0 ? null : `exited with code ${code}`),
        }),
        Effect.catchCause(() => Effect.succeed("could not start")),
      );
      if (result !== null && !warned) yield* Effect.logWarning(`checkout-cleanup ${result}`);
      warned = result !== null;
    });
    yield* forkParked(Effect.forever(flush()));
    yield* forkParked(
      Stream.runForEach(threads.streamReactorEvents("lifecycle"), collect).pipe(
        Effect.catchCause((cause) =>
          Effect.logWarning("checkout-cleanup event stream failed", { cause }),
        ),
      ),
    );
  }),
);
