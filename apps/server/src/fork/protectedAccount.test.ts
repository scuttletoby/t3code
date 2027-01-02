/**
 * Fork: with two accounts signed in, the one that was not picked gets nothing of a protected
 * project. The callers are found in the source, not listed here: a new one is run as it is written,
 * and one that forgets the project, or goes around the shared way, turns this red.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import {
  EventId,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  ProviderSessionId,
  ProviderThreadId,
  type ServerProvider,
  TextGenerationError,
  ThreadId,
  DEFAULT_SPEECH_TRANSCRIPTION_OPTIONS,
} from "@t3tools/contracts";
import type { AnyProviderDriver, ProviderInstance } from "@t3tools/provider-core/server/driver";
import type { ProviderDriverError } from "@t3tools/provider-core/server/errors";
import { makeProviderFailure } from "@t3tools/provider-core/server/failure";
import * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as TextGenerationOperations from "@t3tools/provider-core/server/textGenerationOperations";
import * as TestSourceControlHost from "@t3tools/source-control-testing/TestSourceControlHost";
import { providerAccountIdentity } from "@t3tools/shared/usageLimits";
import * as Cause from "effect/Cause";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as FileSystem from "effect/FileSystem";
import * as FetchHttpClient from "effect/http/FetchHttpClient";
import * as HttpClient from "effect/http/HttpClient";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Redacted from "effect/Redacted";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";

import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ServerConfig from "../config.ts";
import { makeTurnInput } from "../orchestration-v2/Adapters/AcpAdapter.testkit.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as ProviderInstallationGate from "../provider/ProviderInstallationGate.ts";
import * as ProviderInstanceRegistry from "../provider/ProviderInstanceRegistry.ts";
import * as SecretResolverLayer from "../secrets/SecretResolver.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as SourceControlProviderRegistry from "../sourceControl/SourceControlProviderRegistry.ts";
import * as CloudSpeech from "../speech/CloudSpeech.ts";
import * as TextGeneration from "../textGeneration/TextGeneration.ts";
import * as VcsDriverRegistry from "../vcs/VcsDriverRegistry.ts";
import * as VcsProcess from "../vcs/VcsProcess.ts";
import { onlyPicked } from "./protectedAccount.ts";
import * as ProtectedAccountCheck from "./protectedAccountCheck.ts";
import type { ProtectedRecord } from "./protectedRecord.ts";
import { recordOfPicks, settingsWithRecord } from "./protectedRecord.testkit.ts";

const PICKED = ProviderInstanceId.make("codex");
const OTHER = ProviderInstanceId.make("codex_second");
const CODEX = ProviderDriverKind.make("codex");
const PROJECT = ProjectId.make("protected");
const OTHER_PROJECT = ProjectId.make("protected-too");
const PICKED_LOGIN = "picked@example.test";

const ONE_PROJECT = recordOfPicks({ [PROJECT]: PICKED });
/** Both accounts are picked, each for its own project: the registry starts both. */
const TWO_PROJECTS = recordOfPicks({ [PROJECT]: PICKED, [OTHER_PROJECT]: OTHER });

type Answer = "text" | "failure" | "defect";
interface Account {
  readonly id: ProviderInstanceId;
  readonly answer?: Answer;
  readonly provider?: Partial<ServerProvider>;
}

const providerOf = (account: Account): ServerProvider => ({
  instanceId: account.id,
  driver: CODEX,
  enabled: true,
  installed: true,
  status: "ready",
  auth: {
    status: "authenticated",
    email: account.id === PICKED ? PICKED_LOGIN : "second@example.test",
  },
  version: null,
  checkedAt: "1970-01-01T00:00:00Z",
  models: [],
  slashCommands: [],
  skills: [],
  ...account.provider,
});

const REPLIES: Readonly<Record<TextGenerationOperations.Operation, unknown>> = {
  generateCommitMessage: { subject: "From a model", body: "", branch: "from-a-model" },
  generatePrContent: { title: "From a model", body: "" },
  generateBranchName: { branch: "from-a-model" },
  generateThreadTitle: { title: "From a model" },
  generateReviewGuide: { stops: [] },
  generateTranscriptionPostProcessing: { transcription: "From a model" },
};

const SESSION_CALLS = [
  "listSessions",
  "logout",
  "deleteSession",
  "listProviders",
  "setProvider",
  "disableProvider",
];

