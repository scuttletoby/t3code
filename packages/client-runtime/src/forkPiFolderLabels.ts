import { msg } from "gt-i18n";

export const PI_FOLDER_CHOICES = [
  {
    value: "anywhere",
    title: msg("Anywhere"),
    description: msg("Use the thread’s permission mode without a folder check."),
  },
  {
    value: "ask",
    title: msg("Ask outside the project"),
    description: msg(
      "Pi’s file tools ask before they use files outside the project and its added repositories, and before they change project files that something runs later, such as .git and .pi. Every command asks, and an approved command can reach everything. Project extensions, T3 tools and subagents are off.",
    ),
  },
  {
    value: "only",
    title: msg("Only the project"),
    description: msg(
      "Unavailable on this computer. Pi needs a verified operating system sandbox for every process it starts.",
    ),
  },
] as const;
export const PI_FOLDER_NOTICE = msg(
  "Pi only. Other providers have different file controls. This check helps prevent mistakes. Build scripts and similar project files can still run later. With your home folder as the project, everything in it counts as inside. Online models receive the files they read. For confidential work, check your organization’s rules.",
);
