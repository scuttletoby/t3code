/**
 * Fork: plain-language search words, old names, synonym groups, and typo-tolerant matching
 * for Settings search and the command palette. Entries for removed or unavailable settings are
 * ignored; non-English UIs keep localized matching, CJK/compound substrings, and English fallback.
 */
import { foldSearchQuery, scoreSearchTerms } from "@t3tools/shared/paletteSearch";
import { normalizeSearchText } from "@t3tools/shared/searchRanking";
import { mSource, type Msg } from "gt-react";

import type { SettingsPath, SettingsSearchItem } from "./settingsSearch";

export interface ForkSettingSearchWords {
  /** Everyday words, task phrases, and plain-language synonyms for this setting. */
  readonly words?: string;
  /** Earlier names of the setting, section, or page that people may still remember. */
  readonly oldNames?: string;
  /** Gentle tie-break boost for primary everyday settings over nested tuning rows. */
  readonly primary?: true;
}

const STOP_WORDS: ReadonlySet<string> = new Set([
  "a",
  "an",
  "the",
  "my",
  "me",
  "i",
  "to",
  "of",
  "for",
  "in",
  "on",
  "is",
  "it",
  "at",
  "and",
  "or",
  "do",
  "does",
  "how",
  "where",
  "what",
  "want",
  "please",
  "can",
  "with",
  "be",
  "this",
  "that",
  "so",
  "by",
  "from",
  "into",
  "via",
  "are",
  "am",
  "when",
  "while",
]);

const WEAK_WORDS: ReadonlySet<string> = new Set([
  "change",
  "set",
  "make",
  "use",
  "new",
  "get",
  "let",
  "put",
  "find",
  "choose",
  "pick",
  "turn",
  "setting",
  "settings",
  "t3",
  "code",
  "more",
  "old",
  "many",
  "stop",
  "off",
  "open",
  "show",
  "start",
  "keep",
  "run",
  "add",
  "another",
  "only",
  "too",
  "your",
  "its",
]);

/**
 * Words that mean the same thing in settings queries. Every word belongs to at most one group
 * so its canonical form is unambiguous.
 */
const SYNONYM_GROUPS: ReadonlyArray<ReadonlyArray<string>> = [
  ["sound", "noise", "mute", "quiet", "silent", "loud", "beep", "audio", "chime", "ping", "bell"],
  ["text", "font", "letter", "typeface"],
  ["big", "tiny", "bigger", "larger", "large", "size", "smaller", "small", "zoom"],
  ["computer", "machine", "pc", "server", "environment", "desktop", "laptop", "host"],
  ["thread", "chat", "conversation", "history"],
  ["account", "login", "signin", "subscription", "user", "logout", "signout"],
  ["notification", "alert", "popup", "toast", "notify", "banner"],
  ["delete", "remove", "clear", "erase", "prune", "purge"],
  ["folder", "path", "directory", "location"],
  ["shortcut", "hotkey", "keybinding", "keyboard", "key", "remap"],
  ["reset", "restore", "undo", "revert", "factory"],
  ["picture", "image", "photo"],
  ["screenshot", "snapshot", "capture"],
  ["spending", "spend", "cost", "money", "budget", "expensive", "cheap", "burn"],
  ["pr", "prs", "merge-request"],
  ["dark", "night", "black", "bright", "dim"],
  ["phone", "mobile", "iphone", "android", "tablet", "ipad"],
  ["parallel", "concurrency", "concurrent", "simultaneous", "together"],
  ["compact", "shorten", "compaction", "summarize", "summarise"],
  ["update", "upgrade", "version", "newer", "latest"],
  [
    "language",
    "translate",
    "locale",
    "japanese",
    "german",
    "french",
    "spanish",
    "english",
    "korean",
    "chinese",
    "russian",
    "polish",
    "swedish",
    "portuguese",
  ],
  ["colour", "color", "theme", "skin"],
  ["microphone", "mic", "headset"],
  ["voice", "speech", "dictation", "dictate", "speak", "talk", "say"],
  ["worktree", "checkout"],
  ["password", "secret", "credential", "vault", "1password"],
  ["tool", "mcp", "plugin", "integration", "connector"],
  ["schedule", "cron", "daily", "morning", "recurring", "timer", "every", "weekly", "nightly"],
  ["tidy", "clean", "cleanup"],
  ["space", "disk", "storage", "drive", "room", "full"],
  ["browser", "chrome", "safari", "firefox", "edge"],
  ["memory", "ram"],
  ["sleep", "awake", "hibernate"],
  ["terminal", "console", "shell"],
  ["subagent", "subagents", "delegate"],
  ["compress", "resize", "shrink"],
];

/**
 * Per-setting words and old names, keyed by `SettingsSearchItem.id` in today's layout.
 * Adding an entry for a removed or unavailable ID is safe: matching only runs over eligible items.
 */