/** A signed-in account that notes everything it is sent: `title texts` and session calls alike. */
const instanceOf = (account: Account, sent: Array<string>): ProviderInstance => {
  const provider = providerOf(account);
  const note = (what: string) => Effect.sync(() => void sent.push(`${account.id} ${what}`));
  const runner: TextGenerationOperations.Runner = (request) =>
    note(request.operation).pipe(
      Effect.andThen(
        account.answer === "defect"
          ? Effect.die("the provider broke")
          : account.answer === "failure"
            ? Effect.fail(new TextGenerationError({ operation: request.operation, detail: "down" }))
            : TextGenerationOperations.decodeJsonReply(
                request,
                "Test",
                JSON.stringify(REPLIES[request.operation]),
              ),
      ),
    );
  const runtime = Object.fromEntries(
    Object.keys(ProtectedAccountCheck.CARRIES_TEXT).map((name) => [name, () => note(name)]),
  );
  return {
    instanceId: account.id,
    driverKind: CODEX,
    continuationIdentity: { driverKind: CODEX, continuationKey: account.id },
    displayName: undefined,
    enabled: true,
    investigatesCheckout: true,
    snapshot: {
      resolveMaintenance: () => Effect.die("not used"),
      getSnapshot: Effect.sync(() => ({ ...provider, ...account.provider })),
      refresh: Effect.succeed(provider),
      streamChanges: Stream.empty,
      applyUsageLimits: () => Effect.void,
    },
    textGeneration: TextGenerationOperations.fromRunner("Test", runner),
    orchestrationAdapter: {
      instanceId: account.id,
      driver: CODEX,
      getCapabilities: () => Effect.die("not used"),
      planSelectionTransition: () => Effect.die("not used"),
      openSession: () => note("openSession").pipe(Effect.as(runtime)),
    },
    snapshotForCwd: () => note("snapshotForCwd"),
    acpSessionManagement: Object.fromEntries(SESSION_CALLS.map((name) => [name, () => note(name)])),
  } as unknown as ProviderInstance;
};

const registryOf = (instances: ReadonlyArray<ProviderInstance>) =>
  Layer.effect(
    ProviderInstanceRegistry.ProviderInstanceRegistry,
    Effect.map(ProviderInstanceRegistry.ProviderInstanceRegistry, (empty) =>
      ProviderInstanceRegistry.ProviderInstanceRegistry.of({
        ...empty,
        listInstances: Effect.succeed(instances),
        getInstance: (id) => Effect.succeed(instances.find((one) => one.instanceId === id)),
      }),
    ),
  ).pipe(Layer.provide(ProviderInstanceRegistry.layerEmpty));

const settingsOf = (record: ProtectedRecord | undefined) => {
  const settings = ServerSettings.layerTest({
    providerInstances: { [OTHER]: { driver: CODEX, enabled: true } },
  });
  return record === undefined ? settings : settingsWithRecord(settings, record);
};

const layerNoSourceControl = Layer.effect(
  SourceControlProviderRegistry.SourceControlProviderRegistry,
  SourceControlProviderRegistry.makeWithProviders([]),
).pipe(
  Layer.provide(
    Layer.mergeAll(
      VcsDriverRegistry.layer.pipe(Layer.provide(VcsProcess.layer)),
      TestSourceControlHost.layer(),
      ServerConfig.layerTest(process.cwd(), { prefix: "t3code-protected-account-" }),
      settingsOf(undefined),
    ),
  ),
);

/** The text service as server.ts builds it, over two signed-in accounts. */
const withTexts = <A, E>(
  record: ProtectedRecord | undefined,
  accounts: ReadonlyArray<Account>,
  use: (
    texts: TextGeneration.TextGeneration["Service"],
    sent: ReadonlyArray<string>,
  ) => Effect.Effect<A, E>,
) => {
  const sent: Array<string> = [];
  return TextGeneration.TextGeneration.pipe(
    Effect.flatMap((texts) => use(texts, sent)),
    Effect.provide(
      TextGeneration.layer.pipe(
        Layer.provide(
          Layer.mergeAll(
            registryOf(accounts.map((account) => instanceOf(account, sent))),
            Layer.succeed(
              HttpClient.HttpClient,
              HttpClient.make(() => Effect.die("no text may go over HTTP here")),
            ),
            layerNoSourceControl,
            ProviderInstallationGate.layer,
            settingsOf(record),
          ),
        ),
        Layer.provide(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)),
      ),
    ),
  );
};

