import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Ref from "effect/Ref";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";

import * as ElectronSafeStorage from "./ElectronSafeStorage.ts";
import * as ForkMacSafeStorage from "./forkMacSafeStorage.ts";

// The keychain item password and a ciphertext Chromium's macOS os_crypt makes from it, computed
// outside this code (PBKDF2-SHA1 "saltysalt" 1003 with Python, AES-128-CBC with openssl).
const KEYCHAIN_PASSWORD = Buffer.from("safe-storage-test").toString("base64");
const KEYCHAIN_BUILD_PLAINTEXT = "a secret the keychain build saved";
const KEYCHAIN_BUILD_CIPHERTEXT = new Uint8Array(
  Buffer.from("djEwHShqEJPtS1W4zzXXBGeRLbG+aGnpJSsnJOeJWqZ8kAqHfn3VTfbZcpBXlC848mpM", "base64"),
);

const notAsked = Effect.die("the keychain must not be asked");

const withKeyDirectory = <A, E>(
  body: (paths: {
    readonly directory: string;
    readonly keyDirectory: string;
    readonly keyFilePath: string;
  }) => Effect.Effect<A, E, FileSystem.FileSystem>,
) =>
  Effect.gen(function* () {
    const fileSystem = yield* FileSystem.FileSystem;
    const directory = yield* fileSystem.makeTempDirectoryScoped({
      prefix: "t3-fork-safe-storage-",
    });
    return yield* body({
      directory,
      keyDirectory: `${directory}/key`,
      keyFilePath: `${directory}/key/safe-storage-key`,
    });
  }).pipe(Effect.scoped, Effect.provide(NodeServices.layer));

const storage = (
  keyFilePath: string,
  readKeychainPassword: Effect.Effect<
    Option.Option<string>,
    ForkMacSafeStorage.ForkMacKeychainReadError
  >,
) =>
  ForkMacSafeStorage.make({ keyFilePath: Effect.succeed(keyFilePath), readKeychainPassword }).pipe(
    Effect.provide(NodeServices.layer),
  );

// Electron's own methods, each of which would ask the login keychain.
const electronKeychainApi = (): ForkMacSafeStorage.AsyncSafeStorageApi => ({
  isEncryptionAvailable: () => true,
  isAsyncEncryptionAvailable: () => Promise.resolve(true),
  encryptStringAsync: () => Promise.reject(new Error("keychain")),
  decryptStringAsync: () => Promise.reject(new Error("keychain")),
});

const keyFileState = (keyFilePath: string) =>
  Effect.gen(function* () {
    const fileSystem = yield* FileSystem.FileSystem;
    const info = yield* fileSystem.stat(keyFilePath);
    return {
      mode: info.mode & 0o777,
      contents: yield* fileSystem.readFileString(keyFilePath),
    };
  });