export const FORK_SETTINGS_SEARCH_WORDS: Readonly<Record<string, ForkSettingSearchWords>> = {
  // Appearance & typography
  "color-scheme": {
    primary: true,
    words: "dark mode light mode night black white bright eyes hurt theme color scheme colour",
    oldNames: "appearance mode",
  },
  theme: {
    primary: true,
    words: "change theme colors skin custom create import palette",
  },
  "interface-font": {
    primary: true,
    words:
      "make the text bigger bigger text font size larger smaller tiny letters zoom interface font read",
    oldNames: "ui font text size",
  },
  "prompt-font": {
    words: "prompt font input composer message box font size text size where you type",
  },
  "code-font": {
    words: "code font monospace font size diff code blocks",
  },
  "terminal-font": {
    words: "change the terminal font terminal text size console shell font",
  },
  "separate-fonts": {
    words: "separate fonts own font different font each place",
  },
  "font-smoothing": {
    words: "font smoothing antialias mac blurry thinner softer letters",
  },
  "word-wrap": {
    words: "word wrap wrap long lines line break scroll sideways",
  },
  "chat-width": {
    words: "chat width narrow wide full margins width of chat",
  },
  "html-preview-width": {
    words: "html preview width web previews",
  },
  "setting-appearance-contrast": {
    words: "contrast faint hard to read borders accessibility",
  },
  "setting-glass-opacity": {
    words: "glass opacity transparent see-through blur menus",
  },
  "panel-animations": {
    words: "motion animation speed reduce animations",
  },
  "shared-panel-width": {
    words: "shared panel width side panel same width",
  },
  "thread-details-items": {
    words: "thread details items panel info",
  },
  "sidebar-row-layout": {
    primary: true,
    words: "change sidebar rows thread rows row layout customize items list hide time in sidebar",
    oldNames: "thread rows",
  },
  "effort-display": {
    words: "effort display reasoning level thinking level bars label",
  },
  "math-rendering": {
    words: "render math latex equations formulas",
  },
  "composer-context": {
    words: "composer context branch worktree controls under message box",
  },
  "environment-identification": {
    words: "environment identification artwork badge nightly dev mark test versions",
  },

  // General & notifications
  "thread-notifications": {
    primary: true,
    words:
      "stop the sounds mute quiet silent notification sound turn off popups alerts notifications stop pop-up noise ping bell notify me when done",
  },
  "notifications-only-when-needed": {
    words: "only important fewer less notifications quiet finished work",
  },
  "in-app-notifications": {
    primary: true,
    words: "toast popup corner in-app notifications turn off popups alerts no more toasts",
  },
  language: {
    primary: true,
    words:
      "change language translate english japanese german french spanish korean chinese russian polish swedish portuguese locale",
  },
  "time-format": {
    primary: true,
    words: "clock time format am pm 24h 12h 24 hour 12 hour hours",
  },
  "usage-limits-show-used": {
    words: "usage consumed bars percentage used left remaining",
  },
  "project-grouping": {
    words: "project grouping combine join repositories same project several computers",
  },
  "navigation-entries": {
    words: "navigation entries hide sidebar menu items links buttons",
  },
  "project-order": {
    words: "sort projects order last message newest manual",
  },
  "working-shelf": {
    words: "working section shelf fold away busy monitoring threads",
  },
  "restore-defaults": {
    primary: true,
    words:
      "restore the original settings restore defaults reset settings reset factory undo all my changes original start over",
    oldNames: "restore device defaults",
  },

  // Chat & confirmations
  "send-shortcut": {
    primary: true,
    words:
      "press enter to send send with enter send key send shortcut new line newline return key ctrl enter",
  },
  "follow-up-behavior": {
    primary: true,
    words: "follow-up queue steer interrupt second message while agent is working busy",
  },
  "tool-call-visibility": {
    primary: true,
    words: "tool calls hide steps agent steps commands activity calm zen",
  },
  "open-threads-at-last-user-message": {
    words: "scroll position start last message open threads",
  },
  "side-thread-open-target": {
    words: "side chat subagents show subagents next to chat panel main full view",
  },
  "delete-confirmation": {
    words: "ask before deleting confirm delete warning thread",
  },
  "terminal-close-confirmation": {
    words: "terminal close confirm closing warning",
  },
  "archive-confirmation": {
    words: "archive confirm second click",
  },
  "unpin-confirmation": {
    words: "unpin confirm",
  },
  "quit-confirmation": {
    words: "quit cmd q close app confirm",
  },
  "composer-rich-text": {
    words: "rich text composer formatting markdown bold lists while typing",
  },
  "skills-in-slash-menu": {
    words: "slash commands skills menu",
  },
  "resize-image-attachments": {
    words: "resize image attachments compress shrink big pictures photo upload size",
  },
  "screen-reader-announcements": {
    words: "screen reader announcements blind voiceover nvda accessibility",
  },
  "screen-reader-window-title": {
    words: "screen reader window title status",
  },

  // Voice
  "voice-transcription-destination": {
    primary: true,
    words: "talk to the agent voice input dictation dictate speech microphone transcribe speak",
  },
  "voice-microphone": {
    primary: true,
    words: "mic microphone wrong microphone input device headset audio",
  },
  "microphone-test": {
    words: "test microphone not working hear me record playback",
  },
  "dictation-shortcut-mode": {
    words: "dictation dictate shortcut talk key push to talk hold tap",
  },
  "speech-language": {
    words: "transcription language speak japanese german french spanish",
  },
  "read-aloud": {
    primary: true,
    words: "read aloud read answers out loud text to speech listen tts",
  },
  "speech-dictionary": {
    words: "dictionary custom words spelling names",
  },
  "speech-project-dictionary": {
    words: "project dictionary words",
  },
  "remove-filler-words": {
    words: "filler words um uh like",
  },
  "speech-post-processing": {
    words: "clean up transcripts tidy text post processing",
  },
  "speech-post-processing-model": {
    words: "cleanup model tidy text model",
  },
  "speech-correction-word": {
    words: "correction cue undo scratch that take that back",
  },
  "speech-silence-filtering": {
    words: "silence filtering skip pauses",
  },
  "speech-models": {
    words: "transcription models download whisper speech engine",
  },
  "transcription-test": {
    words: "test transcription speech model",
  },
  "speech-hardware": {
    words: "transcription hardware gpu cpu unload memory",
  },
  "speech-streaming": {
    words: "streaming transcription live words while speaking",
  },
  "voice-raw-audio": {
    words: "raw audio attach recording send sound",
  },

  keybindings: {
    primary: true,
    words:
      "change a keyboard shortcut change keyboard shortcuts hotkeys hotkey keybindings keys remap keys",
  },

  // Providers & models
  providers: {
    primary: true,
    words:
      "add my second account add account add provider login sign in claude codex openai anthropic log out cancel subscription show hidden models hide models show a hidden model again models list missing model model missing from list favourites custom model",
    oldNames: "provider models accounts",
  },
  "usage-providers": {
    words: "usage providers source limits quota",
  },
  "text-generators": {
    words: "text generators extra services small jobs openai compatible api key",
  },
  "provider-auto-update": {
    words: "update provider cli automatically claude codex",
  },
  "provider-update-checks": {
    words: "provider update checks look for updates ai programs",
  },
  "provider-health-check-interval": {
    words: "health check interval status accounts",
  },
  "compact-idle-threads": {
    primary: true,
    words:
      "compact idle threads auto compact autocompact compact long chats automatically keep chats short claude cache compaction context full shorten",
  },

  // Threads
  "default-model": {
    primary: true,
    words:
      "default model change default model pick a default model which ai is used opus sonnet gpt codex effort",
  },
  "fallback-model": {
    primary: true,
    words: "fallback model backup second choice when plan used up primary fails",
  },
  "default-permissions": {
    primary: true,
    words:
      "permissions let the agent only read readonly read only ask before editing files stop agent running commands without asking safe approve allow supervised sandbox full access dangerous",
    oldNames: "runtime mode auto approve",
  },
  "new-threads": {
    words: "new threads workspace worktree separate copy checkout",
  },
  "response-streaming": {
    words: "response streaming show answers live typing paragraph",
  },
  "text-generation-model": {
    words: "text generation model titles summaries lightweight cheap",
    oldNames: "text generation",
  },
  "prompt-suggestions": {
    words: "prompt suggestions suggest next message autocomplete",
    oldNames: "tab complete",
  },
  "thread-title-instructions": {
    words: "thread title instructions how threads are named",
  },
  "project-defaults": {
    words: "project defaults overrides own settings per project",
  },
  "auto-settle-inactive-threads": {
    words: "auto settle inactive put quiet threads away clean sidebar hide old",
  },
  "days-before-auto-settle": {
    words: "days before settle inactive",
  },
  "auto-settle-merged-threads": {
    words: "settle merged pr put threads away",
  },
  "keep-threads-with-pull-requests": {
    words: "keep threads open pr",
  },
  "snooze-options": {
    words: "snooze options presets later remind",
  },
  "snooze-limited-threads": {
    words: "snooze until limits reset hide thread",
  },
  "auto-resume-limited-threads": {
    words: "resume after usage limits continue reset automatically",
  },

  // Tools, Browser, SnapShots, Devices
  "mcp-servers": {
    primary: true,
    words:
      "add an external tool server add a tool mcp server tools plugin connect integration database calendar",
    oldNames: "integrations",
  },
  "mcp-gateway-beta": {
    words:
      "add an external tool server add a tool mcp gateway mcp server tools plugin connect integration database labs",
    oldNames: "beta integrations",
  },
  "browser-link-target": {
    primary: true,
    words:
      "open links in chrome use firefox for links default browser link target safari firefox edge external browser",
    oldNames: "integrations",
  },
  "agent-browser-access": {
    words: "agent browser access let agents use browser web",
    oldNames: "integrations",
  },
  "browser-auto-show-floating-preview": {
    words: "floating preview auto show agent opens too many windows popup preview",
  },
  "browser-profiles": {
    words: "browser profiles import cookies separate sign ins",
  },
  "browser-default-profile": {
    words: "default browser profile new pages",
  },
  "browser-default-viewport": {
    words: "viewport size page size phone tablet laptop responsive",
  },
  "browser-default-zoom": {
    words: "browser zoom page zoom",
  },
  "browser-default-appearance": {
    words: "browser appearance websites light dark",
  },
  "browser-search-engine": {
    words: "search engine google duckduckgo bing brave kagi ecosia",
  },
  "browser-recording-frame-rate": {
    words: "recording frame rate fps video",
  },
  "browser-recording-key-presses": {
    words: "recording key presses video",
  },
  "browser-recording-mouse-presses": {
    words: "recording mouse clicks presses video",
  },
  "snap-shot-enabled": {
    primary: true,
    words: "snapshots screenshot capture take a picture of my screen screen picture",
  },
  "snap-shot-shortcut": {
    words: "capture shortcut hotkey screenshot keys",
  },
  "snap-shot-sound": {
    words: "capture sound screenshot sound shutter noise",
  },
  "snap-shot-accessibility": {
    words: "screenshot accessibility text include app text",
  },
  "snap-shot-flash": {
    words: "screenshot capture flash",
  },
  "snap-shot-animations": {
    words: "screenshot capture animation",
  },
  "device-hub": {
    words: "simulator emulator android ios device hub phone simulators",
  },
  "agent-device-access": {
    words: "agents devices phone simulators",
  },
  "device-platform-support": {
    words: "local simulators xcode android studio",
  },
  "device-sources": {
    words: "device sources hosts phones",
  },
  "simlock-hosts": {
    words: "simlock hosts simulator labs",
    oldNames: "beta",
  },

  // Scheduled tasks & Labs
  "scheduled-tasks": {
    primary: true,
    words:
      "run something every morning run every morning daily report weekly job schedule scheduled tasks automatic cron repeat timer",
  },
  "workflows-beta": {
    words: "workflows labs automation multi step",
    oldNames: "beta",
  },
  "workflow-skipped-runs": {
    words: "skipped runs kept workflows",
  },
  "proactive-panels": {
    words: "proactive panels agent opens too many windows open changes pull requests automatically",
  },
  "guest-links": {
    primary: true,
    words: "guest links share a chat with a friend share thread watch thread",
    oldNames: "beta",
  },
  "background-compaction-beta": {
    words: "background compaction shorten threads labs",
    oldNames: "beta",
  },
  "boring-sidebar": {
    words: "boring sidebar group by project folder labs",
    oldNames: "beta",
  },
  "boring-sidebar-multiline": {
    words: "two-line folder rows boring sidebar",
  },
  "thread-groups": {
    words: "thread groups labs",
    oldNames: "beta",
  },
  "thread-group-tint": {
    words: "group color background tint",
  },
  "broadcast-mode": {
    words: "broadcast mode hide private passwords secrets screen sharing streaming privacy",
    oldNames: "beta",
  },
  "thread-popout-windows": {
    words: "pop-out windows separate window threads desktop",
    oldNames: "beta",
  },
  "worktree-fast-checkout": {
    words: "fast worktree checkout copies faster labs",
    oldNames: "beta",
  },

  // Projects, Source control, Diffs, Worktrees
  "project-overview": {
    primary: true,
    words: "projects list project overview rename project icon remove delete",
  },
  "project-actions": {
    words: "actions scripts run command button test start",
  },
  "project-repositories": {
    words: "repositories folders multi repo workspace",
  },
  "add-project-starts-in": {
    words: "add project starts in default folder home directory",
  },
  "ghq-clone-layout": {
    words: "clone into host folders ghq sort copies by website",
  },
  "source-control": {
    primary: true,
    words:
      "change the github account change git account wrong github user log in to gitlab github login gitlab bitbucket token source control sign in",
  },
  "issue-trackers": {
    words: "issue trackers issue lists linear jira",
  },
  "pull-request-merge-method": {
    primary: true,
    words: "default merge method merge with squash rebase merge",
  },
  "automatic-pull": {
    words: "automatically pull fetch new changes update branch",
  },
  "source-control-writing-style": {
    words: "commit message writing style pull request conventional commits",
  },
  "follow-change-request-templates": {
    words: "pull request templates form",
  },
  "source-control-writer-model": {
    words: "writer model commits pull requests",
  },
  "remove-agent-credits-on-merge": {
    words: "remove agent credits co-authored coauthored written by agent",
  },
  "review-guides": {
    words: "review guides beta reading guide pull request",
  },
  "review-guide-model": {
    words: "review guide model",
  },
  "review-guide-instructions": {
    words: "review guide instructions",
  },
  "pull-request-links-open-in-app": {
    words: "pull request links open in app github website browser",
  },
  "diff-layout": {
    primary: true,
    words: "diff layout split stacked side by side diff one column",
  },
  "diff-color-scheme": {
    primary: true,
    words: "diff colors colour blind color blind red green blue orange",
  },
  "hide-whitespace-changes": {
    words: "whitespace spaces diff hide",
  },
  "default-diff-file-state": {
    words: "default diff file state collapsed folded",
  },
  "storage-worktrees-location": {
    primary: true,
    words:
      "put new worktrees in another folder change worktree folder move worktrees to another drive worktree path location directory",
    oldNames: "storage",
  },
  "storage-worktrees": {
    words: "worktree cleanup remove old copies delete free space disk",
    oldNames: "automatic worktree cleanup storage",
  },
  "storage-worktree-keep-when": {
    words: "keep worktrees local changes unsaved",
    oldNames: "storage",
  },
  "start-from-origin": {
    words: "start from remote origin newest version",
  },
  "worktree-submodules": {
    words: "submodules worktrees",
  },
  "worktree-branch-naming": {
    words: "branch naming worktrees",
  },
  "git-fetch-interval": {
    words: "git fetch interval check updates online frequency",
  },

  // Connections, Sharing & access, Secrets
  "remote-environments": {
    primary: true,
    words:
      "use another computer add my server connect my server at home add environment link machine linked environments remote server vps connect computer",
  },
  "linked-environments": {
    words: "linked environments peer link machine call each other",
  },
  "connections-environment": {
    primary: true,
    words:
      "connect my phone pair phone use t3 on my tablet phone cant connect qr code scan mobile pairing link tablet ipad stop sharing my computer revoke access authorized clients kick out a device remove device sign out unshare rename this computer this machine",
    oldNames: "authorized clients create link connections",
  },
  "network-access": {
    primary: true,
    words: "network access lan wifi home network phone cant connect stop sharing",
  },
  "environment-icon": {
    words: "environment icon computer icon",
  },
  "mobile-app": {
    words: "mobile app phone app android iphone download get app",
  },
  "t3-connect": {
    words: "t3 connect cloud tunnel remote anywhere outside home",
  },
  "tailscale-https": {
    words: "tailscale https vpn address",
  },
  "connect-device-approval": {
    words: "approve new devices ask before device joins",
  },
  "publish-agent-activity": {
    words: "publish agent activity push status to phone",
  },
  "hold-webhooks-while-offline": {
    words: "webhooks offline hold queue",
  },
  "preview-tunnel": {
    words: "preview tunnel open previews other devices",
  },
  "mcp-url": {
    words: "mcp url address outside tools",
  },
  "load-balancing": {
    words: "load balancing spread share new threads between computers",
  },
  "pull-request-routing": {
    words: "pull request sharing routing computer for pull requests",
  },
  "local-environment": {
    words: "local environment run agents on this computer",
  },
  "wsl-backend": {
    words: "wsl backend windows linux",
  },
  "secret-providers": {
    primary: true,
    words: "secrets password managers 1password keys vault credentials",
  },
  "secret-providers-add": {
    words: "add secret provider password manager 1password vault",
  },

  // Maintenance, Updates, Power, About
  "app-version": {
    primary: true,
    words:
      "check for app updates check for updates update app upgrade t3 is there a newer version version updates upgrade new version",
    oldNames: "about",
  },
  "update-track": {
    words: "update track nightly beta stable early channel",
  },
  "storage-delete-now": {
    primary: true,
    words:
      "free up disk space free up space now disk is full delete old files free space clean storage logs take too much room delete now",
    oldNames: "storage",
  },
  "storage-artifacts": {
    primary: true,
    words:
      "free up disk space delete old files free space logs take too much room storage artifacts logs retention",
    oldNames: "storage",
  },
  "keep-awake-while-agents-work": {
    primary: true,
    words: "keep awake laptop goes to sleep sleep prevent sleep power",
  },
  "background-activity": {
    words: "background activity battery saver performance power",
  },
  "continue-threads-after-server-update": {
    words: "continue threads restart server update",
  },
  diagnostics: {
    words: "diagnostics problem slow crash logs memory debug see what is running",
  },
  "agent-feedback": {
    words: "agent feedback report bug problem",
  },
  "telemetry-export": {
    words: "opentelemetry export otlp traces metrics measurements",
  },
  "welcome-page": {
    words: "welcome page tour intro setup",
  },
  "privacy-policy": {
    words: "privacy policy data",
  },
  "open-source-licenses": {
    words: "open source licenses licences legal",
  },
  "cli-command": {
    words: "cli command t3 command terminal path install",
  },

  archive: {
    primary: true,
    words:
      "find my old chat where is my old chat old chats conversation disappeared reopen a closed conversation archived history lost thread unarchive restore chat closed",
  },

  // Fork settings
  "fork-status": {
    words: "fork overview status what the fork has on what this version adds",
  },
  "agent-slots": {
    primary: true,
    words:
      "limit parallel agents limit how many agents run together too many agents at once agent slots concurrency at once running slow computer",
  },
  "agentSlots-maxPerMachine": {
    primary: true,
    words:
      "limit parallel agents too many agents at once how many agents most agents limit number concurrency maximum parallel",
  },
  "agentSlots-minFreeMemoryMb": {
    words: "ram is full memory free ram keep memory free",
  },
  "usage-pacing-gate": {
    primary: true,
    words:
      "slow down plan spending slow down spending agents burn my plan usage pacing budget money cost save limit too expensive",
  },
  "usage-pacing": {
    words: "reserve share plan kept percent usage pacing budget agents burn my plan",
  },
  "usage-pacing-account-failover": {
    words: "automatically switch accounts when out of usage quota fallback",
  },
  "usage-pacing-account-order": {
    primary: true,
    words:
      "account order failover switch account when limit reached next account out of usage limit reached",
  },
  "usage-pacing-lower-effort": {
    words: "lower effort reasoning pace think less",
  },
  "usage-pacing-exempt-lenses": {
    words: "never slow down reviewers exempt lens reviewers pacing",
  },
  "usage-pacing-exempt-labels": {
    words: "never slow down issues with a label exempt issue labels pacing",
  },
  "usage-pacing-account-thread-rules": {
    words: "per-thread account rules pin pause single threads",
  },
  "review-rules": {
    primary: true,
    words:
      "let agents review pull requests review pull requests automatic code review review rules pr review code review lens",
  },
  handoff: {
    primary: true,
    words:
      "compact long chats automatically keep chats short context is full auto compact autocompact compaction handoff fresh start summarise summarize",
  },
  "automatic-updates": {
    words: "update automatically auto update upgrade t3 background service",
  },
  "automatic-updates-quiet-command": {
    words: "ask a program before updating quiet command",
  },
  "update-command": {
    words: "run updates with a program update with an own program update command golive",
  },
  "desktop-updates-daily": {
    words: "offer app updates once a day daily updates less often",
  },
  "stop-finished-children": {
    words: "close finished subagents stop finished sub-agents ram is full memory process",
  },
  "model-policy": {
    words: "model policy limit which models agents pick allowed models restrict",
  },
  "calm-sidebar": {
    words: "calm sidebar orchestrator quiet fewer threads fold roles clutter",
  },
  "machine-drain": {
    words: "drain machine pause stop new work take no new work maintenance",
  },
  "owner-questions-page": {
    words: "issues opens waiting on you owner questions decision inbox",
  },
  "assistant-look": {
    words: "assistant chat view bubbles texting look",
  },
};

