/**
 * Fork: the launch screen is drawn before any app code and cannot know a pick, so it has the default look also on a
 * light phone. The welcome animation starts from this exact frame.
 */
export const forkSplash: { readonly backgroundColor?: string; readonly ios?: object } = {
  backgroundColor: "#0a0a0a",
  ios: {
    image: "./assets/splash/welcome-dark.png",
    backgroundColor: "#000000",
    resizeMode: "contain",
    enableFullScreenImage_legacy: true,
  },
};
