// oxlint-disable effecttsgo/node-builtin-import -- Chromium's macOS cipher (PBKDF2-SHA1, AES-128-CBC) needs `node:crypto`.
import * as NodeCrypto from "node:crypto";

import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";
import * as ChildProcess from "effect/process/ChildProcess";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";
import * as Electron from "electron";

import * as ElectronSafeStorage from "./ElectronSafeStorage.ts";

// Fork: macOS keeps Electron's safe-storage key in a file only the user can read, so a
// self-signed update (new code hash, no team id) no longer stops the window on a keychain prompt.
// The file holds the keychain item's password itself, so ciphertexts keep Chromium's format and
// both directions of an update or rollback decrypt each other's data.

const KEY_FILE_NAME = "safe-storage-key";
const KEYCHAIN_ITEM_NOT_FOUND_EXIT = 44;
const SECURITY_TOOL = "/usr/bin/security";

// Chromium's os_crypt on macOS: "v10" + AES-128-CBC, key PBKDF2-SHA1(password, "saltysalt", 1003).
const CIPHERTEXT_PREFIX = new TextEncoder().encode("v10");
const CBC_IV = new Uint8Array(16).fill(0x20);
const deriveKey = (password: Uint8Array) =>
  NodeCrypto.pbkdf2Sync(password, "saltysalt", 1003, 16, "sha1");

export class ForkMacSafeStorageKeyFileError extends Schema.TaggedError<ForkMacSafeStorageKeyFileError>()(
  "ForkMacSafeStorageKeyFileError",
  {
    operation: Schema.Literals(["read", "write"]),
    path: Schema.String,
    cause: Schema.Defect(),
  },
) {
  override get message(): string {
    return `Could not ${this.operation} the safe-storage key file at ${this.path}; it is never replaced, so saved secrets stay recoverable once it is readable.`;
  }
}

export class ForkMacKeychainReadError extends Schema.TaggedError<ForkMacKeychainReadError>()(
  "ForkMacKeychainReadError",
  {
    detail: Schema.String,
    cause: Schema.optional(Schema.Defect()),
  },
) {
  override get message(): string {
    return `Could not copy the safe-storage key out of the login keychain (${this.detail}); the next use asks again.`;
  }
}

