import type { ServerSecretStore } from "./ServerSecretStore.ts";

// A stock link can resume without any client signed in. Isolate its credentials and preferences
// on every access, including CLI commands. Keep the host signing identity used by direct pairing.
export function forkConnectStore(
  directory: string,
  store: ServerSecretStore["Service"],
): ServerSecretStore["Service"] {
  const scoped =
    <Args extends unknown[], Result>(operation: (name: string, ...args: Args) => Result) =>
    (name: string, ...args: Args) => {
      const cloud = name.startsWith("cloud-") && !name.startsWith("cloud-link-ed25519-");
      return operation(cloud ? `fork-${name}` : name, ...args);
    };
  return {
    directory,
    get: scoped(store.get),
    set: scoped(store.set),
    create: scoped(store.create),
    getOrCreateRandom: scoped(store.getOrCreateRandom),
    remove: scoped(store.remove),
  };
}