const layerSecrets = SecretResolverLayer.layer.pipe(Layer.provide(NodeServices.layer));

interface Source {
  readonly file: string;
  readonly text: string;
}

/** The server's own source, without its tests. */
const serverSources = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const root = yield* path.fromFileUrl(new URL("../", import.meta.url));
  const files = (yield* fs.readDirectory(root, { recursive: true }))
    .map((file) => file.replaceAll("\\", "/"))
    .filter((file) => file.endsWith(".ts") && !/\.(test|testkit)\.ts$|testFixtures/.test(file));
  return yield* Effect.forEach(
    files,
    (file) =>
      fs.readFileString(path.join(root, file)).pipe(Effect.map((text): Source => ({ file, text }))),
    { concurrency: 32 },
  );
});

/** The argument list that opens at `open`, by its brackets. */
const argumentsAt = (text: string, open: number) => {
  let depth = 0;
  for (let index = open; index < text.length; index++) {
    if (text[index] === "(") depth++;
    if (text[index] === ")" && --depth === 0) return text.slice(open, index + 1);
  }
  return text.slice(open);
};

interface Caller {
  readonly file: string;
  readonly operation: TextGenerationOperations.Operation;
  readonly namesProject: boolean;
}

/** These stand behind the shared way: it picks the account, then they do what it asks. */
const BEHIND_THE_TEXT_SERVICE = new Set([
  "textGeneration/TextGeneration.ts",
  "fork/protectedText.ts",
  "provider/Drivers/CodexManagedProvider.ts",
]);

const textCallers = (sources: ReadonlyArray<Source>): ReadonlyArray<Caller> =>
  sources
    .filter(({ file }) => !BEHIND_THE_TEXT_SERVICE.has(file))
    .flatMap(({ file, text }) =>
      Object.keys(REPLIES).flatMap((operation) =>
        [...text.matchAll(new RegExp(`\\.\\s*${operation}\\s*\\(`, "g"))].map((match) => ({
          file,
          operation: operation as TextGenerationOperations.Operation,
          namesProject: /\bprojectId\b/.test(argumentsAt(text, match.index + match[0].length - 1)),
        })),
      ),
    );

/** Texts that belong to no project, and why they need not name one. */
const NO_PROJECT: Readonly<Record<string, string>> = {
  "speech/postProcessing.ts":
    "Dictation names no project. It goes to the picked account only while there is just one.",
};

const INPUTS = {
  cwd: "/tmp",
  message: "Fix the login page\nIt fails on Mondays.",
  linkedContext: "",
  branch: null,
  includeBranch: true,
  stagedSummary: "M\tsrc/login.ts\nA\tsrc/week.ts",
  stagedPatch: "secret patch",
  baseBranch: "main",
  headBranch: "fix/login-page",
  commitSummary: "abc1234 Fix the login page\ndef5678 Add weeks",
  diffSummary: "",
  diffPatch: "secret patch",
  projectCwd: "/tmp",
  number: 1,
  title: "t",
  description: "d",
  baseCommit: "abc",
  settledReview: "",
  prompt: "secret words",
};

/** Runs a caller's text as the caller asks for it, with the other account chosen in the settings. */
const ask = (texts: TextGeneration.TextGeneration["Service"], caller: Caller, model = "m") =>
  (texts[caller.operation] as (input: unknown) => Effect.Effect<unknown, TextGenerationError>)({
    ...INPUTS,
    modelSelection: { instanceId: OTHER, model },
    ...(caller.namesProject ? { projectId: PROJECT } : {}),
  });

const sourcesLayer = Layer.mergeAll(NodeServices.layer);