const CJK_PATTERN = /[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]/;
const ASCII_LETTERS_ONLY = /^[a-z]+$/;
const STROKE_FOLD: Readonly<Record<string, string>> = {
  ł: "l",
  ø: "o",
  đ: "d",
  ð: "d",
  ħ: "h",
  ı: "i",
};

interface Token {
  readonly raw: string;
  readonly stem: string;
  readonly canonical: string;
  readonly isCjk: boolean;
}

interface IndexedField {
  readonly weight: number;
  readonly normalized: string;
  readonly tokens: ReadonlyArray<Token>;
}

interface IndexedItem {
  readonly item: SettingsSearchItem;
  readonly index: number;
  readonly primary: boolean;
  readonly rawBoundaryText: string;
  readonly fields: ReadonlyArray<IndexedField>;
}

function stemWord(word: string): string {
  if (!ASCII_LETTERS_ONLY.test(word)) return word;
  if (word.length > 4) {
    return word
      .replace(/ies$/, "y")
      .replace(/sses$/, "ss")
      .replace(/([^s])s$/, "$1")
      .replace(/(ing|ed)$/, "");
  }
  if (word.length === 4) {
    return word.replace(/([^su])s$/, "$1");
  }
  return word;
}

const CANONICAL_WORD = new Map<string, string>();
for (const group of SYNONYM_GROUPS) {
  const canonical = stemWord(group[0]!);
  for (const word of group) {
    CANONICAL_WORD.set(stemWord(word), canonical);
  }
}

