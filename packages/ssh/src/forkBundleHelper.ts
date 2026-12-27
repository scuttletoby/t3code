import { Rolldown } from "vite-plus/pack";

// The test archive starts this generated helper on every poll. Bundle it in place once,
// using the desktop build's tree shaking to keep unrelated contracts out of the helper.
if (import.meta.main) {
  await Rolldown.build({
    input: "./helper.ts",
    platform: "node",
    treeshake: {
      moduleSideEffects: [
        { test: /[\\/]packages[\\/]contracts[\\/]src[\\/][^\\/]+\.ts$/, sideEffects: false },
      ],
    },
    output: { file: "./helper.ts", format: "esm" },
  });
}