describe("texts of a protected project", () => {
  it.effect("every caller asks the picked account only, and names its project", () =>
    Effect.gen(function* () {
      const sources = yield* serverSources;
      const callers = textCallers(sources);
      // Each holder of the service was found as a caller, so the search still reads the code right.
      const holders = sources
        .filter(({ text }) => /yield\* TextGeneration\.TextGeneration\b/.test(text))
        .map(({ file }) => file);
      assert.deepStrictEqual(
        [...new Set(callers.map(({ file }) => file))].toSorted(),
        holders.toSorted(),
      );
      assert.sameMembers(
        [...new Set(callers.map(({ operation }) => operation))],
        Object.keys(REPLIES),
      );
      for (const caller of callers) {
        const named = `${caller.file} ${caller.operation}`;
        assert.strictEqual(
          caller.namesProject,
          !(caller.file in NO_PROJECT),
          `${named} does not say which project its text belongs to (projectId)`,
        );
        yield* withTexts(ONE_PROJECT, [{ id: PICKED }, { id: OTHER }], (texts, sent) =>
          Effect.gen(function* () {
            yield* ask(texts, caller);
            assert.deepStrictEqual(sent, [`${PICKED} ${caller.operation}`], named);
          }),
        );
        // Two projects, two picked accounts: without a project nobody is asked.
        yield* withTexts(TWO_PROJECTS, [{ id: PICKED }, { id: OTHER }], (texts, sent) =>
          Effect.gen(function* () {
            yield* ask(texts, caller);
            assert.deepStrictEqual(
              sent,
              caller.namesProject ? [`${PICKED} ${caller.operation}`] : [],
              named,
            );
          }),
        );
      }
    }).pipe(Effect.provide(sourcesLayer)),
  );

  const spent = {
    usageLimits: {
      checkedAt: "1970-01-01T00:00:00Z",
      windows: [{ id: "five_hour", label: "5 hours", usedPercent: 100, resetsAt: null }],
    },
  } as unknown as Partial<ServerProvider>;
  const pickedLogin = providerAccountIdentity(providerOf({ id: PICKED }))!;
  const withLogin = recordOfPicks({ [PROJECT]: { instanceId: PICKED, login: pickedLogin } });

  it.effect.each<{
    readonly state: string;
    readonly record: ProtectedRecord;
    readonly accounts: ReadonlyArray<Account>;
    /** Whether the picked account may be asked at all. */
    readonly asked: boolean;
  }>([
    {
      state: "fails",
      record: ONE_PROJECT,
      accounts: [{ id: PICKED, answer: "failure" }, { id: OTHER }],
      asked: true,
    },
    {
      state: "breaks",
      record: ONE_PROJECT,
      accounts: [{ id: PICKED, answer: "defect" }, { id: OTHER }],
      asked: true,
    },
    {
      state: "has no usage left",
      record: ONE_PROJECT,
      accounts: [{ id: PICKED, provider: spent }, { id: OTHER }],
      asked: false,
    },
    {
      state: "is signed out",
      record: ONE_PROJECT,
      accounts: [{ id: PICKED, provider: { auth: { status: "unauthenticated" } } }, { id: OTHER }],
      asked: false,
    },
    { state: "is gone", record: ONE_PROJECT, accounts: [{ id: OTHER }], asked: false },
    {
      state: "has another login now",
      record: withLogin,
      accounts: [
        {
          id: PICKED,
          provider: { auth: { status: "authenticated", email: "second@example.test" } },
        },
        { id: OTHER },
      ],
      asked: false,
    },
    {
      state: "is not known, as the record cannot be read",
      record: { kind: "unreadable", reason: "damaged" },
      accounts: [{ id: PICKED }, { id: OTHER }],
      asked: false,
    },
  ])(
    "the picked account $state: every text is made without a model",
    ({ record, accounts, asked }) =>
      Effect.gen(function* () {
        const plain: Record<TextGenerationOperations.Operation, unknown> = {
          generateThreadTitle: { title: "Fix the login page" },
          generateBranchName: { branch: "fix-the-login-page" },
          generateCommitMessage: {
            subject: "Update 2 files",
            body: "- Update src/login.ts\n- Add src/week.ts",
            branch: "feature/update-2-files",
          },
          generatePrContent: {
            title: "fix login page",
            body: "- Fix the login page\n- Add weeks",
          },
          generateReviewGuide: undefined,
          generateTranscriptionPostProcessing: { transcription: "" },
        };
        yield* withTexts(record, accounts, (texts, sent) =>
          Effect.gen(function* () {
            for (const operation of Object.keys(plain) as Array<keyof typeof plain>) {
              const text = yield* ask(texts, { file: "", operation, namesProject: true });
              if (plain[operation] !== undefined) assert.deepStrictEqual(text, plain[operation]);
            }
            assert.deepStrictEqual(
              sent,
              asked ? Object.keys(plain).map((operation) => `${PICKED} ${operation}`) : [],
            );
          }),
        );
      }),
  );

  it.effect("with no protected project recorded, the chosen account writes as before", () =>
    withTexts(undefined, [{ id: PICKED }, { id: OTHER }], (texts, sent) =>
      Effect.gen(function* () {
        for (const operation of Object.keys(REPLIES) as Array<TextGenerationOperations.Operation>) {
          yield* ask(texts, { file: "", operation, namesProject: true });
        }
        assert.deepStrictEqual(
          sent,
          Object.keys(REPLIES).map((operation) => `${OTHER} ${operation}`),
        );
      }),
    ),
  );
});

