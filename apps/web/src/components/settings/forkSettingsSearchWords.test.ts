import { describe, expect, it } from "vite-plus/test";
import { mSource, type Msg } from "gt-react";

import { TYPOGRAPHY_ADVANCED_STORAGE_KEY } from "../../appearanceFonts";
import { readLocalStorageValue, removeLocalStorageItem } from "../../hooks/useLocalStorage";
import * as Schema from "effect/Schema";
import { filterCommandPaletteGroups, type CommandPaletteActionItem } from "../CommandPalette.logic";
import { resultSubject, subjectFor, subjects } from "./fork/subjects/places";
import { FORK_SETTINGS_SEARCH_WORDS, searchSettingsWithForkWords } from "./forkSettingsSearchWords";
import {
  filterAvailableSettingsSearchItems,
  revealSettingsSearchTarget,
  searchSettings,
  settingsForThisPlatform,
  SETTINGS_NAV_LABELS,
  SETTINGS_SECTION_LABELS,
  type SettingsSearchItem,
} from "./settingsSearch";

const FULL_AVAILABILITY = {
  hasCloudPublicConfig: true,
  hasEnvironment: true,
  hasProviderSettingsEnvironment: true,
  canManageLocalBackend: true,
  isWslSettingsRowVisible: true,
  hasThreadAutoSettlement: true,
  hasPrimaryEnvironment: true,
  managedTunnelActive: true,
  hasPeerLinkHost: true,
  hasFastWorktreeCheckoutEnvironment: true,
  hasAgentFeedbackEnvironment: true,
  hasTextGeneratorsEnvironment: true,
  hasSecretProvidersEnvironment: true,
  hasMcpGatewayEnvironment: true,
} as const;

