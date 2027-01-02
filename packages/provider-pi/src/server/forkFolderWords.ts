/** What the Pi folder limit says and how the extension asks, shared with the text Pi loads. */
export const piFolderWords = {
  FOLDER_POLICY_REQUEST: "t3:pi:folder-policy",
  ONE_TIME_APPROVAL: "Allow once: ",
  NO_SANDBOX:
    "Pi cannot run with Only the project. This computer has no verified operating system sandbox for Pi and its child processes. Choose Ask outside the project or Anywhere in Settings → Threads → Pi folder limit.",
  DESTINATION_CHANGED: "The destination changed or access changed. Run this tool again.",
  LIMIT_TURNED_ON: "The Pi folder limit was turned on during this turn. Run this tool again.",
  SEARCH_HARD_LINK:
    "ask:This search matches a file with another name on disk (a hard link), so it can print a file from outside the project. Package managers such as pnpm create such files. Search a smaller folder to leave it out.",
  SEARCH_PROGRAM: "ask:This search starts a program that is in the project folder:",
  SEARCH_UNKNOWN: "ask:T3 cannot tell which files this search prints.",
  PROJECT_FILES_OFF:
    "The Pi folder limit is on, so Pi did not load this project's own extensions, packages, skills, MCP servers and settings, even if the folder is trusted. To use them, set the limit to Anywhere and start a new thread.",
  UNREADABLE_POLICY:
    "Pi cannot verify this project's folder limit. Check the server settings and project folders.",
};
