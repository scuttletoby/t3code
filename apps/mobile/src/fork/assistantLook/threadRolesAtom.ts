/** Fork (assistant texting look): whether a thread is the assistant now, by the phone's resolved roles. */
import { environmentThreadShells } from "../../state/threads";
import { forkThreadRolesAtom } from "../calmSidebar/threadRolesAtom";
import { createIsAssistantThreadAtom } from "./assistantThread";

export const isAssistantThreadAtom = createIsAssistantThreadAtom({
  threadShellAtom: environmentThreadShells.threadShellAtom,
  rolesAtom: forkThreadRolesAtom,
});
