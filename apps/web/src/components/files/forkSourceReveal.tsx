// Fork: a post-render function the fork's files viewer for another environment's file
// (components/chat/forkEnvironmentFilePanel.tsx) hands upstream's read-only source view
// (ReadOnlySourcePreview), so a link's line (`app.log:42`) is revealed with upstream's own line
// reveal. With no provider (every upstream use) the hook returns null and the view is unchanged.
import type { File as FileInstance, PostRenderPhase } from "@pierre/diffs";
import { createContext, useContext } from "react";

type ForkSourcePostRender = (
  node: HTMLElement,
  instance: FileInstance<unknown, undefined>,
  phase: PostRenderPhase,
) => void;

const ForkSourcePostRenderContext = createContext<ForkSourcePostRender | null>(null);

export const ForkSourcePostRenderProvider = ForkSourcePostRenderContext.Provider;

export function useForkSourcePostRender(): ForkSourcePostRender | null {
  return useContext(ForkSourcePostRenderContext);
}
