import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as Layer from "effect/Layer";

import * as PendingUploadOwners from "../../../assets/PendingUploadOwners.ts";
import * as ServerConfig from "../../../config.ts";
import * as DocumentText from "../../../provider/DocumentText.ts";
import * as McpHttpServer from "../../McpHttpServer.ts";

// For in-process callers that never receive peer uploads. Linked sends use both real servers.
export const layer = McpHttpServer.layerForkTools.pipe(
  Layer.provideMerge(McpHttpServer.layerInProcessMcpServer),
  Layer.provide(
    Layer.mergeAll(
      PendingUploadOwners.layer,
      ServerConfig.layerTest(process.cwd(), { prefix: "t3-fork-tools-" }),
      DocumentText.layer,
      NodeCrypto.layer,
    ).pipe(Layer.provideMerge(NodeServices.layer)),
  ),
);