export const make = Effect.fn("ForkMacSafeStorage.make")(function* (input: {
  readonly keyFilePath: Effect.Effect<string>;
  /** `None` when the keychain has no item: a fresh install. */
  readonly readKeychainPassword: Effect.Effect<Option.Option<string>, ForkMacKeychainReadError>;
}) {
  const fileSystem = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;

  const keyFileError = (operation: "read" | "write", keyFilePath: string, cause: unknown) =>
    new ForkMacSafeStorageKeyFileError({ operation, path: keyFilePath, cause });

  const readKeyFile = Effect.fn("ForkMacSafeStorage.readKeyFile")(function* (keyFilePath: string) {
    const contents = yield* fileSystem.readFile(keyFilePath).pipe(
      Effect.asSome,
      Effect.catchTags({
        PlatformError: (error) =>
          error.reason._tag === "NotFound"
            ? Effect.succeedNone
            : Effect.fail(keyFileError("read", keyFilePath, error)),
      }),
    );
    if (Option.isSome(contents) && contents.value.length === 0) {
      return yield* keyFileError("read", keyFilePath, "the key file is empty");
    }
    return contents;
  });

  // Never replaces a key file: a start that loses the race reads the winner's key instead.
  const storeKeyFile = Effect.fn("ForkMacSafeStorage.storeKeyFile")(function* (
    keyFilePath: string,
    password: Uint8Array,
  ) {
    const tempPath = `${keyFilePath}.${NodeCrypto.randomUUID()}.tmp`;
    const linked = yield* Effect.gen(function* () {
      yield* fileSystem.makeDirectory(path.dirname(keyFilePath), { recursive: true });
      yield* Effect.scoped(
        Effect.gen(function* () {
          const file = yield* fileSystem.open(tempPath, { flag: "wx", mode: 0o600 });
          yield* file.writeAll(password);
          yield* file.sync;
        }),
      );
      return yield* fileSystem.link(tempPath, keyFilePath).pipe(
        Effect.as(true),
        Effect.catchTags({
          PlatformError: (error) =>
            error.reason._tag === "AlreadyExists" ? Effect.succeed(false) : Effect.fail(error),
        }),
      );
    }).pipe(
      Effect.mapError((error) => keyFileError("write", keyFilePath, error)),
      Effect.ensuring(fileSystem.remove(tempPath).pipe(Effect.ignore)),
    );
    if (linked) return password;
    const winner = yield* readKeyFile(keyFilePath);
    if (Option.isNone(winner)) {
      return yield* keyFileError("write", keyFilePath, "the key file vanished after a race");
    }
    return winner.value;
  });

  const loadKey = Effect.gen(function* () {
    const keyFilePath = yield* input.keyFilePath;
    const stored = yield* readKeyFile(keyFilePath);
    if (Option.isSome(stored)) return deriveKey(stored.value);
    const fromKeychain = yield* input.readKeychainPassword;
    const password = Option.match(fromKeychain, {
      onNone: () => NodeCrypto.randomBytes(16).toString("base64"),
      onSome: (value) => value,
    });
    const kept = yield* storeKeyFile(keyFilePath, new TextEncoder().encode(password));
    yield* Effect.logInfo(
      Option.isSome(fromKeychain)
        ? "Moved the safe-storage key from the login keychain into its key file."
        : "Created a safe-storage key file for a new install.",
      { keyFilePath },
    );
    return deriveKey(kept);
  }).pipe(
    Effect.tapError((error) => Effect.logWarning("Safe storage is unavailable.", { error })),
    Effect.withSpan("ForkMacSafeStorage.loadKey"),
  );
  // A failure is not kept: the next use asks the keychain (or reads the file) again.
  const key = yield* Effect.cachedWithTTL(loadKey, (exit) =>
    Exit.isSuccess(exit) ? Duration.infinity : Duration.zero,
  );

  return ElectronSafeStorage.ElectronSafeStorage.of({
    // Callers check this before decrypting, so a missing key reads as unavailable, never as a
    // ciphertext to give up on.
    isEncryptionAvailable: key.pipe(
      Effect.as(true),
      Effect.mapError(
        (cause) => new ElectronSafeStorage.ElectronSafeStorageAvailabilityError({ cause }),
      ),
    ),
    encryptString: Effect.fn("ForkMacSafeStorage.encryptString")(function* (value) {
      const derived = yield* key.pipe(
        Effect.mapError(
          (cause) => new ElectronSafeStorage.ElectronSafeStorageEncryptError({ cause }),
        ),
      );
      return yield* Effect.try({
        try: () => {
          const cipher = NodeCrypto.createCipheriv("aes-128-cbc", derived, CBC_IV);
          return new Uint8Array(
            Buffer.concat([CIPHERTEXT_PREFIX, cipher.update(value, "utf8"), cipher.final()]),
          );
        },
        catch: (cause) => new ElectronSafeStorage.ElectronSafeStorageEncryptError({ cause }),
      });
    }),
    decryptString: Effect.fn("ForkMacSafeStorage.decryptString")(function* (value) {
      const derived = yield* key.pipe(
        Effect.mapError(
          (cause) => new ElectronSafeStorage.ElectronSafeStorageDecryptError({ cause }),
        ),
      );
      return yield* Effect.try({
        try: () => {
          const prefix = value.subarray(0, CIPHERTEXT_PREFIX.length);
          if (!Buffer.from(prefix).equals(CIPHERTEXT_PREFIX)) {
            throw new Error("Ciphertext does not carry the v10 prefix.");
          }
          const decipher = NodeCrypto.createDecipheriv("aes-128-cbc", derived, CBC_IV);
          return Buffer.concat([
            decipher.update(value.subarray(CIPHERTEXT_PREFIX.length)),
            decipher.final(),
          ]).toString("utf8");
        },
        catch: (cause) => new ElectronSafeStorage.ElectronSafeStorageDecryptError({ cause }),
      });
    }),
    selectedStorageBackend: Effect.succeedNone,
  });
});

