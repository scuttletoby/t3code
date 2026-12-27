/**
 * Fork: the fork's own fields on upstream's `t3_thread_launch` input, spread into its parameters
 * with one line (mcp/toolkits/project/tools.ts). Their bytes are the fork's (forkToolInputFields.ts).
 */
import { OrchestratorMcpCreateThreadRequest } from "@t3tools/contracts/orchestratorMcp";

export const ForkThreadLaunchInputFields = {
  /**
   * Host tools (issue 885): mark the new thread outside input before it is made, as `create_threads`
   * takes it (the same field). Saved by `launchGate` (agentSlotRoutes.ts); a launch forwarded to
   * another machine with it is refused (launchMcpProfile.ts `checkForwarded`).
   */
  outsideInput: OrchestratorMcpCreateThreadRequest.fields.outsideInput,
};
