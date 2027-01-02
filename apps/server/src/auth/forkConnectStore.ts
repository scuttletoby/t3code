import type { ServerSecretStore } from "./ServerSecretStore.ts";

// A stock link can resume without any client signed in. Isolate its credentials and preferences
// on every access, including CLI commands. Keep the host signing identity used by direct pairing.
function forkSecretName(name: string) {
  const cloud = name.startsWith("cloud-") && !name.startsWith("cloud-link-ed25519-");
  return cloud ? `fork-${name}` : name;
}

// Keep pruning old stock markers as well as their fork equivalents.
export function addForkReplayPrefixes(prefixes: string[]) {
  const extra = prefixes.map(forkSecretName).filter((name) => !prefixes.includes(name));
  prefixes.push(...extra);
}

export function forkConnectStore(
  directory: string,
  store: ServerSecretStore["Service"],
): ServerSecretStore["Service"] {
  const scoped =
    <Args extends unknown[], Result>(operation: (name: string, ...args: Args) => Result) =>
    (name: string, ...args: Args) =>
      operation(forkSecretName(name), ...args);
  return {
    directory,
    get: scoped(store.get),
    set: scoped(store.set),
    create: scoped(store.create),
    getOrCreateRandom: scoped(store.getOrCreateRandom),
    remove: scoped(store.remove),
  };
}
