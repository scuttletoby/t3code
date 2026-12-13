// Fork: upstream's attachment preview for a file on another environment, whose read-only source
// view reveals the link's line (`app.log:42`) with the files viewer's own line reveal. Loaded
// lazily by components/chat/forkEnvironmentFilePanel.tsx, so FilePreviewPanel stays out of the
// chunk that RightPanelSurfaceContent loads at once.
import type { ComponentProps } from "react";

import { AttachmentFilePreview } from "./AttachmentFilePreview";
import { useForkFileLineReveal } from "./FilePreviewPanel";
import { ForkSourcePostRenderProvider } from "./forkSourceReveal";

export default function ForkEnvironmentFilePreview(
  props: ComponentProps<typeof AttachmentFilePreview> & {
    /** The tab's link path; it also keys the view's saved scroll position. */
    readonly linkPath: string;
    readonly revealLine: number | null;
    readonly revealRequestId: number;
  },
) {
  const { linkPath, revealLine, revealRequestId, ...preview } = props;
  const fileLineReveal = useForkFileLineReveal(linkPath, linkPath, revealLine, revealRequestId);
  return (
    <ForkSourcePostRenderProvider value={fileLineReveal("codeView")}>
      <AttachmentFilePreview {...preview} />
    </ForkSourcePostRenderProvider>
  );
}
