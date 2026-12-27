import * as NodeChildProcessSpawner from "@effect/platform-node/NodeChildProcessSpawner";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Layer from "effect/Layer";
import * as ManagedRuntime from "effect/ManagedRuntime";
import { afterAll } from "vite-plus/test";

import * as ProcessLauncher from "../src/process/ProcessLauncher.ts";

// Only the launcher outlives a test. Each command still belongs to its caller's scope.
export function makeGitTestLauncher() {
  if (HostProcess.Platform.defaultValue() !== "linux") return NodeChildProcessSpawner.layer;

  const launcher = ManagedRuntime.make(
    ProcessLauncher.layerServer.pipe(Layer.provide(NodeServices.layer)),
  );
  afterAll(() => launcher.dispose());
  return Layer.effectContext(launcher.contextEffect);
}
