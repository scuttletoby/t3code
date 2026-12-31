/* oxlint-disable t3code/no-untranslated-copy -- Fork-only UI. */
import { useNavigate } from "@tanstack/react-router";
import { HandIcon } from "lucide-react";
import { useConnectedEnvironmentIds } from "~/state/environments";
import {
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  useSidebarMobile,
} from "../../ui/sidebar";
import { useGuardApprovals } from "../guardApprovals/GuardApprovals";
import { waitingRequestCount } from "./needsYou.logic";
import { usePromptIndexRows } from "./NeedsYouPrompts";

export function WaitingOnYouMenu() {
  const navigate = useNavigate();
  const { isMobile, setOpenMobile } = useSidebarMobile();
  const index = usePromptIndexRows(30000);
  const connected = useConnectedEnvironmentIds();
  const guards = useGuardApprovals(connected);
  const count = waitingRequestCount(index, guards.rows.length);
  if (count === 0 && !index.unavailable) return null;
  return (
    <SidebarMenu>
      <SidebarMenuItem>
        <SidebarMenuButton
          onClick={() => {
            if (isMobile) setOpenMobile(false);
            void navigate({ to: "/owner-questions" });
          }}
        >
          <HandIcon />
          <span>Waiting on you</span>
          {count > 0 ? <span className="ms-auto text-xs tabular-nums">{count}</span> : null}
        </SidebarMenuButton>
      </SidebarMenuItem>
    </SidebarMenu>
  );
}
