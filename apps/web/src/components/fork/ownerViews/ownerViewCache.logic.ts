import type { EnvironmentId } from "@t3tools/contracts";
import { useEffect, useSyncExternalStore } from "react";

type Machines = ReadonlyArray<EnvironmentId>;
type Connection = {
  started: number;
  pending?: { abort: AbortController; superseded: boolean };
};

/** One read per view and connection. A saved action supersedes an unfinished read.
 * Drain it before checking the new state exactly once. */
export function ownerViewCache<T>(
  read: (id: EnvironmentId, options: { signal: AbortSignal }) => Promise<T | null>,
  watch?: (retain: (connected: Machines) => void) => () => void,
) {
  let snapshot: ReadonlyMap<EnvironmentId, T | null> = new Map();
  const listeners = new Set<() => void>();
  const connections = new Map<EnvironmentId, Connection>();
  let stopWatching: (() => void) | undefined;
  const publish = (next: typeof snapshot) => {
    snapshot = next;
    for (const listener of listeners) listener();
  };
  const retain = (connected: Machines) => {
    let next: Map<EnvironmentId, T | null> | undefined;
    for (const [id, connection] of connections) {
      if (connected.includes(id)) continue;
      connections.delete(id);
      connection.pending?.abort.abort();
      if (!next) next = new Map(snapshot);
      next.delete(id);
    }
    if (!connections.size) {
      stopWatching?.();
      stopWatching = undefined;
    }
    if (next) publish(next);
  };
  const refresh = async (id: EnvironmentId, interval = 0): Promise<void> => {
    const now = Date.now();
    const connection = connections.get(id) ?? { started: -Infinity };
    if (connection.pending || (now >= connection.started && now - connection.started < interval))
      return;
    const request = { abort: new AbortController(), superseded: false };
    connection.started = now;
    connection.pending = request;
    connections.set(id, connection);
    if (!stopWatching) stopWatching = watch?.(retain);
    const { signal } = request.abort;
    // A transport may fail to settle even after cancellation. Release this machine's slot
    // independently and report an unchecked source until a later poll succeeds.
    const timeout = setTimeout(() => request.abort.abort(), 10_000);
    const cancelled = new Promise<null>((resolve) => {
      signal.addEventListener("abort", () => resolve(null), { once: true });
    });
    let value: T | null;
    try {
      value = await Promise.race([read(id, { signal }), cancelled]);
    } catch {
      value = null;
    } finally {
      clearTimeout(timeout);
    }
    if (connections.get(id) !== connection) return;
    delete connection.pending;
    if (request.superseded) return refresh(id);
    publish(new Map(snapshot).set(id, value));
  };
  const subscribe = (listener: () => void) => {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  };
  const getSnapshot = () => snapshot;

  return {
    refresh,
    retain,
    getSnapshot,
    connection: (id: EnvironmentId) => connections.get(id),
    saved(id: EnvironmentId, update: (value: T) => T) {
      const connection = connections.get(id);
      if (!connection) return;
      if (connection.pending) connection.pending.superseded = true;
      const value = snapshot.get(id);
      if (value != null) publish(new Map(snapshot).set(id, update(value)));
      void refresh(id);
    },
    reset: () => retain([]),
    useRows(ids: Machines, interval: number, connected: Machines = ids) {
      const key = JSON.stringify(ids);
      const connectedKey = JSON.stringify(connected);
      // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- poll visible owner views and catch up when the tab returns
      useEffect(() => {
        retain(JSON.parse(connectedKey) as Machines);
        const machines = JSON.parse(key) as Machines;
        if (!machines.length) return;
        let timer: ReturnType<typeof setTimeout>;
        const poll = () => {
          clearTimeout(timer);
          if (document.visibilityState === "hidden") return;
          let delay = interval;
          for (const id of machines) {
            void refresh(id, interval);
            const due = (connections.get(id)?.started ?? 0) + interval - Date.now();
            if (due > 0) delay = Math.min(delay, due);
          }
          timer = setTimeout(poll, delay);
        };
        poll();
        document.addEventListener("visibilitychange", poll);
        return () => {
          clearTimeout(timer);
          document.removeEventListener("visibilitychange", poll);
        };
      }, [key, connectedKey, interval]);
      return useSyncExternalStore(subscribe, getSnapshot);
    },
  };
}
