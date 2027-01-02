import { useNavigate } from "@tanstack/react-router";
import { T } from "gt-react";
import { HandIcon } from "lucide-react";
import {
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  useSidebarMobile,
} from "../../ui/sidebar";
import { useWaitingList } from "./useWaitingList";

/** The way to the page, with how many rows it has. Hidden while nothing waits. */
export function WaitingOnYouMenu() {
  const navigate = useNavigate();
  const { isMobile, setOpenMobile } = useSidebarMobile();
  const { groups, requestsHidden } = useWaitingList("sidebar");
  if (groups.count === 0 && !requestsHidden) return null;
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
          <span>
            <T>Waiting on you</T>
          </span>
          {groups.count > 0 ? (
            <span className="ms-auto text-xs tabular-nums">{groups.count}</span>
          ) : null}
        </SidebarMenuButton>
      </SidebarMenuItem>
    </SidebarMenu>
  );
}
