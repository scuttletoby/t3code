import { expect, it, vi } from "vite-plus/test";

it("vi.waitFor goes on past Vitest's 1 second, and keeps a call's own timeout", async () => {
  // `vi.waitFor` checks every 50 ms, so Vitest's own default stops after about 20 checks.
  const trueAtCheck30 = () => {
    let checks = 0;
    return () => expect(++checks).toBe(30);
  };
  await vi.waitFor(trueAtCheck30());
  await expect(vi.waitFor(trueAtCheck30(), 100)).rejects.toThrow();
  await expect(vi.waitFor(trueAtCheck30(), { timeout: 100 })).rejects.toThrow();
});
