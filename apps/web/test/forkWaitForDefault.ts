import { vi } from "vite-plus/test";

/**
 * Fork: `vi.waitFor` gives up after 1 second unless the call names a time, and Vitest has no setting for it. One slow
 * step on a loaded runner then fails a test before anything was checked. A call with its own timeout keeps it.
 */
const DEFAULT_TIMEOUT_MS = 5_000;

const waitFor = vi.waitFor;
vi.waitFor = (callback, options) =>
  waitFor(
    callback,
    typeof options === "number" ? options : { timeout: DEFAULT_TIMEOUT_MS, ...options },
  );