function normalizeForTokens(input: string): string {
  const folded = normalizeSearchText(input).replace(
    /[łøđðħı]/g,
    (letter) => STROKE_FOLD[letter] ?? letter,
  );
  return folded
    .replace(/\bpull requests?\b/g, "pr")
    .replace(/\bsign[ -]?in\b/g, "signin")
    .replace(/\bsign[ -]?out\b/g, "signout")
    .replace(/\blog[ -]?in\b/g, "login")
    .replace(/\blog[ -]?out\b/g, "logout")
    .replace(/\bpop[ -]?ups?\b/g, "popup")
    .replace(/\bread[ -]only\b/g, "readonly")
    .replace(/\bsub[ -]?agents?\b/g, "subagent")
    .replace(/\bauto[ -]?compact\b/g, "autocompact")
    .replace(/\bco[ -]?authored\b/g, "coauthored")
    .replace(/\b24[ -]?h(?:our|r)?s?\b/g, "24h")
    .replace(/\b12[ -]?h(?:our|r)?s?\b/g, "12h");
}

function rawTokens(input: string): ReadonlyArray<string> {
  const normalized = normalizeForTokens(input);
  if (normalized.length === 0) return [];
  return normalized
    .replace(/[^\p{L}\p{N}+]+/gu, " ")
    .trim()
    .split(/\s+/)
    .filter((token) => token.length > 0);
}