describe("ForkMacSafeStorage", () => {
  it.effect(
    "the first start after the update moves the keychain key into a 0600 file and reads old secrets",
    () =>
      withKeyDirectory(({ keyFilePath }) =>
        Effect.gen(function* () {
          const keychainReads = yield* Ref.make(0);
          const safeStorage = yield* storage(
            keyFilePath,
            Ref.update(keychainReads, (count) => count + 1).pipe(
              Effect.as(Option.some(KEYCHAIN_PASSWORD)),
            ),
          );

          assert.isTrue(yield* safeStorage.isEncryptionAvailable);
          assert.equal(
            yield* safeStorage.decryptString(KEYCHAIN_BUILD_CIPHERTEXT),
            KEYCHAIN_BUILD_PLAINTEXT,
          );
          assert.deepEqual(yield* keyFileState(keyFilePath), {
            mode: 0o600,
            contents: KEYCHAIN_PASSWORD,
          });
          assert.equal(yield* Ref.get(keychainReads), 1);
        }),
      ),
  );

  it.effect("a later start reads the key file and never asks the keychain", () =>
    withKeyDirectory(({ keyFilePath }) =>
      Effect.gen(function* () {
        yield* (yield* storage(keyFilePath, Effect.succeedSome(KEYCHAIN_PASSWORD)))
          .isEncryptionAvailable;

        const safeStorage = yield* storage(keyFilePath, notAsked);
        const ciphertext = yield* safeStorage.encryptString("written after the update");
        assert.equal(yield* safeStorage.decryptString(ciphertext), "written after the update");
        assert.equal(
          yield* safeStorage.decryptString(KEYCHAIN_BUILD_CIPHERTEXT),
          KEYCHAIN_BUILD_PLAINTEXT,
        );
      }),
    ),
  );

  it.effect("a start stopped half-way leaves no key file, and the next start moves the key", () =>
    withKeyDirectory(({ keyDirectory, keyFilePath }) =>
      Effect.gen(function* () {
        const fileSystem = yield* FileSystem.FileSystem;
        const asked = yield* Deferred.make<void>();
        const stopped = yield* storage(
          keyFilePath,
          Deferred.succeed(asked, undefined).pipe(Effect.andThen(Effect.never)),
        );
        const fiber = yield* Effect.forkChild(stopped.isEncryptionAvailable);
        yield* Deferred.await(asked);
        yield* Fiber.interrupt(fiber);
        assert.isFalse(yield* fileSystem.exists(keyFilePath));
        // A start killed between writing its temporary file and linking it leaves this behind.
        yield* fileSystem.makeDirectory(keyDirectory, { recursive: true });
        yield* fileSystem.writeFileString(`${keyFilePath}.stale.tmp`, "half");

        const next = yield* storage(keyFilePath, Effect.succeedSome(KEYCHAIN_PASSWORD));
        assert.equal(
          yield* next.decryptString(KEYCHAIN_BUILD_CIPHERTEXT),
          KEYCHAIN_BUILD_PLAINTEXT,
        );
        assert.equal((yield* keyFileState(keyFilePath)).contents, KEYCHAIN_PASSWORD);
      }),
    ),
  );

  it.effect("a fresh install creates a new 0600 key that the next start keeps", () =>
    withKeyDirectory(({ keyFilePath }) =>
      Effect.gen(function* () {
        const first = yield* storage(keyFilePath, Effect.succeedNone);
        const ciphertext = yield* first.encryptString("first secret");
        const state = yield* keyFileState(keyFilePath);
        assert.equal(state.mode, 0o600);
        assert.notEqual(state.contents, "");

        const next = yield* storage(keyFilePath, notAsked);
        assert.equal(yield* next.decryptString(ciphertext), "first secret");
      }),
    ),
  );

  it.effect("an empty or unreadable key file reads as unavailable and is never replaced", () =>
    withKeyDirectory(({ directory, keyDirectory, keyFilePath }) =>
      Effect.gen(function* () {
        const fileSystem = yield* FileSystem.FileSystem;
        yield* fileSystem.makeDirectory(keyDirectory, { recursive: true });
        yield* fileSystem.writeFileString(keyFilePath, "");
        const empty = yield* storage(keyFilePath, notAsked);
        const emptyError = yield* Effect.flip(empty.isEncryptionAvailable);
        assert.equal(emptyError._tag, "ElectronSafeStorageAvailabilityError");
        assert.equal(yield* fileSystem.readFileString(keyFilePath), "");

        const unreadablePath = `${directory}/unreadable`;
        yield* fileSystem.makeDirectory(unreadablePath);
        const unreadable = yield* storage(unreadablePath, notAsked);
        const unreadableError = yield* Effect.flip(unreadable.isEncryptionAvailable);
        assert.equal(unreadableError._tag, "ElectronSafeStorageAvailabilityError");
        assert.equal((yield* fileSystem.stat(unreadablePath)).type, "Directory");
      }),
    ),
  );

  it.effect("a refused keychain prompt writes nothing, and the next use asks again", () =>
    withKeyDirectory(({ keyFilePath }) =>
      Effect.gen(function* () {
        const fileSystem = yield* FileSystem.FileSystem;
        const keychainReads = yield* Ref.make(0);
        const safeStorage = yield* storage(
          keyFilePath,
          Effect.gen(function* () {
            if ((yield* Ref.getAndUpdate(keychainReads, (count) => count + 1)) === 0) {
              return yield* new ForkMacSafeStorage.ForkMacKeychainReadError({
                detail: "user canceled",
              });
            }
            return Option.some(KEYCHAIN_PASSWORD);
          }),
        );

        const refused = yield* Effect.flip(safeStorage.isEncryptionAvailable);
        assert.equal(refused._tag, "ElectronSafeStorageAvailabilityError");
        assert.isFalse(yield* fileSystem.exists(keyFilePath));

        assert.isTrue(yield* safeStorage.isEncryptionAvailable);
        assert.equal(
          yield* safeStorage.decryptString(KEYCHAIN_BUILD_CIPHERTEXT),
          KEYCHAIN_BUILD_PLAINTEXT,
        );
      }),
    ),
  );

  it.effect("two fresh starts at once end up with the key the first one stored", () =>
    withKeyDirectory(({ keyFilePath }) =>
      Effect.gen(function* () {
        const asked = yield* Deferred.make<void>();
        const release = yield* Deferred.make<void>();
        const slow = yield* storage(
          keyFilePath,
          Deferred.succeed(asked, undefined).pipe(
            Effect.andThen(Deferred.await(release)),
            Effect.as(Option.none<string>()),
          ),
        );
        const slowStart = yield* Effect.forkChild(slow.isEncryptionAvailable);
        yield* Deferred.await(asked);

        const fast = yield* storage(keyFilePath, Effect.succeedNone);
        const ciphertext = yield* fast.encryptString("stored by the fast start");
        yield* Deferred.succeed(release, undefined);
        assert.isTrue(yield* Fiber.join(slowStart));
        assert.equal(yield* slow.decryptString(ciphertext), "stored by the fast start");
      }),
    ),
  );

  it.effect(
    "Clerk's token store reads its old token with the key file and never asks the keychain",
    () =>
      withKeyDirectory(({ keyFilePath }) =>
        Effect.gen(function* () {
          const keychainApi = electronKeychainApi();
          const original = { ...keychainApi };
          const safeStorage = yield* storage(keyFilePath, Effect.succeedSome(KEYCHAIN_PASSWORD));
          const restore = ForkMacSafeStorage.routeAsyncSafeStorage(keychainApi, safeStorage);

          assert.isFalse(keychainApi.isEncryptionAvailable());
          assert.isTrue(yield* Effect.promise(() => keychainApi.isAsyncEncryptionAvailable()));
          assert.deepEqual(
            yield* Effect.promise(() =>
              keychainApi.decryptStringAsync(Buffer.from(KEYCHAIN_BUILD_CIPHERTEXT)),
            ),
            { result: KEYCHAIN_BUILD_PLAINTEXT, shouldReEncrypt: false },
          );
          const token = yield* Effect.promise(() => keychainApi.encryptStringAsync("new token"));
          assert.equal(yield* safeStorage.decryptString(token), "new token");

          restore();
          assert.deepEqual(keychainApi, original);
        }),
      ),
  );

  it.effect("with no key Clerk gets no cipher, so it keeps its stored token", () =>
    withKeyDirectory(({ keyFilePath }) =>
      Effect.gen(function* () {
        const keychainApi = electronKeychainApi();
        const safeStorage = yield* storage(
          keyFilePath,
          Effect.fail(new ForkMacSafeStorage.ForkMacKeychainReadError({ detail: "user canceled" })),
        );
        ForkMacSafeStorage.routeAsyncSafeStorage(keychainApi, safeStorage);

        assert.isFalse(yield* Effect.promise(() => keychainApi.isAsyncEncryptionAvailable()));
        assert.isFalse(keychainApi.isEncryptionAvailable());
      }),
    ),
  );

  it.effect("listed after upstream's layer, it replaces upstream's service on macOS only", () =>
    withKeyDirectory(({ keyDirectory, keyFilePath }) =>
      Effect.gen(function* () {
        const fileSystem = yield* FileSystem.FileSystem;
        yield* fileSystem.makeDirectory(keyDirectory, { recursive: true });
        yield* fileSystem.writeFileString(keyFilePath, KEYCHAIN_PASSWORD);
        const keychainApi = electronKeychainApi();
        const forkLayer = ForkMacSafeStorage.layerWith({
          appName: () => "t3code",
          userDataPath: () => keyDirectory,
          safeStorage: () => keychainApi,
        });
        const noKeychain = ChildProcessSpawner.make(() =>
          Effect.die("the keychain must not be asked"),
        );
        const decryptOn = (platform: NodeJS.Platform) =>
          Effect.gen(function* () {
            const safeStorage = yield* ElectronSafeStorage.ElectronSafeStorage;
            return yield* safeStorage.decryptString(KEYCHAIN_BUILD_CIPHERTEXT);
          }).pipe(
            Effect.provide(
              Layer.mergeAll(ElectronSafeStorage.layer, forkLayer).pipe(
                Layer.provide(
                  Layer.mergeAll(
                    Layer.succeed(HostProcess.Platform, platform),
                    Layer.succeed(ChildProcessSpawner.ChildProcessSpawner, noKeychain),
                  ),
                ),
                Layer.provide(NodeServices.layer),
              ),
            ),
          );

        assert.equal(yield* decryptOn("darwin"), KEYCHAIN_BUILD_PLAINTEXT);
        // Upstream's service calls Electron itself, which a test process does not have.
        for (const platform of ["linux", "win32"] as const) {
          const upstream = yield* Effect.flip(decryptOn(platform));
          assert.equal(upstream._tag, "ElectronSafeStorageDecryptError");
        }
        assert.isTrue(keychainApi.isEncryptionAvailable());
      }),
    ),
  );
});
