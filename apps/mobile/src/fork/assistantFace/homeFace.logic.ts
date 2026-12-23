/** Fork (assistant): how high the face sits over the home list. In dp, as the New thread button. */
export const HOME_FACE_SIZE = 52;
/** Between the face and what lies under it. */
export const HOME_FACE_AIR = 12;

/** Above the tab bar, the New thread button and a notice, by the measures upstream's list ends at. */
export function homeFaceBottom(input: {
  readonly android: boolean;
  readonly safeBottom: number;
  /** The tab bar's row (with a floating bar, the New thread button too). */
  readonly tabsClearance: number;
  readonly floatingTabs: boolean;
  /** The New thread button's top edge; 0 without one. */
  readonly fabTop: number;
  readonly noticeClearance: number;
}): number {
  const tabs = input.android && !input.floatingTabs ? 0 : input.tabsClearance;
  // The tab bar's and the notice's measures end with their own air; the edges do not.
  return Math.max(
    input.safeBottom + HOME_FACE_AIR,
    tabs,
    input.fabTop + HOME_FACE_AIR,
    input.noticeClearance,
  );
}