function tokenize(input: string): ReadonlyArray<Token> {
  return rawTokens(input).map((raw) => {
    const stem = stemWord(raw);
    return {
      raw,
      stem,
      canonical: CANONICAL_WORD.get(stem) ?? stem,
      isCjk: CJK_PATTERN.test(raw),
    };
  });
}

/** Damerau-Levenshtein distance <= 1 for spelling slips on alphabetic words. */
function isNearToken(a: string, b: string): boolean {
  if (a.length < 4 || b.length < 4) return false;
  if (Math.abs(a.length - b.length) > 1) return false;
  if (a[0] !== b[0] && !(a[0] === b[1] && a[1] === b[0])) return false;
  // Length-4 tokens only allow an adjacent transposition or same-length substitution, not a
  // deletion/insertion that would conflate unrelated short words.
  if (Math.min(a.length, b.length) === 4 && a.length !== b.length) return false;

  let i = 0;
  let j = 0;
  let edits = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) {
      i += 1;
      j += 1;
      continue;
    }
    edits += 1;
    if (edits > 1) return false;
    if (a[i + 1] === b[j] && a[i] === b[j + 1]) {
      i += 2;
      j += 2;
    } else if (a.length > b.length) {
      i += 1;
    } else if (b.length > a.length) {
      j += 1;
    } else {
      i += 1;
      j += 1;
    }
  }
  return edits + (a.length - i) + (b.length - j) <= 1;
}