const readKeychainPassword = (appName: string) =>
  Effect.scoped(
    Effect.gen(function* () {
      const spawner = yield* ChildProcessSpawner.ChildProcessSpawner;
      // The security tool's own prompt runs outside the app, so the window stays usable meanwhile.
      const handle = yield* spawner.spawn(
        ChildProcess.make(
          SECURITY_TOOL,
          ["find-generic-password", "-w", "-s", `${appName} Safe Storage`, "-a", `${appName} Key`],
          { stdin: "ignore", stderr: "ignore" },
        ),
      );
      const [stdout, exitCode] = yield* Effect.all(
        [Stream.mkString(Stream.decodeText(handle.stdout)), handle.exitCode],
        { concurrency: 2 },
      );
      if (exitCode === KEYCHAIN_ITEM_NOT_FOUND_EXIT) return Option.none<string>();
      if (exitCode !== 0) {
        return yield* new ForkMacKeychainReadError({ detail: `security exited with ${exitCode}` });
      }
      const password = stdout.endsWith("\n") ? stdout.slice(0, -1) : stdout;
      if (password.length === 0) {
        return yield* new ForkMacKeychainReadError({ detail: "the keychain item is empty" });
      }
      return Option.some(password);
    }),
  ).pipe(
    Effect.catchTags({
      PlatformError: (cause) =>
        Effect.fail(new ForkMacKeychainReadError({ detail: "security did not run", cause })),
    }),
  );

export type AsyncSafeStorageApi = Pick<
  Electron.SafeStorage,
  | "isEncryptionAvailable"
  | "isAsyncEncryptionAvailable"
  | "encryptStringAsync"
  | "decryptStringAsync"
>;

/**
 * Clerk's token store calls Electron's async safe storage itself; it gets the same key file.
 * Returns the function that puts Electron's methods back.
 */
export const routeAsyncSafeStorage = (
  target: AsyncSafeStorageApi,
  service: ElectronSafeStorage.ElectronSafeStorage["Service"],
) => {
  const original = { ...target };
  target.isAsyncEncryptionAvailable = () =>
    Effect.runPromise(service.isEncryptionAvailable.pipe(Effect.orElseSucceed(() => false)));
  target.encryptStringAsync = (plainText) =>
    Effect.runPromise(service.encryptString(plainText).pipe(Effect.map(Buffer.from)));
  target.decryptStringAsync = (encrypted) =>
    Effect.runPromise(
      service
        .decryptString(encrypted)
        .pipe(Effect.map((result) => ({ result, shouldReEncrypt: false }))),
    );
  // Clerk falls back to the sync API when the async check fails; that one asks the keychain.
  target.isEncryptionAvailable = () => false;
  return () => {
    Object.assign(target, original);
  };
};

export const layerWith = (electron: {
  readonly appName: () => string;
  readonly userDataPath: () => string;
  readonly safeStorage: () => AsyncSafeStorageApi;
}) =>
  Layer.effect(
    ElectronSafeStorage.ElectronSafeStorage,
    Effect.gen(function* () {
      if ((yield* HostProcess.Platform) !== "darwin") return yield* ElectronSafeStorage.make;
      const path = yield* Path.Path;
      const spawner = yield* ChildProcessSpawner.ChildProcessSpawner;
      // Electron names the keychain item after the launch name; DesktopApp renames the app later.
      const appName = electron.appName();
      const service = yield* make({
        keyFilePath: Effect.sync(() => path.join(electron.userDataPath(), KEY_FILE_NAME)),
        readKeychainPassword: readKeychainPassword(appName).pipe(
          Effect.provideService(ChildProcessSpawner.ChildProcessSpawner, spawner),
        ),
      });
      yield* Effect.acquireRelease(
        Effect.sync(() => routeAsyncSafeStorage(electron.safeStorage(), service)),
        (restore) => Effect.sync(restore),
      );
      return service;
    }),
  );

/** Listed after upstream's layer in main.ts, so it replaces upstream's service. */
export const layer = layerWith({
  appName: () => Electron.app.getName(),
  userDataPath: () => Electron.app.getPath("userData"),
  safeStorage: () => Electron.safeStorage,
});