describe("ways around the shared checks", () => {
  /** Each place that may use the thing itself, and why no project's text takes that way out. */
  const ONLY_HERE: ReadonlyArray<{
    readonly what: string;
    readonly pattern: RegExp;
    readonly files: Readonly<Record<string, string>>;
  }> = [
    {
      what: "an account's own text service",
      pattern: /\binstance\.textGeneration\b|\btextGeneration: instance\b/,
      files: {
        "textGeneration/TextGeneration.ts": "after the protected project's own way",
        "fork/protectedText.ts": "that way: the picked account's",
      },
    },
    {
      what: "a text model reached by its own key",
      pattern: /\btextGenerators\.runner\(/,
      files: { "textGeneration/TextGeneration.ts": "after the protected project's own way" },
    },
    {
      what: "an account's sessions",
      pattern: /\.orchestrationAdapter\.openSession\(|\badapter\.openSession\(/,
      files: {
        "provider/ProviderInstanceRegistry.ts": "counts the sessions of an account it started",
        "orchestration-v2/ProviderAdapterRegistry.ts": "reads the checked registry",
        "orchestration-v2/ProviderSessionManager.ts": "asks the adapter registry",
        "fork/mcpProfileTurnCheck.ts": "stands over the checked registry",
        "fork/protectedAccountCheck.ts": "the check",
      },
    },
    {
      what: "the address of a model, voice or usage service",
      pattern:
        /https:\/\/(?:[\w.-]+\.)?(?:openai\.com\/v1|x\.ai|openrouter\.ai|elevenlabs\.io|anthropic\.com|generativelanguage\.googleapis\.com|ingest\.t3\.codes|deepgram\.com|groq\.com|mistral\.ai|cartesia\.ai)/,
      files: {
        "speech/CloudSpeech.ts": "every request goes through noCloudVoice",
        "speech/OpenRouterSignIn.ts": "trades a sign-in code for a key",
        "telemetry/AnalyticsService.ts": "off with a protected project (ManagedPolicy.deniedBy)",
        "provider/CodexChatGptAuth.ts": "signs the account in",
        "provider/CodexChatGptModels.ts": "lists models",
        "provider/CodexManagedRuntime.ts": "the address of an account the registry started",
        "provider/claudeResetCredits.ts": "the account's own usage credits",
        "usage/cliproxyApi.ts": "reads usage",
      },
    },
  ];

  it.effect("are closed: a new user of each one is judged here first", () =>
    Effect.gen(function* () {
      const sources = yield* serverSources;
      const code = sources.map(({ file, text }) => ({
        file,
        text: text.replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, ""),
      }));
      for (const { what, pattern, files } of ONLY_HERE) {
        assert.deepStrictEqual(
          code
            .filter(({ text }) => pattern.test(text))
            .map(({ file }) => file)
            .toSorted(),
          Object.keys(files).toSorted(),
          what,
        );
      }
      const cloud = code.find(({ file }) => file === "speech/CloudSpeech.ts")!.text;
      assert.strictEqual(cloud.match(/\bhttp\s*\.\s*\w+\(/g)?.length, 1);
      assert.match(cloud, /\.execute\(request\)\s*\.pipe\(\s*noCloudVoice\(settings, request\)/);
      // Whoever moves work to another account asks first whether the project may use that one.
      const movers = code.filter(
        ({ file, text }) =>
          /\b(?:moveByOrder|effectiveOrder|switchCandidates)\(/.test(text) &&
          file !== "usage/accountOrder.ts" &&
          file !== "usage/UsagePacingGate.ts",
      );
      assert.isAbove(movers.length, 3);
      for (const { file, text } of movers) {
        assert.match(text, /isProviderInstanceEnabledForProject\(|handoffInstanceBlocked\(/, file);
      }
      const threads = code.find(
        ({ file }) => file === "orchestration-v2/ThreadManagementService.ts",
      )!.text;
      assert.match(
        threads,
        /const isProviderInstanceEnabledForProject:[\s\S]{0,500}?onlyPicked\(serverSettings, input\)/,
      );
    }).pipe(Effect.provide(sourcesLayer)),
  );

  it.effect("no order of accounts is offered another account", () =>
    Effect.gen(function* () {
      const may = (
        protectedProjects: ProtectedRecord | undefined,
        instanceId: ProviderInstanceId,
      ) =>
        Effect.succeed(true).pipe(
          onlyPicked({ protectedProjects }, { projectId: PROJECT, instanceId }),
        );
      assert.isTrue(yield* may(undefined, OTHER));
      assert.isTrue(yield* may(TWO_PROJECTS, PICKED));
      assert.isFalse(yield* may(TWO_PROJECTS, OTHER));
      assert.isFalse(yield* may({ kind: "unreadable", reason: "damaged" }, PICKED));
    }),
  );
});

describe("sessions of a protected project", () => {
  const THREAD = ThreadId.make("thread-protected");
  const OTHER_THREAD = ThreadId.make("thread-protected-too");

  const NOW = DateTime.makeUnsafe("2026-11-20T00:00:00.000Z");
  const threadCreated = (threadId: ThreadId, projectId: ProjectId) =>
    ({
      id: EventId.make(`seed:${threadId}`),
      type: "thread.created",
      threadId,
      occurredAt: NOW,
      payload: {
        ...makeTurnInput({
          threadId,
          instanceId: PICKED,
          providerThread: { id: ProviderThreadId.make(`native:${threadId}`), threadId } as never,
          runtimePolicy: ProviderAdapter.ProviderAdapterRuntimePolicy.make({
            runtimeMode: "full-access",
            interactionMode: "default",
            cwd: "/workspace",
          }),
          now: NOW,
        }).appThread,
        projectId,
      },
    }) as never;

  /** The layer server.ts puts under the orchestration, over two accounts and a thread store. */
  const withSessions = <A, E>(
    record: ProtectedRecord | undefined,
    accounts: ReadonlyArray<Account>,
    use: (
      registry: ProviderInstanceRegistry.ProviderInstanceRegistry["Service"],
      sent: Array<string>,
      raw: ReadonlyArray<ProviderInstance>,
    ) => Effect.Effect<A, E>,
  ) => {
    const sent: Array<string> = [];
    const raw = accounts.map((account) => instanceOf(account, sent));
    return Effect.gen(function* () {
      const store = yield* ProjectionStore.ProjectionStoreV2;
      for (const [id, projectId] of [
        [THREAD, PROJECT],
        [OTHER_THREAD, OTHER_PROJECT],
      ] as const) {
        yield* store.apply(threadCreated(id, projectId));
      }
      return yield* use(yield* ProviderInstanceRegistry.ProviderInstanceRegistry, sent, raw);
    }).pipe(
      Effect.provide(
        ProtectedAccountCheck.layer.pipe(
          Layer.provide(registryOf(raw)),
          Layer.provide(settingsOf(record)),
          Layer.provideMerge(
            ProjectionStore.layer.pipe(
              Layer.provide(NodeCrypto.layerDigest),
              Layer.provideMerge(SqlitePersistence.layerMemory),
            ),
          ),
          Layer.provide(NodeServices.layer),
        ),
      ),
    );
  };

  const open = (
    registry: ProviderInstanceRegistry.ProviderInstanceRegistry["Service"],
    instanceId: ProviderInstanceId,
    threadId: ThreadId,
  ) =>
    registry.getInstance(instanceId).pipe(
      Effect.flatMap((instance) =>
        instance!.orchestrationAdapter.openSession({
          threadId,
          providerSessionId: ProviderSessionId.make("session"),
        } as never),
      ),
      Effect.scoped,
    );
  const shown = (exit: Exit.Exit<unknown, unknown>) =>
    Exit.isSuccess(exit)
      ? "ok"
      : makeProviderFailure({ cause: exit.cause, class: "provider_error" }).message;

  it.effect("no call that carries text reaches another account", () =>
    withSessions(TWO_PROJECTS, [{ id: PICKED }, { id: OTHER }], (registry, sent) =>
      Effect.gen(function* () {
        assert.match(
          shown(yield* Effect.exit(open(registry, OTHER, THREAD))),
          /only the account codex may receive its text\. Nothing was sent to codex_second/,
        );
        assert.match(
          shown(yield* Effect.exit(open(registry, PICKED, ThreadId.make("no-such-thread")))),
          /cannot tell which project/,
        );
        assert.deepStrictEqual(sent, []);
        // A session opened for its own project, then handed the other project's thread.
        const session = yield* open(registry, OTHER, OTHER_THREAD);
        sent.length = 0;
        const calls = Object.entries(ProtectedAccountCheck.CARRIES_TEXT).flatMap(
          ([name, carries]) => (carries ? [name] : []),
        );
        for (const name of calls) {
          const call = session[name as keyof typeof session] as unknown as (
            input: unknown,
          ) => Effect.Effect<unknown, ProviderAdapter.ProviderAdapterError>;
          const inputFor = (threadId: ThreadId) =>
            name === "forkThread"
              ? { targetThreadId: threadId }
              : { providerThread: { appThreadId: threadId } };
          assert.match(
            shown(yield* Effect.exit(call(inputFor(THREAD)))),
            /only the account codex may receive its text/,
            name,
          );
          assert.deepStrictEqual(sent, [], name);
          yield* call(inputFor(OTHER_THREAD));
          assert.deepStrictEqual(sent.splice(0), [`${OTHER} ${name}`]);
        }
      }),
    ),
  );

  it.effect("no call that names only a folder starts another account there", () =>
    withSessions(
      recordOfPicks({ [PROJECT]: PICKED, [OTHER_PROJECT]: OTHER }, { "/closed": PROJECT }),
      [{ id: PICKED }, { id: OTHER }],
      (registry, sent) =>
        Effect.gen(function* () {
          const members = Object.entries(ProtectedAccountCheck.STARTS).flatMap(([name, starts]) =>
            starts === "folder" ? [name] : [],
          );
          const callsOf = (instance: ProviderInstance) =>
            members.flatMap((name) => {
              const member = instance[name as keyof ProviderInstance] as unknown;
              return (
                typeof member === "function" ? [[name, member]] : Object.entries(member as object)
              ) as Array<[string, (input: unknown) => Effect.Effect<unknown, ProviderDriverError>]>;
            });
          const inputFor = (name: string, cwd: string) =>
            name === "snapshotForCwd" || name === "listProviders" || name === "logout"
              ? cwd
              : { cwd };
          const picked = callsOf((yield* registry.getInstance(PICKED))!);
          const other = callsOf((yield* registry.getInstance(OTHER))!);
          assert.deepStrictEqual(
            other.map(([name]) => name),
            ["snapshotForCwd", ...SESSION_CALLS],
          );
          for (const [name, call] of other) {
            const exit = yield* Effect.exit(call(inputFor(name, "/closed")));
            assert.match(
              Exit.isFailure(exit) ? Cause.pretty(exit.cause) : "ok",
              /only the account codex may receive its text/,
              name,
            );
          }
          assert.deepStrictEqual(sent, []);
          for (const [name, call] of picked) yield* call(inputFor(name, "/closed"));
          assert.deepStrictEqual(
            sent,
            picked.map(([name]) => `${PICKED} ${name}`),
          );
        }),
    ),
  );

  it.effect("another login on the picked account stops its open session", () => {
    const login = providerAccountIdentity(providerOf({ id: PICKED }))!;
    const picked: { id: ProviderInstanceId; provider: Partial<ServerProvider> } = {
      id: PICKED,
      provider: {},
    };
    return withSessions(
      recordOfPicks({ [PROJECT]: { instanceId: PICKED, login } }),
      [picked],
      (registry, sent) =>
        Effect.gen(function* () {
          const session = yield* open(registry, PICKED, THREAD);
          const start = session.startTurn({
            appThread: { projectId: PROJECT },
            threadId: THREAD,
          } as never);
          yield* start;
          picked.provider = { auth: { status: "authenticated", email: "second@example.test" } };
          assert.match(shown(yield* Effect.exit(start)), /signed in with another login/);
          picked.provider = { auth: { status: "unknown" } };
          assert.match(shown(yield* Effect.exit(start)), /cannot tell which login/);
          assert.deepStrictEqual(sent, [`${PICKED} openSession`, `${PICKED} startTurn`]);
        }),
    );
  });

  it.effect("with no protected project recorded, the accounts are handed on untouched", () =>
    withSessions(undefined, [{ id: PICKED }, { id: OTHER }], (registry, _sent, raw) =>
      Effect.gen(function* () {
        assert.strictEqual(yield* registry.getInstance(OTHER), raw[1]);
      }),
    ),
  );
});

describe("the rest that leaves the computer", () => {
  /** The real settings service, over a loaded policy that holds the record. */
  const layerLoaded = ServerSettings.layer.pipe(
    Layer.provide(ServerSecretStore.layer),
    Layer.provideMerge(
      Layer.effect(
        ManagedPolicy.ManagedPolicy,
        Effect.map(ManagedPolicy.ManagedPolicy, (policy) =>
          ManagedPolicy.ManagedPolicy.of({ ...policy, protectedProjects: ONE_PROJECT }),
        ),
      ).pipe(Layer.provide(ManagedPolicy.layerTest())),
    ),
    Layer.provide(Layer.fresh(SqlitePersistence.layerMemory)),
    Layer.provide(
      Layer.fresh(ServerConfig.layerTest(process.cwd(), { prefix: "t3code-protected-policy-" })),
    ),
    Layer.provideMerge(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)),
  );

  it.effect("no other account starts, also one that is added or changed later", () =>
    Effect.gen(function* () {
      const started: Array<string> = [];
      const driver = {
        driverKind: CODEX,
        metadata: { displayName: "Codex" },
        configSchema: Schema.Struct({}),
        defaultConfig: () => ({}),
        create: ({ instanceId }: { readonly instanceId: ProviderInstanceId }) =>
          Effect.sync(() => {
            started.push(instanceId);
            return instanceOf({ id: instanceId }, []);
          }),
      } as unknown as AnyProviderDriver<never>;
      const entry = { driver: CODEX, enabled: true };
      const { registry, mutator } = yield* ProviderInstanceRegistry.makeProviderInstanceRegistry({
        drivers: [driver],
        configMap: { [PICKED]: entry, [OTHER]: entry },
      });
      yield* mutator.reconcile({
        [PICKED]: entry,
        [OTHER]: { ...entry, displayName: "Second" },
        [ProviderInstanceId.make("third")]: entry,
      });
      assert.deepStrictEqual(started, [PICKED]);
      assert.isUndefined(yield* registry.getInstance(OTHER));
      const unavailable = yield* registry.listUnavailable;
      assert.deepStrictEqual(
        unavailable.map((one) => one.instanceId),
        [OTHER, "third"],
      );
      assert.match(unavailable[0]!.unavailableReason!, /may only use the account picked for it/);
    }).pipe(Effect.scoped, Effect.provide(layerSecrets.pipe(Layer.provideMerge(layerLoaded)))),
  );

  it.effect("usage events and relay traces are off", () =>
    Effect.gen(function* () {
      const policy = yield* ManagedPolicy.ManagedPolicy;
      assert.isDefined(ManagedPolicy.deniedBy(policy, "telemetry"));
      const { protectedProjects: _, ...without } = policy;
      assert.isUndefined(ManagedPolicy.deniedBy(without, "telemetry"));
    }).pipe(Effect.provide(layerLoaded)),
  );

  it.effect("no cloud voice service is called", () => {
    const addresses: Array<string> = [];
    const upstream: typeof fetch = async (input) => {
      addresses.push(String(input));
      return Response.json({ text: "hello", data: [] });
    };
    return Effect.gen(function* () {
      const service = yield* CloudSpeech.CloudSpeech;
      const pcm = new Uint8Array(new Float32Array([0, 0.5]).buffer);
      for (const provider of ["openai", "xai", "openrouter", "elevenlabs"] as const) {
        yield* service.setKey(provider, Redacted.make("chosen"));
        const options = { ...DEFAULT_SPEECH_TRANSCRIPTION_OPTIONS, speechLanguage: "en" };
        const model = provider === "openrouter" ? "acme/transcribe-1" : undefined;
        const refused = yield* Effect.flip(service.transcribe(provider, pcm, options, model));
        assert.strictEqual(refused._tag, "CloudSpeechError");
        if (provider !== "openai") {
          yield* Effect.exit(service.synthesisModels(provider));
          yield* service
            .stream(provider, { text: "secret", speed: 1 } as never)
            .pipe(Stream.runDrain, Effect.exit);
        }
        yield* service.configured(provider);
      }
      assert.deepStrictEqual(addresses, []);
    }).pipe(
      Effect.provide(
        CloudSpeech.layer.pipe(
          Layer.provide(layerSecrets),
          Layer.provide(NodeCrypto.layerSecureRandom),
          Layer.provide(NodeServices.layer),
          Layer.provide(FetchHttpClient.layer),
          Layer.provide(settingsOf(ONE_PROJECT)),
        ),
      ),
      Effect.provideService(FetchHttpClient.Fetch, upstream),
    );
  });
});