function pushField(fields: IndexedField[], weight: number, text: string): void {
  const normalized = normalizeSearchText(text);
  if (normalized.length === 0) return;
  const tokens = tokenize(text);
  if (tokens.length === 0) return;
  fields.push({ weight, normalized, tokens });
}

interface IndexCacheEntry {
  readonly items: ReadonlyArray<SettingsSearchItem>;
  readonly translate: (message: string | Msg) => string;
  readonly indexed: ReadonlyArray<IndexedItem>;
}

// Keep a tiny cache for the active settings list and translator so keystrokes avoid re-tokenizing.
let lastIndexCache: IndexCacheEntry | null = null;

function getIndexedItems(
  items: ReadonlyArray<SettingsSearchItem>,
  sectionLabels: Readonly<Record<SettingsPath, string>>,
  navLabels: Readonly<Record<SettingsPath, string | Msg>>,
  translate: (message: string | Msg) => string,
): ReadonlyArray<IndexedItem> {
  if (
    lastIndexCache !== null &&
    lastIndexCache.items === items &&
    lastIndexCache.translate === translate
  ) {
    return lastIndexCache.indexed;
  }

  const indexed = items.map((item, index): IndexedItem => {
    const forkEntry = FORK_SETTINGS_SEARCH_WORDS[item.id];
    const sourceTitle = mSource(item.title);
    const displayedTitle = translate(item.title);
    const sourceSection = sectionLabels[item.to] ?? "";
    const displayedSection = sourceSection ? translate(sourceSection) : "";
    const rawNav = navLabels[item.to];
    const displayedNav = rawNav !== undefined ? translate(rawNav) : "";
    const upstreamTerms = item.searchTerms ?? [];

    const fields: IndexedField[] = [];
    pushField(fields, 10, sourceTitle);
    if (displayedTitle !== sourceTitle) {
      pushField(fields, 10, displayedTitle);
    }
    if (forkEntry?.oldNames) {
      pushField(fields, 8, forkEntry.oldNames);
    }
    if (forkEntry?.words) {
      pushField(fields, 7.5, forkEntry.words);
    }
    for (const term of upstreamTerms) {
      const sourceTerm = mSource(term);
      pushField(fields, 6.5, sourceTerm);
      const displayedTerm = translate(term);
      if (displayedTerm !== sourceTerm) {
        pushField(fields, 6.5, displayedTerm);
      }
    }
    pushField(fields, 3, sourceSection);
    if (displayedSection !== sourceSection) {
      pushField(fields, 3, displayedSection);
    }
    if (displayedNav !== displayedSection && displayedNav !== sourceSection) {
      pushField(fields, 3, displayedNav);
    }

    const boundaryParts = [
      sourceTitle,
      displayedTitle,
      forkEntry?.oldNames ?? "",
      forkEntry?.words ?? "",
      ...upstreamTerms.flatMap((term) => [mSource(term), translate(term)]),
    ];
    const rawBoundaryText = ` ${boundaryParts
      .map((part) => rawTokens(part).join(" "))
      .filter((part) => part.length > 0)
      .join(" | ")} `;

    return {
      item,
      index,
      primary: forkEntry?.primary === true,
      rawBoundaryText,
      fields,
    };
  });

  lastIndexCache = { items, translate, indexed };
  return indexed;
}