describe("forkSettingsSearchWords", () => {
  it("finds settings by everyday phrases, small typing mistakes, and old names", () => {
    const items = filterAvailableSettingsSearchItems(FULL_AVAILABILITY);
    const firstId = (query: string) => searchSettings(query, items)[0]?.id;
    const top3Ids = (query: string) =>
      searchSettings(query, items)
        .slice(0, 3)
        .map((item) => item.id);

    // Everyday phrases
    expect(firstId("make the text bigger")).toBe("interface-font");
    expect(firstId("stop the sounds")).toBe("thread-notifications");
    expect(firstId("mute")).toBe("thread-notifications");
    expect(firstId("slow down spending")).toBe("usage-pacing-gate");
    expect(firstId("restore defaults")).toBe("restore-defaults");
    expect(firstId("let the agent only read")).toBe("default-permissions");
    expect(firstId("read only")).toBe("default-permissions");

    // Small typing mistakes (transposition, omission, substitution)
    expect(firstId("notifcation sound")).toBe("thread-notifications");
    expect(firstId("keybaord shortcuts")).toBe("keybindings");
    expect(firstId("mcrophone")).toBe("voice-microphone");
    expect(top3Ids("teminal font")).toContain("terminal-font");

    // Old names (renamed pages, moved anchors, older setting names)
    expect(top3Ids("tab complete")).toContain("prompt-suggestions");
    expect(top3Ids("authorized clients")).toContain("connections-environment");
    expect(top3Ids("storage")).toEqual(
      expect.arrayContaining(["storage-delete-now", "storage-artifacts"]),
    );
    expect(searchSettings("beta", items).map((i) => i.id)).toContain("workflows-beta");
    expect(
      searchSettings("beta", items)
        .slice(0, 3)
        .some((i) => i.to === "/settings/labs"),
    ).toBe(true);
    expect(top3Ids("integrations")).toContain("browser-link-target");
  });

  it("names each result by a subject the menu has, the one its address opens", () => {
    const items = filterAvailableSettingsSearchItems(FULL_AVAILABILITY);
    for (const item of items) expect(Object.keys(subjects), item.id).toContain(resultSubject(item));
    const nameOf = (query: string) => subjects[resultSubject(searchSettings(query, items)[0]!)!][1];
    expect(nameOf("mute")).toBe("Notifications");
    expect(nameOf("bigger text")).toBe("Look & language");
    expect(nameOf("pace agents")).toBe("Usage & limits");
    expect(nameOf("read only")).toBe("How agents work");
    // state: a saved link to an old page still lands on the subject that holds its row now.
    expect(subjectFor("/settings/fork", "#usage-pacing-gate")).toBe("limits");
    expect(subjectFor("/settings/general/", "thread-notifications")).toBe("alerts");
    expect(subjectFor("/settings/labs", "a-row-from-a-newer-build")).toBe("help");
  });

  it("finds the three restored Fork controls by search", () => {
    const items = filterAvailableSettingsSearchItems(FULL_AVAILABILITY);
    expect(searchSettings("run updates with a program", items)[0]?.id).toBe("update-command");
    expect(searchSettings("exempt lens reviewers", items)[0]?.id).toBe(
      "usage-pacing-exempt-lenses",
    );
    expect(searchSettings("exempt issue labels", items)[0]?.id).toBe("usage-pacing-exempt-labels");
  });

  it("finds upstream settings that have no entry in the fork word list", () => {
    const brandNewUpstream: ReadonlyArray<SettingsSearchItem> = [
      {
        id: "brand-new-upstream-setting-xyz",
        title: "Quantum flux capacitor",
        to: "/settings/general",
        searchTerms: ["delorean power"],
      },
    ];
    expect(FORK_SETTINGS_SEARCH_WORDS["brand-new-upstream-setting-xyz"]).toBeUndefined();
    expect(searchSettings("quantum flux", brandNewUpstream).map((i) => i.id)).toEqual([
      "brand-new-upstream-setting-xyz",
    ]);
    expect(searchSettings("qunatum", brandNewUpstream).map((i) => i.id)).toEqual([
      "brand-new-upstream-setting-xyz",
    ]);
    expect(searchSettings("delorean", brandNewUpstream).map((i) => i.id)).toEqual([
      "brand-new-upstream-setting-xyz",
    ]);
  });

  it("state: ignores word-list entries whose setting no longer exists", () => {
    // Pass a list that omits `color-scheme` and `usage-pacing-gate` (as if upstream removed them).
    const reducedItems: ReadonlyArray<SettingsSearchItem> = [
      {
        id: "word-wrap",
        title: "Word wrap",
        to: "/settings/appearance",
      },
    ];
    expect(FORK_SETTINGS_SEARCH_WORDS["color-scheme"]).toBeDefined();
    expect(FORK_SETTINGS_SEARCH_WORDS["usage-pacing-gate"]).toBeDefined();

    expect(searchSettings("dark mode", reducedItems)).toEqual([]);
    expect(searchSettings("slow down spending", reducedItems)).toEqual([]);
    expect(searchSettings("wrap long lines", reducedItems).map((i) => i.id)).toEqual(["word-wrap"]);
  });

  it("state: never surfaces settings unsupported by an older linked computer", () => {
    const olderComputerItems = filterAvailableSettingsSearchItems({
      hasCloudPublicConfig: false,
      hasEnvironment: true,
      hasProviderSettingsEnvironment: true,
      canManageLocalBackend: false,
      isWslSettingsRowVisible: false,
      hasThreadAutoSettlement: false,
      hasPrimaryEnvironment: true,
      managedTunnelActive: false,
      hasPeerLinkHost: false,
      hasFastWorktreeCheckoutEnvironment: false,
      hasAgentFeedbackEnvironment: false,
      hasTextGeneratorsEnvironment: false,
      hasSecretProvidersEnvironment: false,
      hasMcpGatewayEnvironment: false,
    });

    const idsFor = (query: string) =>
      searchSettings(query, olderComputerItems).map((item) => item.id);

    // None of the capability-gated settings should appear even via fork synonyms or typos.
    expect(idsFor("1password")).not.toContain("secret-providers");
    expect(idsFor("1password")).not.toContain("secret-providers-add");
    expect(idsFor("add a tool")).not.toContain("mcp-servers");
    expect(idsFor("fast worktree checkout")).not.toContain("worktree-fast-checkout");
    expect(idsFor("report bug")).not.toContain("agent-feedback");
    expect(idsFor("auto settle inactive")).not.toContain("auto-settle-inactive-threads");
    expect(idsFor("linked environments")).not.toContain("linked-environments");
    expect(idsFor("openai compatible api key")).not.toContain("text-generators");
  });

  it("state: returns empty results cleanly for empty, whitespace, and punctuation-only queries", () => {
    for (const empty of ["", "   ", "\t\n  ", "???", "---", "..."]) {
      expect(searchSettings(empty)).toEqual([]);
      expect(
        searchSettingsWithForkWords(empty, [], SETTINGS_SECTION_LABELS, SETTINGS_NAV_LABELS),
      ).toEqual([]);
    }
  });

  it("supports all ten non-English languages via translated titles, compounds, CJK substrings, accents, typos, and English fallback", () => {
    const sampleItems: ReadonlyArray<SettingsSearchItem> = [
      { id: "interface-font", title: "Interface font", to: "/settings/appearance" },
      { id: "word-wrap", title: "Word wrap", to: "/settings/appearance" },
      { id: "color-scheme", title: "Color scheme", to: "/settings/appearance" },
    ];

    const cases: ReadonlyArray<{
      readonly lang: string;
      readonly translatedTitle: string;
      readonly id: string;
      readonly queries: ReadonlyArray<string>;
    }> = [
      // German compound word + typo + English synonym fallback
      {
        lang: "de",
        id: "interface-font",
        translatedTitle: "Oberflächenschrift",
        queries: ["schrift", "oberflaeche".replace("ae", "a"), "oberflächenschrfit", "bigger text"],
      },
      // Spanish accents folded
      {
        lang: "es",
        id: "word-wrap",
        translatedTitle: "Ajuste de línea",
        queries: ["linea", "línea", "ajuste"],
      },
      // French accents folded
      {
        lang: "fr",
        id: "color-scheme",
        translatedTitle: "Thème de couleurs",
        queries: ["theme", "couleurs", "dark mode"],
      },
      // Japanese spaceless CJK substring
      {
        lang: "ja",
        id: "interface-font",
        translatedTitle: "インターフェースフォント",
        queries: ["フォント", "インターフェース", "bigger text"],
      },
      // Chinese spaceless CJK substring
      {
        lang: "zh",
        id: "color-scheme",
        translatedTitle: "配色方案",
        queries: ["配色", "方案", "dark mode"],
      },
      // Korean Hangul
      {
        lang: "ko",
        id: "interface-font",
        translatedTitle: "인터페이스 글꼴",
        queries: ["글꼴", "인터페이스"],
      },
      // Polish stroked letter ł -> l
      {
        lang: "pl",
        id: "word-wrap",
        translatedTitle: "Zawijanie długich wierszy",
        queries: ["dlugich", "zawijanie"],
      },
      // Portuguese accents folded
      {
        lang: "pt-BR",
        id: "color-scheme",
        translatedTitle: "Esquema de cores",
        queries: ["esquema", "cores"],
      },
      // Russian Cyrillic + typo
      {
        lang: "ru",
        id: "interface-font",
        translatedTitle: "Шрифт интерфейса",
        queries: ["шрифт", "интерфеса"],
      },
      // Swedish compound
      {
        lang: "sv",
        id: "color-scheme",
        translatedTitle: "Färgschema",
        queries: ["fargschema", "schema"],
      },
    ];

    for (const testCase of cases) {
      const translate = (message: string | Msg) => {
        const src = mSource(message);
        const match = sampleItems.find((item) => item.id === testCase.id);
        return match && src === mSource(match.title) ? testCase.translatedTitle : src;
      };
      for (const query of testCase.queries) {
        expect(
          searchSettings(query, sampleItems, translate).map((item) => item.id),
          `${testCase.lang}: "${query}"`,
        ).toContain(testCase.id);
      }
    }
  });

  it("wires fork words, old names, and typo tolerance into the command palette", () => {
    const eligible = settingsForThisPlatform(filterAvailableSettingsSearchItems(FULL_AVAILABILITY));
    const settingsSearchItems: ReadonlyArray<CommandPaletteActionItem> = eligible.map((item) => ({
      kind: "action",
      value: `setting:${item.id}`,
      searchTerms: [
        item.title,
        SETTINGS_SECTION_LABELS[item.to],
        SETTINGS_NAV_LABELS[item.to],
        ...(item.searchTerms ?? []),
      ].flatMap((term) => [mSource(term), mSource(term)]),
      title: mSource(item.title),
      description: mSource(SETTINGS_SECTION_LABELS[item.to]),
      ...(item.secondary ? { secondary: true } : {}),
      icon: null,
      run: async () => undefined,
    }));
    const searchPalette = (query: string) =>
      filterCommandPaletteGroups({
        activeGroups: [],
        query,
        isInSubmenu: false,
        projectSearchItems: [],
        threadSearchItems: [],
        settingsSearchItems,
      })
        .flatMap((group) => group.items)
        .map((item) => item.value.replace(/^setting:/, ""));

    expect(searchPalette("make the text bigger")[0]).toBe("interface-font");
    expect(searchPalette("stop the sounds")[0]).toBe("thread-notifications");
    expect(searchPalette("keybaord shortcuts")[0]).toBe("keybindings");
    expect(searchPalette("slow down spending")[0]).toBe("usage-pacing-gate");
    expect(searchPalette("restore defaults")[0]).toBe("restore-defaults");
    expect(searchPalette("tab complete").slice(0, 3)).toContain("prompt-suggestions");
  });

  it("never writes separate-fonts to localStorage when revealing a typography search target", () => {
    if (typeof window === "undefined") return;
    removeLocalStorageItem(TYPOGRAPHY_ADVANCED_STORAGE_KEY);
    revealSettingsSearchTarget("terminal-font");
    revealSettingsSearchTarget("prompt-font");
    expect(readLocalStorageValue(TYPOGRAPHY_ADVANCED_STORAGE_KEY, false, Schema.Boolean)).toBe(
      false,
    );
    expect(window.localStorage.getItem(TYPOGRAPHY_ADVANCED_STORAGE_KEY)).toBeNull();
  });
});
