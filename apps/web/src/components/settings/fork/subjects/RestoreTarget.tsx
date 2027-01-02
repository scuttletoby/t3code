import { useLocation, useNavigate } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { scrollToSettingsTarget } from "../../settingsLayout";

const id = "restore-defaults";

/**
 * Marks Restore device defaults when a link or search result opens it. It sits in the header,
 * outside the page that marks its own rows, and is disabled (so it cannot take focus) while
 * nothing is changed: the mark goes on this wrapper, then the address is cleared as for a row.
 */
export function RestoreTarget({ children }: { children: ReactNode }) {
  const navigate = useNavigate();
  const opened = useLocation({ select: (location) => location.hash === id });
  const highlight = useLocation({
    select: (location) => location.state.settingsTargetHighlight !== false,
  });
  return (
    <div data-settings-page-scroll>
      <div
        id={id}
        tabIndex={-1}
        ref={(target) => {
          if (!target || !opened) return;
          scrollToSettingsTarget(id, { highlight });
          void navigate({
            to: ".",
            hash: "",
            replace: true,
            resetScroll: false,
            hashScrollIntoView: false,
            state: { settingsTargetHighlight: true },
          });
        }}
      >
        {children}
      </div>
    </div>
  );
}