function tokenMatchStrength(queryToken: Token, candidate: Token): number {
  if (candidate.raw === queryToken.raw) return 1;
  if (candidate.stem === queryToken.stem) return 0.98;
  if (candidate.canonical === queryToken.canonical) return 0.8;
  if (queryToken.raw.length >= 2 && candidate.raw.startsWith(queryToken.raw)) return 0.75;
  if (
    !queryToken.isCjk &&
    !candidate.isCjk &&
    (isNearToken(queryToken.raw, candidate.raw) || isNearToken(queryToken.stem, candidate.stem))
  ) {
    return 0.55;
  }
  return 0;
}

/**
 * Search eligible settings with synonyms, small spelling mistakes, old names, and localized
 * text matching. Always returns `[]` for empty/punctuation-only queries.
 */
export function searchSettingsWithForkWords(
  query: string,
  items: ReadonlyArray<SettingsSearchItem>,
  sectionLabels: Readonly<Record<SettingsPath, string>>,
  navLabels: Readonly<Record<SettingsPath, string | Msg>>,
  translate: (message: string | Msg) => string = mSource,
): ReadonlyArray<SettingsSearchItem> | null {
  return runForkSettingsSearch(query, items, sectionLabels, navLabels, translate);
}

function runForkSettingsSearch(
  query: string,
  items: ReadonlyArray<SettingsSearchItem>,
  sectionLabels: Readonly<Record<SettingsPath, string>>,
  navLabels: Readonly<Record<SettingsPath, string | Msg>>,
  translate: (message: string | Msg) => string = mSource,
): ReadonlyArray<SettingsSearchItem> {
  const normalizedQuery = normalizeSearchText(query);
  if (normalizedQuery.length === 0) return [];

  const allTokens = tokenize(query);
  if (allTokens.length === 0) return [];

  const meaningful = allTokens.filter((token) => !STOP_WORDS.has(token.raw));
  const queryTokens = meaningful.length > 0 ? meaningful : allTokens;
  const rawNormalizedTokens = normalizedQuery.split(" ").filter((token) => token.length > 0);
  const fullPhrase = ` ${rawTokens(query).join(" ")}`;
  const neededWeight = queryTokens.reduce(
    (sum, token) => sum + (WEAK_WORDS.has(token.raw) ? 0.25 : 1),
    0,
  );

  const indexed = getIndexedItems(items, sectionLabels, navLabels, translate);
  const scored: Array<{
    readonly item: SettingsSearchItem;
    readonly index: number;
    readonly score: number;
    readonly exactAll: boolean;
  }> = [];

  for (const entry of indexed) {
    // Preserve exact upstream substring recall (including CJK and compound words).
    const exactAll =
      rawNormalizedTokens.length > 0 &&
      rawNormalizedTokens.every((token) =>
        entry.fields.some((field) => field.normalized.includes(token)),
      );

    let weightedScore = 0;
    let matchedWeight = 0;
    let titleHitCount = 0;

    for (const qToken of queryTokens) {
      const tokenWeight = WEAK_WORDS.has(qToken.raw) ? 0.25 : 1;
      let bestFieldScore = 0;
      let matched = false;
      let matchedTitle = false;

      for (const field of entry.fields) {
        let bestInField = 0;
        for (const candidate of field.tokens) {
          const strength = tokenMatchStrength(qToken, candidate);
          if (strength > bestInField) bestInField = strength;
          if (bestInField === 1) break;
        }
        // Spaceless scripts (Japanese, Chinese) and compound words (German, Swedish) match inside
        // a single normalized token.
        if (bestInField < 1 && field.normalized.includes(qToken.raw)) {
          const subStrength = qToken.isCjk ? 1 : qToken.raw.length >= 3 ? 0.4 : 0;
          if (subStrength > bestInField) bestInField = subStrength;
        }
        if (bestInField > 0) {
          matched = true;
          const fieldScore = bestInField * field.weight;
          if (fieldScore > bestFieldScore) bestFieldScore = fieldScore;
          if (field.weight >= 10 && bestInField >= 0.75) matchedTitle = true;
        }
      }

      if (matched) {
        weightedScore += bestFieldScore * tokenWeight;
        matchedWeight += tokenWeight;
        if (matchedTitle) titleHitCount += 1;
      }
    }

    const coverage = neededWeight > 0 ? matchedWeight / neededWeight : 0;
    if (!exactAll && coverage < 0.35) continue;

    let score = (neededWeight > 0 ? weightedScore / neededWeight : 0) * coverage * coverage;

    // Exact phrase matches in title, old names, fork words, or upstream terms.
    if (fullPhrase.length > 2 && entry.rawBoundaryText.includes(`${fullPhrase} `)) {
      score += 6;
    } else if (fullPhrase.length > 3 && entry.rawBoundaryText.includes(fullPhrase)) {
      score += 3;
    }

    // Exact title match ranks above keyword matches.
    const titleField = entry.fields[0];
    const displayedTitleField = entry.fields[1];
    if (
      titleField?.normalized === normalizedQuery ||
      (displayedTitleField?.weight === 10 && displayedTitleField.normalized === normalizedQuery)
    ) {
      score += 5;
    } else if (titleHitCount === queryTokens.length && queryTokens.length > 0) {
      score += 2;
    }

    if (entry.primary) {
      score += 1;
    }

    // Secondary items (individual keybinding commands) stay behind equally strong primary items,
    // while still winning when the query actually names that command (e.g. "copy link", "mod+b").
    if (entry.item.secondary) {
      score *= 0.7;
    }

    scored.push({
      item: entry.item,
      index: entry.index,
      score,
      exactAll,
    });
  }

  if (scored.length === 0) return [];
  scored.sort((left, right) => right.score - left.score || left.index - right.index);

  const topScore = scored[0]!.score;
  const threshold = topScore * 0.38;
  return scored
    .filter((candidate) => candidate.exactAll || candidate.score > threshold)
    .map((candidate) => candidate.item);
}

