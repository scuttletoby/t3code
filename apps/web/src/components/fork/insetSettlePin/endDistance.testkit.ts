// Fork test help: how far from its end a reader sees the timeline, for the inset settle tests.

// Reads where the footer stands, not scrollHeight: to scroll past content not laid out yet, Legend
// List puts an invisible spacer below the footer until the next animation frame. scrollHeight
// counts it, so a list at its end would read over 1000 px short.
export function endDistance(viewport: HTMLElement): number {
  const footer = [
    ...viewport.querySelectorAll(".legend-list-content-container > :not([aria-hidden])"),
  ].at(-1);
  if (!footer) throw new Error("The timeline has no content to measure.");
  const viewportEnd = viewport.getBoundingClientRect().top + viewport.clientHeight;
  return Math.abs(footer.getBoundingClientRect().bottom - viewportEnd);
}

// The end distance of each scrolled frame that shows `text`. A scroll event comes early in a frame,
// before Legend pins the end, so a task queued from it reads what that frame painted.
export function recordEndDistances(viewport: HTMLElement, text: string): number[] {
  const distances: number[] = [];
  viewport.addEventListener("scroll", () => {
    const channel = new MessageChannel();
    channel.port1.onmessage = () => {
      channel.port1.close();
      if (viewport.textContent?.includes(text)) distances.push(endDistance(viewport));
    };
    channel.port2.postMessage(null);
  });
  return distances;
}
