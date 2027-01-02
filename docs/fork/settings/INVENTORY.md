# Settings inventory

Fork only. Generated from `packages/contracts/src/forkSettingClasses.ts`; do not edit. After a change
there, write it again with `vp test run packages/contracts/src/forkSettingClasses.test.ts -u`.

- **Sync**: `fleet` one value for every machine; `machine-meaning` one rule each machine resolves
  from its own facts; `machine-name` this machine's name or its own records; `device` one browser,
  app or OS setup; `secret` never sent over a link; `state` bookkeeping T3 writes itself.
- **Safety** (for an agent's change): `harmless` at once; `risky` at once, then a check that rolls it
  back; `guard` after the person agrees; `person` a card for the person.
- **Agent path**: the T3 tool that changes it today, or the issue that adds one.

## Server (`settings.json`)

| Setting                                     | Sync            | Safety   | Agent path                          |
| ------------------------------------------- | --------------- | -------- | ----------------------------------- |
| `server.accountFailover`                    | fleet           | harmless | none (#2400)                        |
| `server.accountOrder`                       | fleet           | harmless | none (#2400)                        |
| `server.accountThreadRules`                 | fleet           | harmless | none (#2400)                        |
| `server.activityProbe`                      | fleet           | harmless | none (#2400)                        |
| `server.addProjectBaseDirectory`            | machine-meaning | harmless | none (#2400)                        |
| `server.agentFeedback`                      | fleet           | harmless | none (#2400)                        |
| `server.agentSlots`                         | machine-meaning | risky    | none (#2400)                        |
| `server.antigravityUsageLimits`             | fleet           | harmless | none (#2400)                        |
| `server.armedSweep`                         | fleet           | harmless | none (#2400)                        |
| `server.assistant`                          | fleet           | harmless | none (#2400)                        |
| `server.autoResumeLimitedThreads`           | fleet           | harmless | none (#2400)                        |
| `server.autoUnlinkFinishedPullRequests`     | fleet           | harmless | none (#2400)                        |
| `server.autoUpdateProviders`                | fleet           | risky    | none (#2400)                        |
| `server.automaticGitFetchInterval`          | fleet           | harmless | none (#2400)                        |
| `server.automaticUpdates`                   | fleet           | guard    | none (#2400)                        |
| `server.automaticUpdatesQuietCommand`       | machine-meaning | guard    | none (#2400)                        |
| `server.backgroundActivity`                 | fleet           | harmless | `t3_environment_preferences_update` |
| `server.backgroundActivityProfile`          | fleet           | harmless | none (#2400)                        |
| `server.backgroundCompactionEnabled`        | fleet           | harmless | none (#2400)                        |
| `server.branchNameInstructions`             | fleet           | harmless | none (#2400)                        |
| `server.branchNamePrefix`                   | fleet           | harmless | none (#2400)                        |
| `server.branchNamingMode`                   | fleet           | harmless | none (#2400)                        |
| `server.checkoutCleanupCommand`             | machine-meaning | guard    | none (#2400)                        |
| `server.childPullRequestWatch`              | fleet           | harmless | none (#2400)                        |
| `server.cloudSpeechCredentials`             | secret          | person   | none (#2400)                        |
| `server.codexMcpToolApprovals`              | fleet           | guard    | none (#2400)                        |
| `server.compactIdleThreads`                 | fleet           | harmless | none (#2400)                        |
| `server.continueThreadsAfterServerUpdate`   | fleet           | harmless | none (#2400)                        |
| `server.defaultAppearance`                  | fleet           | harmless | `t3_theme_set`                      |
| `server.defaultAppearanceSetAt`             | state           | harmless | T3 itself                           |
| `server.defaultAutoPull`                    | fleet           | harmless | none (#2400)                        |
| `server.defaultModelSelection`              | fleet           | harmless | none (#2400)                        |
| `server.defaultProjectScripts`              | fleet           | harmless | none (#2400)                        |
| `server.defaultRuntimeMode`                 | fleet           | guard    | none (#2400)                        |
| `server.defaultSidebarRowLayout`            | fleet           | harmless | `t3_theme_set`                      |
| `server.defaultSidebarRowLayoutSetAt`       | state           | harmless | T3 itself                           |
| `server.defaultTheme`                       | fleet           | harmless | `t3_theme_set`                      |
| `server.defaultThemeSetAt`                  | state           | harmless | T3 itself                           |
| `server.defaultThreadEnvMode`               | fleet           | harmless | `t3_environment_preferences_update` |
| `server.deviceHosts`                        | fleet           | guard    | none (#2400)                        |
| `server.deviceOnboardingCompleted`          | state           | harmless | T3 itself                           |
| `server.disabledAgentMcpServers`            | fleet           | harmless | none (#2400)                        |
| `server.disabledSkills`                     | fleet           | harmless | none (#2400)                        |
| `server.dismissedMcpSignIns`                | state           | harmless | T3 itself                           |
| `server.eagerMcpServers`                    | fleet           | harmless | none (#2400)                        |
| `server.easDeviceHosts`                     | fleet           | guard    | none (#2400)                        |
| `server.enableAgentBrowserAccess`           | fleet           | guard    | none (#2400)                        |
| `server.enableAgentDeviceAccess`            | fleet           | guard    | none (#2400)                        |
| `server.enableDeviceSupport`                | fleet           | harmless | none (#2400)                        |
| `server.enablePreviewTunnel`                | fleet           | guard    | none (#2400)                        |
| `server.enableProviderUpdateChecks`         | fleet           | harmless | `t3_environment_preferences_update` |
| `server.environmentIcon`                    | machine-name    | harmless | none (#2400)                        |
| `server.environmentName`                    | machine-name    | harmless | none (#2400)                        |
| `server.fallbackModelSelection`             | fleet           | harmless | none (#2400)                        |
| `server.fastWorktreeCheckout`               | fleet           | harmless | none (#2400)                        |
| `server.favorites`                          | fleet           | harmless | none (#2400)                        |
| `server.ghqCloneLayout`                     | fleet           | harmless | none (#2400)                        |
| `server.githubStarPromptDismissed`          | state           | harmless | T3 itself                           |
| `server.guestSharingEnabled`                | fleet           | guard    | none (#2400)                        |
| `server.handoff`                            | machine-meaning | risky    | none (#2400)                        |
| `server.headlessUsageRefreshInterval`       | fleet           | harmless | none (#2400)                        |
| `server.hiddenThreadTags`                   | fleet           | harmless | none (#2400)                        |
| `server.hiddenUsageWindows`                 | fleet           | harmless | none (#2400)                        |
| `server.hideTaggedThreads`                  | fleet           | harmless | none (#2400)                        |
| `server.hostTools`                          | fleet           | guard    | none (#2400)                        |
| `server.hostToolsOutsideInput`              | fleet           | guard    | none (#2400)                        |
| `server.idleCompaction`                     | fleet           | harmless | none (#2400)                        |
| `server.keepAwakeWhileAgentsWork`           | fleet           | harmless | none (#2400)                        |
| `server.lanes`                              | fleet           | harmless | none (#2400)                        |
| `server.limitReportOnce`                    | fleet           | harmless | none (#2400)                        |
| `server.limitResumeChildMaxAge`             | fleet           | harmless | none (#2400)                        |
| `server.limitResumesPerAccount`             | fleet           | harmless | none (#2400)                        |
| `server.mcpCarriedProfiles`                 | fleet           | guard    | none (#2400)                        |
| `server.mcpGatewayEnabled`                  | fleet           | risky    | none (#2400)                        |
| `server.mcpProfile`                         | fleet           | guard    | none (#2400)                        |
| `server.mcpProfiles`                        | fleet           | guard    | none (#2400)                        |
| `server.mcpServers`                         | fleet           | risky    | `t3_mcp_server_update`              |
| `server.mcpSubagentProfile`                 | fleet           | guard    | none (#2400)                        |
| `server.mcpThreadProfiles`                  | fleet           | guard    | none (#2400)                        |
| `server.modelPolicy`                        | fleet           | guard    | none (#2400)                        |
| `server.newWorktreesStartFromOrigin`        | fleet           | harmless | `t3_environment_preferences_update` |
| `server.observability`                      | fleet           | risky    | none (#2400)                        |
| `server.offeredSourceControlProviders`      | fleet           | harmless | none (#2400)                        |
| `server.orchestratorState`                  | machine-meaning | risky    | none (#2400)                        |
| `server.piFolderLimit`                      | fleet           | guard    | none (#2400)                        |
| `server.placement`                          | machine-meaning | risky    | none (#2400)                        |
| `server.placementNeeds`                     | fleet           | harmless | none (#2400)                        |
| `server.playtest`                           | machine-meaning | risky    | none (#2400)                        |
| `server.previousWorktreesDirectories`       | state           | harmless | T3 itself                           |
| `server.proactiveDelegation`                | fleet           | person   | none (#2400)                        |
| `server.projectAgentBrowserAccessOverrides` | fleet           | guard    | none (#2400)                        |
| `server.projectAutoPullOverrides`           | fleet           | harmless | none (#2400)                        |
| `server.projectScriptOverrides`             | fleet           | harmless | none (#2400)                        |
| `server.projectSettingsFolded`              | state           | harmless | T3 itself                           |
| `server.projectSettingsOverrides`           | fleet           | guard    | none (#2400)                        |
| `server.promptSuggestionsEnabled`           | fleet           | harmless | none (#2400)                        |
| `server.providerDisplayNamesMigrated`       | state           | harmless | T3 itself                           |
| `server.providerHealthRefreshInterval`      | fleet           | harmless | none (#2400)                        |
| `server.providerInstances`                  | machine-meaning | risky    | none (#2400)                        |
| `server.providerModelPreferences`           | fleet           | harmless | none (#2400)                        |
| `server.pullRequestMergeMethod`             | fleet           | harmless | none (#2400)                        |
| `server.removeAgentCreditsOnMerge`          | fleet           | harmless | none (#2400)                        |
| `server.removedBuiltInProviderInstances`    | fleet           | risky    | none (#2400)                        |
| `server.requireConnectDeviceApproval`       | fleet           | guard    | none (#2400)                        |
| `server.responseStreamingMode`              | fleet           | harmless | none (#2400)                        |
| `server.reviewGuideInstructions`            | fleet           | harmless | none (#2400)                        |
| `server.reviewGuideModelSelection`          | fleet           | harmless | none (#2400)                        |
| `server.reviewGuidesEnabled`                | fleet           | harmless | none (#2400)                        |
| `server.reviewRules`                        | fleet           | guard    | none (#2400)                        |
| `server.roleQuestionsWait`                  | fleet           | harmless | none (#2400)                        |
| `server.secretProviders`                    | fleet           | risky    | none (#2400)                        |
| `server.sidebarAutoSettleAfterDays`         | fleet           | harmless | none (#2400)                        |
| `server.sidebarAutoSettleKeepPullRequests`  | fleet           | harmless | none (#2400)                        |
| `server.sidebarAutoSettleOnMerge`           | fleet           | harmless | none (#2400)                        |
| `server.simlockDeviceHosts`                 | fleet           | guard    | none (#2400)                        |
| `server.simlockDeviceHostsEnabled`          | fleet           | guard    | none (#2400)                        |
| `server.snoozeLimitedThreads`               | fleet           | harmless | none (#2400)                        |
| `server.snoozePresets`                      | fleet           | harmless | none (#2400)                        |
| `server.sourceControlHosts`                 | fleet           | risky    | none (#2400)                        |
| `server.sourceControlWriterModelSelection`  | fleet           | harmless | none (#2400)                        |
| `server.sourceControlWritingStyle`          | fleet           | harmless | `t3_environment_preferences_update` |
| `server.speechAcceleration`                 | machine-meaning | harmless | none (#2400)                        |
| `server.speechModelId`                      | fleet           | harmless | none (#2400)                        |
| `server.speechModelUnloadTimeout`           | fleet           | harmless | none (#2400)                        |
| `server.speechPostProcessingModelSelection` | fleet           | harmless | none (#2400)                        |
| `server.speechProjectCustomWords`           | fleet           | harmless | none (#2400)                        |
| `server.stopFinishedChildren`               | fleet           | harmless | none (#2400)                        |
| `server.storageCleanup`                     | fleet           | risky    | none (#2400)                        |
| `server.textGenerationModelSelection`       | fleet           | harmless | none (#2400)                        |
| `server.textGenerators`                     | fleet           | risky    | none (#2400)                        |
| `server.threadGroupsEnabled`                | fleet           | harmless | none (#2400)                        |
| `server.threadRoles`                        | machine-name    | harmless | none (#2400)                        |
| `server.threadTitleInstructions`            | fleet           | harmless | none (#2400)                        |
| `server.updateCommand`                      | machine-meaning | guard    | none (#2400)                        |
| `server.usageHistoryRetentionDays`          | fleet           | risky    | none (#2400)                        |
| `server.usageLimitSources`                  | fleet           | harmless | none (#2400)                        |
| `server.usageModelAliases`                  | fleet           | harmless | none (#2400)                        |
| `server.usageModelFilter`                   | fleet           | harmless | none (#2400)                        |
| `server.usagePacing`                        | fleet           | harmless | none (#2400)                        |
| `server.usagePacingExempt`                  | fleet           | harmless | none (#2400)                        |
| `server.usagePacingGate`                    | fleet           | harmless | none (#2400)                        |
| `server.usagePacingLowerEffort`             | fleet           | harmless | none (#2400)                        |
| `server.usagePlanLabels`                    | fleet           | harmless | none (#2400)                        |
| `server.usagePriceOverrides`                | fleet           | harmless | none (#2400)                        |
| `server.waitChecks`                         | machine-meaning | risky    | none (#2400)                        |
| `server.waitFor`                            | fleet           | harmless | none (#2400)                        |
| `server.workflowSkippedRunsKept`            | fleet           | harmless | none (#2400)                        |
| `server.workflowsEnabled`                   | fleet           | harmless | none (#2400)                        |
| `server.worktreeCleanup`                    | fleet           | risky    | none (#2400)                        |
| `server.worktreeSubmodules`                 | fleet           | harmless | none (#2400)                        |
| `server.worktreesDirectory`                 | machine-meaning | risky    | none (#2400)                        |

## Project overrides

| Setting                                             | Sync            | Safety   | Agent path             |
| --------------------------------------------------- | --------------- | -------- | ---------------------- |
| `projectOverride.accountOrder`                      | fleet           | harmless | none (#2400)           |
| `projectOverride.branchNameInstructions`            | fleet           | harmless | none (#2400)           |
| `projectOverride.branchNamePrefix`                  | fleet           | harmless | none (#2400)           |
| `projectOverride.branchNamingMode`                  | fleet           | harmless | none (#2400)           |
| `projectOverride.continueThreadsAfterServerUpdate`  | fleet           | harmless | none (#2400)           |
| `projectOverride.defaultAutoPull`                   | fleet           | harmless | none (#2400)           |
| `projectOverride.defaultModelSelection`             | fleet           | harmless | none (#2400)           |
| `projectOverride.defaultProjectScripts`             | fleet           | harmless | none (#2400)           |
| `projectOverride.defaultRuntimeMode`                | fleet           | guard    | none (#2400)           |
| `projectOverride.defaultThreadEnvMode`              | fleet           | harmless | none (#2400)           |
| `projectOverride.disabledSkills`                    | fleet           | harmless | none (#2400)           |
| `projectOverride.enableAgentBrowserAccess`          | fleet           | guard    | none (#2400)           |
| `projectOverride.enableAgentDeviceAccess`           | fleet           | guard    | none (#2400)           |
| `projectOverride.handoff`                           | machine-meaning | risky    | none (#2400)           |
| `projectOverride.mcpProfile`                        | fleet           | guard    | none (#2400)           |
| `projectOverride.mcpServers`                        | fleet           | risky    | `t3_mcp_server_update` |
| `projectOverride.mcpSubagentProfile`                | fleet           | guard    | none (#2400)           |
| `projectOverride.newWorktreesStartFromOrigin`       | fleet           | harmless | none (#2400)           |
| `projectOverride.piFolderLimit`                     | fleet           | guard    | none (#2400)           |
| `projectOverride.placementNeeds`                    | fleet           | harmless | none (#2400)           |
| `projectOverride.playtest`                          | machine-meaning | risky    | none (#2400)           |
| `projectOverride.providerInstances`                 | machine-meaning | risky    | none (#2400)           |
| `projectOverride.pullRequestHold`                   | fleet           | guard    | none (#2400)           |
| `projectOverride.pullRequestMergeMethod`            | fleet           | harmless | none (#2400)           |
| `projectOverride.removeAgentCreditsOnMerge`         | fleet           | harmless | none (#2400)           |
| `projectOverride.responseStreamingMode`             | fleet           | harmless | none (#2400)           |
| `projectOverride.reviewGuideInstructions`           | fleet           | harmless | none (#2400)           |
| `projectOverride.reviewGuideModelSelection`         | fleet           | harmless | none (#2400)           |
| `projectOverride.reviewRules`                       | fleet           | guard    | none (#2400)           |
| `projectOverride.reviewRulesRepo`                   | fleet           | guard    | none (#2400)           |
| `projectOverride.sidebarAutoSettleAfterDays`        | fleet           | harmless | none (#2400)           |
| `projectOverride.sidebarAutoSettleKeepPullRequests` | fleet           | harmless | none (#2400)           |
| `projectOverride.sidebarAutoSettleOnMerge`          | fleet           | harmless | none (#2400)           |
| `projectOverride.sourceControlWriterModelSelection` | fleet           | harmless | none (#2400)           |
| `projectOverride.sourceControlWritingStyle`         | fleet           | harmless | none (#2400)           |
| `projectOverride.speechProjectCustomWords`          | fleet           | harmless | none (#2400)           |
| `projectOverride.textGenerationModelSelection`      | fleet           | harmless | none (#2400)           |
| `projectOverride.threadTitleInstructions`           | fleet           | harmless | none (#2400)           |
| `projectOverride.waitChecks`                        | machine-meaning | risky    | none (#2400)           |
| `projectOverride.worktreeCleanup`                   | fleet           | risky    | none (#2400)           |
| `projectOverride.worktreeSubmodules`                | fleet           | harmless | none (#2400)           |

## Client (each browser or desktop app)

| Setting                                   | Sync   | Safety   | Agent path     |
| ----------------------------------------- | ------ | -------- | -------------- |
| `client.appearanceContrast`               | fleet  | harmless | none (#2400)   |
| `client.assistantChatView`                | fleet  | harmless | none (#2400)   |
| `client.boringSidebarEnabled`             | fleet  | harmless | none (#2400)   |
| `client.boringSidebarMultilineRows`       | fleet  | harmless | none (#2400)   |
| `client.broadcastMode`                    | fleet  | harmless | none (#2400)   |
| `client.browserAutoShowFloatingPreview`   | fleet  | harmless | none (#2400)   |
| `client.browserCustomSearchUrl`           | fleet  | harmless | none (#2400)   |
| `client.browserDefaultAppearance`         | fleet  | harmless | none (#2400)   |
| `client.browserDefaultProfileId`          | fleet  | harmless | none (#2400)   |
| `client.browserDefaultViewport`           | fleet  | harmless | none (#2400)   |
| `client.browserDefaultZoomFactor`         | fleet  | harmless | none (#2400)   |
| `client.browserLinkTarget`                | fleet  | harmless | none (#2400)   |
| `client.browserProfiles`                  | fleet  | harmless | none (#2400)   |
| `client.browserRecordingFrameRate`        | fleet  | harmless | none (#2400)   |
| `client.browserRecordingShowKeyPresses`   | fleet  | harmless | none (#2400)   |
| `client.browserRecordingShowMousePresses` | fleet  | harmless | none (#2400)   |
| `client.browserSearchEngine`              | fleet  | harmless | none (#2400)   |
| `client.calmSidebarEnabled`               | fleet  | harmless | none (#2400)   |
| `client.chatWidth`                        | fleet  | harmless | none (#2400)   |
| `client.composerRichTextEnabled`          | fleet  | harmless | none (#2400)   |
| `client.confirmQuit`                      | fleet  | harmless | none (#2400)   |
| `client.confirmTerminalClose`             | fleet  | harmless | none (#2400)   |
| `client.confirmThreadArchive`             | fleet  | harmless | none (#2400)   |
| `client.confirmThreadDelete`              | fleet  | harmless | none (#2400)   |
| `client.confirmThreadUnpin`               | fleet  | harmless | none (#2400)   |
| `client.desktopUpdatesOncePerDay`         | fleet  | harmless | none (#2400)   |
| `client.diffColorScheme`                  | fleet  | harmless | none (#2400)   |
| `client.diffFilesCollapsed`               | fleet  | harmless | none (#2400)   |
| `client.diffIgnoreWhitespace`             | fleet  | harmless | none (#2400)   |
| `client.diffLayout`                       | fleet  | harmless | none (#2400)   |
| `client.effortDisplay`                    | fleet  | harmless | none (#2400)   |
| `client.environmentIdentificationMode`    | fleet  | harmless | none (#2400)   |
| `client.favorites`                        | state  | harmless | T3 itself      |
| `client.followUpBehavior`                 | fleet  | harmless | none (#2400)   |
| `client.fontFamilyCode`                   | fleet  | harmless | none (#2400)   |
| `client.fontFamilyComposer`               | fleet  | harmless | none (#2400)   |
| `client.fontFamilySans`                   | fleet  | harmless | none (#2400)   |
| `client.fontFamilyTerminal`               | fleet  | harmless | none (#2400)   |
| `client.fontSizeCode`                     | fleet  | harmless | none (#2400)   |
| `client.fontSizeInterface`                | fleet  | harmless | none (#2400)   |
| `client.fontSizePrompt`                   | fleet  | harmless | none (#2400)   |
| `client.fontSizeTerminal`                 | fleet  | harmless | none (#2400)   |
| `client.fontSmoothing`                    | fleet  | harmless | none (#2400)   |
| `client.githubStarPromptDismissed`        | state  | harmless | T3 itself      |
| `client.glassOpacity`                     | fleet  | harmless | none (#2400)   |
| `client.hostRequestNotificationsEnabled`  | fleet  | harmless | none (#2400)   |
| `client.htmlPreviewWidth`                 | fleet  | harmless | none (#2400)   |
| `client.inAppNotificationsEnabled`        | fleet  | harmless | none (#2400)   |
| `client.labsWarningAccepted`              | state  | harmless | T3 itself      |
| `client.language`                         | fleet  | harmless | none (#2400)   |
| `client.loadBalancingEnabled`             | fleet  | harmless | none (#2400)   |
| `client.loadBalancingWeights`             | fleet  | harmless | none (#2400)   |
| `client.mathRenderingEnabled`             | fleet  | harmless | none (#2400)   |
| `client.notificationMode`                 | fleet  | harmless | none (#2400)   |
| `client.notificationsOnlyWhenNeeded`      | fleet  | harmless | none (#2400)   |
| `client.onboardingCompletedAt`            | device | harmless | none (#2400)   |
| `client.openThreadsAtLastUserMessage`     | fleet  | harmless | none (#2400)   |
| `client.ownerQuestionsPage`               | fleet  | harmless | none (#2400)   |
| `client.panelAnimationDurationMs`         | fleet  | harmless | none (#2400)   |
| `client.persistComposerContextStrip`      | fleet  | harmless | none (#2400)   |
| `client.proactivePanelsEnabled`           | fleet  | harmless | none (#2400)   |
| `client.providerModelPreferences`         | state  | harmless | T3 itself      |
| `client.pullRequestLinksOpenInApp`        | fleet  | harmless | none (#2400)   |
| `client.pullRequestMergeMethodOverrides`  | fleet  | harmless | none (#2400)   |
| `client.readAloud`                        | fleet  | harmless | none (#2400)   |
| `client.screenReaderAnnouncements`        | fleet  | harmless | none (#2400)   |
| `client.screenReaderWindowTitle`          | fleet  | harmless | none (#2400)   |
| `client.sendShortcut`                     | fleet  | harmless | none (#2400)   |
| `client.sharedPanelWidth`                 | fleet  | harmless | none (#2400)   |
| `client.showSkillsInSlashMenu`            | fleet  | harmless | none (#2400)   |
| `client.sideThreadOpenTarget`             | fleet  | harmless | none (#2400)   |
| `client.sidebarProjectGroupingMode`       | fleet  | harmless | none (#2400)   |
| `client.sidebarProjectGroupingOverrides`  | fleet  | harmless | none (#2400)   |
| `client.sidebarProjectSortOrder`          | fleet  | harmless | none (#2400)   |
| `client.sidebarRowLayout`                 | fleet  | harmless | `t3_theme_set` |
| `client.sidebarRowLayoutSetAt`            | state  | harmless | T3 itself      |
| `client.sidebarThreadGroupTint`           | fleet  | harmless | none (#2400)   |
| `client.sidebarThreadSortOrder`           | fleet  | harmless | none (#2400)   |
| `client.sidebarWorkingShelfEnabled`       | fleet  | harmless | none (#2400)   |
| `client.snapShotAnimations`               | fleet  | harmless | none (#2400)   |
| `client.snapShotEnabled`                  | fleet  | harmless | none (#2400)   |
| `client.snapShotFlash`                    | fleet  | harmless | none (#2400)   |
| `client.snapShotIncludeAccessibility`     | fleet  | harmless | none (#2400)   |
| `client.snapShotPlaySound`                | fleet  | harmless | none (#2400)   |
| `client.snapShotShortcut`                 | fleet  | harmless | none (#2400)   |
| `client.snapShotSound`                    | fleet  | harmless | none (#2400)   |
| `client.speechCorrectionWord`             | fleet  | harmless | none (#2400)   |
| `client.speechCustomWords`                | fleet  | harmless | none (#2400)   |
| `client.speechLanguage`                   | fleet  | harmless | none (#2400)   |
| `client.speechPostProcessingPrompt`       | fleet  | harmless | none (#2400)   |
| `client.speechRemoveFillerWords`          | fleet  | harmless | none (#2400)   |
| `client.speechSilenceFiltering`           | fleet  | harmless | none (#2400)   |
| `client.speechStreaming`                  | fleet  | harmless | none (#2400)   |
| `client.speechTranslateToEnglish`         | fleet  | harmless | none (#2400)   |
| `client.threadDetailsItems`               | fleet  | harmless | none (#2400)   |
| `client.threadDetailsOrder`               | fleet  | harmless | none (#2400)   |
| `client.threadDetailsUsageEnabled`        | fleet  | harmless | none (#2400)   |
| `client.threadPopoutWindowsEnabled`       | fleet  | harmless | none (#2400)   |
| `client.timestampFormat`                  | fleet  | harmless | none (#2400)   |
| `client.toolCallVisibility`               | fleet  | harmless | none (#2400)   |
| `client.usageLimitsShowUsed`              | fleet  | harmless | none (#2400)   |
| `client.voiceMicrophone`                  | device | harmless | none (#2400)   |
| `client.voiceMicrophones`                 | device | harmless | none (#2400)   |
| `client.voiceShortcutMode`                | fleet  | harmless | none (#2400)   |
| `client.wordWrap`                         | fleet  | harmless | none (#2400)   |

## Desktop app

| Setting                                 | Sync   | Safety   | Agent path   |
| --------------------------------------- | ------ | -------- | ------------ |
| `desktop.customFrontend`                | device | guard    | none (#2400) |
| `desktop.linuxPasswordStore`            | device | harmless | none (#2400) |
| `desktop.localEnvironmentEnabled`       | device | harmless | none (#2400) |
| `desktop.mainWindowBounds`              | device | harmless | none (#2400) |
| `desktop.mainWindowMaximized`           | device | harmless | none (#2400) |
| `desktop.serverExposureMode`            | device | guard    | none (#2400) |
| `desktop.tailscaleServeEnabled`         | device | guard    | none (#2400) |
| `desktop.tailscaleServePort`            | device | guard    | none (#2400) |
| `desktop.updateChannel`                 | fleet  | guard    | none (#2400) |
| `desktop.updateChannelConfiguredByUser` | state  | harmless | T3 itself    |
| `desktop.wslBackendEnabled`             | device | harmless | none (#2400) |
| `desktop.wslDistro`                     | device | harmless | none (#2400) |
| `desktop.wslOnly`                       | device | harmless | none (#2400) |

## Files and setup steps

| Setting                    | Sync         | Safety   | Agent path            |
| -------------------------- | ------------ | -------- | --------------------- |
| `setup.keybindings`        | fleet        | harmless | none (#2400)          |
| `setup.machineLink`        | machine-name | person   | `t3_environment_link` |
| `setup.providerAccountAdd` | fleet        | person   | none (#2400)          |
| `setup.providerSignIn`     | secret       | person   | none (#2400)          |
| `setup.publishedThemes`    | fleet        | harmless | `t3_theme_set`        |
| `setup.secretsStore`       | secret       | person   | `request_secret`      |

## Kit machine file (`machine.json` sections)

| Setting              | Sync            | Safety   | Agent path   |
| -------------------- | --------------- | -------- | ------------ |
| `kit.agent-guards`   | fleet           | guard    | none (#2400) |
| `kit.cleaner`        | machine-meaning | risky    | none (#2400) |
| `kit.clock`          | machine-meaning | risky    | none (#2400) |
| `kit.desk`           | machine-name    | harmless | none (#2400) |
| `kit.disk`           | machine-meaning | risky    | none (#2400) |
| `kit.fork-align`     | fleet           | risky    | none (#2400) |
| `kit.gardener`       | fleet           | risky    | none (#2400) |
| `kit.golive`         | machine-meaning | guard    | none (#2400) |
| `kit.golive-host`    | machine-meaning | guard    | none (#2400) |
| `kit.heavy`          | machine-meaning | risky    | none (#2400) |
| `kit.homelab`        | machine-name    | risky    | none (#2400) |
| `kit.model-guard`    | fleet           | guard    | none (#2400) |
| `kit.pc-agents`      | machine-meaning | risky    | none (#2400) |
| `kit.provider-hooks` | fleet           | guard    | none (#2400) |
| `kit.unit-watch`     | machine-meaning | risky    | none (#2400) |
| `kit.update-policy`  | fleet           | guard    | none (#2400) |