function forkSettingsExtraSearchTerms(itemId: string): ReadonlyArray<string> {
  const entry = FORK_SETTINGS_SEARCH_WORDS[itemId];
  if (!entry) return [];
  const terms: string[] = [];
  if (entry.oldNames) terms.push(entry.oldNames);
  if (entry.words) terms.push(entry.words);
  return terms;
}

/**
 * Opening a settings search result (or deep link) must never mutate a saved preference.
 * `settingsSearch.ts` checks this before persisting typography flags to localStorage.
 */
export function shouldPersistSearchTargetReveal(_targetId: string): boolean {
  return false;
}

interface PaletteSettingsLikeItem {
  readonly value: string;
  readonly title: unknown;
  readonly searchTerms: ReadonlyArray<string>;
  readonly secondary?: boolean;
}

interface PaletteGroupLike<T extends PaletteSettingsLikeItem> {
  readonly value: string;
  readonly items: ReadonlyArray<T>;
}

const EMPTY_LABELS = {} as Readonly<Record<SettingsPath, string>>;

/**
 * Enrich the command palette's Settings group with fork search words, old names, synonyms,
 * and typo tolerance while keeping upstream palette ranking for titles and non-settings groups.
 */
export function applyForkPaletteSettingsSearch<
  T extends PaletteSettingsLikeItem,
  G extends PaletteGroupLike<T>,
>(groups: G[], query: string): void {
  const trimmed = query.trim();
  if (trimmed.length === 0) return;

  const groupIndex = groups.findIndex((group) => group.value === "settings-search");
  if (groupIndex === -1) return;

  const group = groups[groupIndex]!;
  if (group.items.length === 0) return;

  const synthetic: SettingsSearchItem[] = [];
  const paletteById = new Map<string, T>();
  for (const item of group.items) {
    const id = item.value.startsWith("setting:") ? item.value.slice(8) : item.value;
    paletteById.set(id, item);
    synthetic.push({
      id,
      title: typeof item.title === "string" ? item.title : (item.searchTerms[0] ?? id),
      to: "/settings/general",
      searchTerms: item.searchTerms,
      ...(item.secondary ? { secondary: true } : {}),
    });
  }

  const matched = runForkSettingsSearch(trimmed, synthetic, EMPTY_LABELS, EMPTY_LABELS, mSource);
  const matchedIds = new Set(matched.map((item) => item.id));
  const foldedQuery = foldSearchQuery(trimmed);

  const ordered: T[] = [];
  for (const item of matched) {
    const original = paletteById.get(item.id);
    if (original) ordered.push(original);
  }
  for (const item of group.items) {
    const id = item.value.startsWith("setting:") ? item.value.slice(8) : item.value;
    if (!matchedIds.has(id)) ordered.push(item);
  }

  const withExtra = (item: T): ReadonlyArray<string> => {
    const id = item.value.startsWith("setting:") ? item.value.slice(8) : item.value;
    const extra = forkSettingsExtraSearchTerms(id);
    return extra.length > 0 ? [...item.searchTerms, ...extra] : item.searchTerms;
  };

  const topBaseTerms = matched.length > 0 && ordered[0] ? withExtra(ordered[0]) : null;
  const topScore =
    topBaseTerms && foldedQuery.length > 0
      ? (scoreSearchTerms(foldedQuery, topBaseTerms, { typos: true })?.score ??
        scoreSearchTerms(foldedQuery, [...topBaseTerms, foldedQuery], { typos: true })?.score ??
        0)
      : 0;

  const enriched = ordered.map((item, rank): T => {
    const terms = withExtra(item);
    const id = item.value.startsWith("setting:") ? item.value.slice(8) : item.value;
    if (
      matchedIds.has(id) &&
      rank < 5 &&
      foldedQuery.length > 0 &&
      scoreSearchTerms(foldedQuery, terms, { typos: true }) === null
    ) {
      const withFallback = [...terms, foldedQuery];
      if (rank === 0) {
        return { ...item, searchTerms: withFallback };
      }
      const fallbackScore =
        scoreSearchTerms(foldedQuery, withFallback, { typos: true })?.score ?? 0;
      if (fallbackScore <= topScore) {
        return { ...item, searchTerms: withFallback };
      }
    }
    return terms === item.searchTerms ? item : { ...item, searchTerms: terms };
  });

  groups[groupIndex] = { ...group, items: enriched };
}
