/**
 * Fork (usage limits redesign, fork issue 2748): unified multi-subscription Usage · Limits cards
 * (1 to 32+ plans), weighted splits, 4-color pace pill, 8-column shorthand rail, and reset popovers.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own UI is English only; upstream's translation catalogs hold no fork keys. */
import type { TimestampFormat, UsagePlanLabels } from "@t3tools/contracts";
import {
  CHATGPT_USAGE_URL,
  collectHttpQuotaSources,
  collectLimitAccounts,
  collectLimitPools,
  type LimitPresentations,
  remainingPercent,
  usageLimitDisplayPercent,
} from "@t3tools/shared/usageLimits";
import {
  collectExternalUsageLinks,
  collectLimitNotices,
  cursorUsageWindowDetails,
  formatResetsIn,
} from "@t3tools/shared/usageLimitsCopy";
import { AlertTriangleIcon, ExternalLinkIcon, InfoIcon } from "lucide-react";
import { type CSSProperties, useState } from "react";
import { useMessages } from "gt-react";

import { ensureLocalApi } from "../../../localApi";
import { useClientSettings, usePrimarySettings } from "../../../hooks/useSettings";
import { ProviderInstanceIcon } from "../../chat/ProviderInstanceIcon";
import { OpenAI } from "../../Icons";
import { providerClients } from "../../settings/providerDriverMeta";
import { Alert, AlertTitle } from "../../ui/alert";
import { Button } from "../../ui/button";
import { Popover, PopoverPopup, PopoverTrigger } from "../../ui/popover";
import { ResetCredits, barColor } from "../../usage/UsageLimits";
import { accountLabel, withoutCoveredNotices } from "./combinedUsage.logic";
import {
  accountPickerInitials,
  buildAccountInstanceIdsMap,
  prepareProviderPool,
  type BarSlice,
  type PaceInfo,
  type PreparedPoolWindow,
  type PreparedProviderPool,
} from "./usageLimitsView.logic";
import "./forkUsageLimits.css";

const OVERFLOW_CAP = 7;

type ExternalUsageLink = ReturnType<typeof collectExternalUsageLinks>[number];

export interface ForkUsageLimitsSettingsOverride {
  readonly showUsed?: boolean | undefined;
  readonly timestampFormat?: TimestampFormat | undefined;
  readonly hiddenUsageWindows?: readonly string[] | undefined;
  readonly usagePlanLabels?: UsagePlanLabels | undefined;
  readonly timeZone?: string | undefined;
}

function ExternalUsageMessage({ link }: { readonly link: ExternalUsageLink }) {
  return link.url === CHATGPT_USAGE_URL ? (
    <>
      T3 Code cannot show limits for ChatGPT connections. View your usage in ChatGPT, or use a Codex
      CLI subscription login to see limits here.
    </>
  ) : (
    (link.message ?? null)
  );
}

function ManageUsageButton({ link }: { readonly link: ExternalUsageLink }) {
  return (
    <Button
      variant="ghost-muted"
      size="xs"
      onClick={() => void ensureLocalApi().shell.openExternal(link.url)}
    >
      Manage usage
      <ExternalLinkIcon className="size-3.5" aria-hidden="true" />
    </Button>
  );
}

function ExternalUsageInfo({ link }: { readonly link: ExternalUsageLink }) {
  return (
    <Popover>
      <PopoverTrigger
        openOnHover
        delay={0}
        closeDelay={150}
        render={<Button size="icon-micro" variant="ghost-muted" aria-label={link.label} />}
      >
        <InfoIcon className="size-3.5" />
      </PopoverTrigger>
      <PopoverPopup
        side="bottom"
        align="start"
        width="md"
        padding="compact"
        aria-label={link.label}
      >
        <div className="flex flex-col items-start gap-1.5 text-xs">
          <p className="text-foreground">
            <ExternalUsageMessage link={link} />
          </p>
          <p className="break-words text-muted-foreground">{link.accounts.join(", ")}</p>
          <span className="-ms-2">
            <ManageUsageButton link={link} />
          </span>
        </div>
      </PopoverPopup>
    </Popover>
  );
}

function PaceGaugeSvg({ needlePath }: { readonly needlePath: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2.2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={needlePath} />
      <path d="M3.34 19a10 10 0 1 1 17.32 0" />
    </svg>
  );
}

function ForkPacePill({
  pace,
  isSingleAccount,
}: {
  readonly pace: PaceInfo;
  readonly isSingleAccount: boolean;
}) {
  return (
    <Popover>
      <PopoverTrigger
        openOnHover
        delay={0}
        closeDelay={150}
        render={
          <button
            type="button"
            data-fork-ul="pace-pill"
            data-testid="fork-pace-pill"
            data-pace-level={pace.level}
            aria-label={`Pace: ${pace.statusLabel}, ${pace.windowRemainingPercent}% of window left`}
          />
        }
      >
        <PaceGaugeSvg needlePath={pace.needlePath} />
        <span>{pace.windowRemainingPercent}%</span>
      </PopoverTrigger>
      <PopoverPopup side="top" sideOffset={6} width="auto" padding="none">
        <div data-fork-ul="pop" data-testid="fork-pace-popover">
          <div data-fork-ul="pop-title">
            Pace · <span data-pace-tone={pace.level}>{pace.statusLabel}</span>
          </div>
          <table data-fork-ul="pop-kv">
            <tbody>
              <tr>
                <td data-col="k">{isSingleAccount ? "Remaining" : "Pool left"}</td>
                <td data-col="v">{pace.remainingPercent}%</td>
              </tr>
              <tr>
                <td data-col="k">Window left</td>
                <td data-col="v">{pace.windowRemainingPercent}%</td>
              </tr>
              <tr data-sep="true">
                <td data-col="k">{pace.diffLabel}</td>
                <td data-col="v" data-pace-tone={pace.level}>
                  {pace.formattedDiff}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </PopoverPopup>
    </Popover>
  );
}

function ForkResetPill({
  windowModel,
  isMultiAccount,
  showUsed,
  now,
}: {
  readonly windowModel: PreparedPoolWindow;
  readonly isMultiAccount: boolean;
  readonly showUsed: boolean;
  readonly now: number;
}) {
  const m = useMessages();
  const { resetModel } = windowModel;
  if (!resetModel.earliestWindow) return null;
  const resetText = formatResetsIn(resetModel.earliestWindow, now, m, "refill");
  if (!resetText) return null;

  if (!isMultiAccount) {
    return (
      <span data-fork-ul="reset-pill" data-static="true" data-testid="fork-reset-pill">
        {resetText}
      </span>
    );
  }

  const title =
    resetModel.rows.length > 8 ? `Upcoming resets (${resetModel.rows.length})` : "Upcoming resets";

  return (
    <Popover>
      <PopoverTrigger
        openOnHover
        delay={0}
        closeDelay={150}
        render={
          <button
            type="button"
            data-fork-ul="reset-pill"
            data-testid="fork-reset-pill"
            aria-label={
              resetModel.extraResetCount > 0
                ? `${resetText} (+${resetModel.extraResetCount} more resets)`
                : resetText
            }
          />
        }
      >
        <span>{resetText}</span>
        {resetModel.extraResetCount > 0 ? (
          <span data-fork-ul="reset-plus">+{resetModel.extraResetCount}</span>
        ) : null}
      </PopoverTrigger>
      <PopoverPopup side="top" sideOffset={6} width="auto" padding="none">
        <div data-fork-ul="pop" data-testid="fork-resets-popover">
          <div data-fork-ul={resetModel.scrollable ? "pop-scroll" : undefined}>
            <table data-fork-ul="pop-table">
              <thead>
                <tr>
                  <th data-align="left" colSpan={resetModel.hasAnyPlan ? 3 : 2}>
                    {title}
                  </th>
                  <th data-align="right">{showUsed ? "Used" : "Left"}</th>
                  <th data-align="left" colSpan={2}>
                    Resets
                  </th>
                </tr>
              </thead>
              <tbody>
                {resetModel.rows.map((row) => (
                  <tr
                    key={row.accountKey}
                    data-urgency={row.tier}
                    data-day-break={row.isDayBreak ? "true" : undefined}
                    data-before-break={row.isBeforeBreak ? "true" : undefined}
                  >
                    <td data-col="sh">
                      <span data-fork-ul="sh">{row.shorthand}</span>
                    </td>
                    <td data-col="name">{row.accountName}</td>
                    {resetModel.hasAnyPlan ? <td data-col="plan">{row.plan ?? ""}</td> : null}
                    <td
                      data-col="left"
                      data-empty={row.remainingPercent === 0 ? "true" : undefined}
                    >
                      {row.displayedPercent}%
                    </td>
                    <td data-col="day" data-tier={row.tier}>
                      {row.dayLabel}
                    </td>
                    <td
                      data-col="clk"
                      data-tier={row.tier}
                      data-hour12={resetModel.is12Hour ? "true" : undefined}
                    >
                      {row.clockLabel}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </PopoverPopup>
    </Popover>
  );
}

/** Why the weekly limit stops these accounts before their 5-hour limit does (fork issue 2781). */
function WeeklyCapPopup({ slices }: { readonly slices: readonly BarSlice[] }) {
  return (
    <PopoverPopup side="top" sideOffset={6} width="auto" padding="none">
      <div data-fork-ul="pop" data-testid="fork-weekly-cap-popover">
        <div data-fork-ul="pop-title">The weekly limit comes first</div>
        <div data-fork-ul="pop-cap">
          {slices.flatMap((slice) =>
            slice.weeklyCap
              ? [
                  <p key={slice.accountKey}>
                    <strong>{slice.accountName}</strong>{" "}
                    {slice.weeklyCap.weekRemainingPercent === 0
                      ? "has nothing left of its week, so this window cannot be used."
                      : `has ${slice.weeklyCap.weekRemainingPercent}% of its week left, enough for ${slice.remainingPercent}% of a full window.`}{" "}
                    <span>
                      The provider&apos;s own number for this window is{" "}
                      {slice.weeklyCap.reportedPercent}% left.
                    </span>
                  </p>,
                ]
              : [],
          )}
        </div>
      </div>
    </PopoverPopup>
  );
}

function ForkUsageWindowCard({
  windowModel,
  color,
  isMultiAccount,
  showUsed,
  now,
}: {
  readonly windowModel: PreparedPoolWindow;
  readonly color: string;
  readonly isMultiAccount: boolean;
  readonly showUsed: boolean;
  readonly now: number;
}) {
  const [hoveredKey, setHoveredKey] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(false);

  const hasOverflow = windowModel.slices.length > 8;
  const useGridRail = windowModel.slices.length >= 8;
  const hiddenOverflowCount = hasOverflow ? windowModel.slices.length - OVERFLOW_CAP : 0;
  const interactiveBar = isMultiAccount && windowModel.activeSlices.length > 1;

  const hoveredSlice =
    hoveredKey !== null
      ? (windowModel.slices.find((slice) => slice.accountKey === hoveredKey) ?? null)
      : null;
  const hoveredIndex =
    hoveredKey !== null
      ? windowModel.slices.findIndex((slice) => slice.accountKey === hoveredKey)
      : -1;
  const previewInMoreButton =
    hasOverflow && !expanded && hoveredSlice !== null && hoveredIndex >= OVERFLOW_CAP;

  const { blockedPercent, blockedWidthPercent } = windowModel;
  const cappedSlices = windowModel.slices.filter((slice) => slice.weeklyCap !== null);
  const sliceWidth = windowModel.activeSlices.reduce((sum, slice) => sum + slice.widthPercent, 0);
  const barStyle = { "--fork-ul-provider": color } as CSSProperties;

  return (
    <div
      data-fork-ul="card"
      data-rail={isMultiAccount ? "true" : "false"}
      data-testid="fork-usage-window-card"
    >
      <div data-fork-ul="meta">
        {windowModel.displayLabel ? (
          <span data-fork-ul="label">{windowModel.displayLabel}</span>
        ) : (
          <span data-fork-ul="label" aria-hidden="true" />
        )}
        <span data-fork-ul="val">
          <span data-fork-ul="pct">{windowModel.headlineDisplayedPercent}%</span>
          <span data-fork-ul="unit">{showUsed ? "used" : "left"}</span>
          {windowModel.pace ? (
            <ForkPacePill pace={windowModel.pace} isSingleAccount={!isMultiAccount} />
          ) : null}
        </span>
      </div>

      <div data-fork-ul="right">
        <div
          data-fork-ul="bar"
          data-static={!interactiveBar ? "true" : "false"}
          data-dense={windowModel.isDense ? "true" : "false"}
          data-blocked={blockedPercent > 0 ? "true" : undefined}
          data-highlight={hoveredKey !== null && interactiveBar ? "true" : "false"}
          style={barStyle}
          data-testid="fork-usage-bar"
        >
          <div
            data-fork-ul="slices"
            onMouseLeave={() => {
              if (hoveredKey !== null) setHoveredKey(null);
            }}
          >
            {windowModel.activeSlices.map((slice) => {
              const props = {
                "data-fork-ul": "slice",
                "data-lit": hoveredKey === slice.accountKey ? "true" : undefined,
                "data-testid": "fork-usage-slice",
                "data-account-key": slice.accountKey,
                "data-shorthand": slice.shorthand,
                style: { width: `${slice.widthPercent}%` },
                onMouseEnter: interactiveBar ? () => setHoveredKey(slice.accountKey) : undefined,
              };
              return slice.weeklyCap ? (
                <Popover key={slice.accountKey}>
                  <PopoverTrigger
                    openOnHover
                    delay={0}
                    closeDelay={150}
                    render={
                      <button
                        type="button"
                        aria-label={`${slice.accountName}: ${slice.displayedPercent}% ${showUsed ? "used" : "left"}, the weekly limit comes first`}
                        {...props}
                      />
                    }
                  />
                  <WeeklyCapPopup slices={[slice]} />
                </Popover>
              ) : (
                <div key={slice.accountKey} {...props} />
              );
            })}
            {blockedPercent > 0 ? (
              <Popover>
                <PopoverTrigger
                  openOnHover
                  delay={0}
                  closeDelay={150}
                  render={
                    <button
                      type="button"
                      tabIndex={-1}
                      aria-hidden="true"
                      data-fork-ul="blocked"
                      data-flush={sliceWidth + blockedWidthPercent > 99.5 ? "true" : undefined}
                      data-testid="fork-usage-blocked"
                      style={{ width: `${blockedWidthPercent}%` }}
                    />
                  }
                />
                <WeeklyCapPopup slices={cappedSlices} />
              </Popover>
            ) : null}
          </div>
          <div data-fork-ul="bar-inner">
            <ForkResetPill
              windowModel={windowModel}
              isMultiAccount={isMultiAccount}
              showUsed={showUsed}
              now={now}
            />
          </div>
        </div>

        <div data-fork-ul="foot" data-blocked={blockedPercent > 0 ? "true" : undefined}>
          {isMultiAccount ? (
            <div
              data-fork-ul="rail"
              data-grid={useGridRail ? "true" : "false"}
              data-expanded={expanded ? "true" : "false"}
              data-has-lit={hoveredKey !== null && interactiveBar ? "true" : "false"}
              data-testid="fork-shorthand-rail"
            >
              {windowModel.slices.map((slice, index) => {
                const isOverflowHidden = hasOverflow && index >= OVERFLOW_CAP;
                const isLit = hoveredKey === slice.accountKey;
                return (
                  <span
                    key={slice.accountKey}
                    data-fork-ul="tag"
                    data-zero={slice.remainingPercent === 0 ? "true" : undefined}
                    data-overflow={isOverflowHidden ? "true" : undefined}
                    data-lit={isLit ? "true" : undefined}
                    data-testid="fork-rail-tag"
                    data-account-key={slice.accountKey}
                  >
                    <span data-fork-ul="sh">{slice.shorthand}</span>
                    <span data-fork-ul="pc">{slice.displayedPercent}%</span>
                  </span>
                );
              })}

              {hasOverflow ? (
                <button
                  type="button"
                  data-fork-ul="more"
                  data-lit={previewInMoreButton ? "true" : undefined}
                  data-testid="fork-rail-more"
                  aria-expanded={expanded}
                  onClick={() => setExpanded((current) => !current)}
                >
                  {previewInMoreButton && hoveredSlice ? (
                    <>
                      <span data-fork-ul="sh">{hoveredSlice.shorthand}</span>
                      <span data-fork-ul="pc">{hoveredSlice.displayedPercent}%</span>
                    </>
                  ) : expanded ? (
                    "Show less"
                  ) : (
                    <>
                      <span data-fork-ul="sh">+{hiddenOverflowCount}</span>
                      <span>more</span>
                    </>
                  )}
                </button>
              ) : null}
            </div>
          ) : null}

          {blockedPercent > 0 ? (
            <Popover>
              <PopoverTrigger
                openOnHover
                delay={0}
                closeDelay={150}
                render={
                  <button
                    type="button"
                    data-fork-ul="blocked-legend"
                    data-testid="fork-blocked-legend"
                  />
                }
              >
                <span data-fork-ul="blocked-swatch" aria-hidden="true" />
                {blockedPercent}% blocked by the weekly limit
              </PopoverTrigger>
              <WeeklyCapPopup slices={cappedSlices} />
            </Popover>
          ) : null}
        </div>
      </div>

      {windowModel.description ? <p data-fork-ul="description">{windowModel.description}</p> : null}
    </div>
  );
}

function ForkProviderSection({
  prepared,
  now,
  showUsed,
  links,
}: {
  readonly prepared: PreparedProviderPool;
  readonly now: number;
  readonly showUsed: boolean;
  readonly links: readonly ExternalUsageLink[];
}) {
  const { pool, isMultiAccount, windows } = prepared;
  const color = barColor(pool.driver);
  const label = providerClients.get(pool.driver)?.label ?? String(pool.driver);
  const creditItems = pool.accounts.flatMap((account) =>
    account.redeem && account.limits.resetCredits?.availableCount
      ? [{ account, redeem: account.redeem, credits: account.limits.resetCredits }]
      : [],
  );

  if (windows.length === 0 && creditItems.length === 0) return null;

  return (
    <section className="flex flex-col gap-2.5" data-testid={`fork-provider-${pool.driver}`}>
      <div className="flex items-center gap-1">
        <h2 className="flex items-center gap-2 text-sm font-medium text-foreground">
          <ProviderInstanceIcon
            driverKind={pool.driver}
            displayName={label}
            indicatorBackground="var(--background)"
            className="size-5"
            iconClassName="size-4 text-foreground/80"
          />
          {label}
        </h2>
        {links.map((link) => (
          <ExternalUsageInfo key={`${link.driver}:${link.url}`} link={link} />
        ))}
      </div>

      {windows.map((windowModel) => (
        <ForkUsageWindowCard
          key={`${windowModel.poolWindow.kind}:${windowModel.poolWindow.id}`}
          windowModel={windowModel}
          color={color}
          isMultiAccount={isMultiAccount}
          showUsed={showUsed}
          now={now}
        />
      ))}

      {creditItems.length > 0 ? (
        <ul className="flex flex-col gap-2 pt-1" data-testid="fork-combined-reset-credits">
          {creditItems.map(({ account, redeem, credits }) => (
            <li key={account.key} className="flex flex-col gap-1">
              {isMultiAccount ? (
                <span className="text-xs font-medium text-foreground/80">
                  {accountLabel(account)}
                </span>
              ) : null}
              <ResetCredits
                environmentId={redeem.environmentId}
                input={redeem.input}
                credits={credits}
                now={now}
              />
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}

export function ForkUsageLimitsView({
  presentations,
  now,
  settingsOverride,
}: {
  readonly presentations: LimitPresentations;
  readonly now: number;
  readonly settingsOverride?: ForkUsageLimitsSettingsOverride | undefined;
}) {
  const clientShowUsed = useClientSettings((settings) => settings.usageLimitsShowUsed);
  const primaryTimestampFormat = usePrimarySettings((settings) => settings.timestampFormat);
  const primaryHiddenUsageWindows = usePrimarySettings((settings) => settings.hiddenUsageWindows);
  const primaryUsagePlanLabels = usePrimarySettings((settings) => settings.usagePlanLabels);
  const m = useMessages();

  const showUsed = settingsOverride?.showUsed ?? clientShowUsed;
  const timestampFormat = settingsOverride?.timestampFormat ?? primaryTimestampFormat;
  const hiddenUsageWindows = settingsOverride?.hiddenUsageWindows ?? primaryHiddenUsageWindows;
  const usagePlanLabels = settingsOverride?.usagePlanLabels ?? primaryUsagePlanLabels;

  const pools = collectLimitPools(collectLimitAccounts(presentations), now);
  const instanceIdsByKey = buildAccountInstanceIdsMap(presentations);
  const pickerInitials = accountPickerInitials(presentations);
  const preparedPools = pools.map((pool) =>
    prepareProviderPool({
      pool,
      now,
      timestampFormat,
      showUsed,
      hiddenUsageWindows,
      usagePlanLabels,
      instanceIdsByKey,
      pickerInitials,
      resolveWindowDetails:
        pool.driver === "cursor"
          ? (window) => cursorUsageWindowDetails(window.id, pool, m)
          : undefined,
      timeZone: settingsOverride?.timeZone,
    }),
  );

  const visiblePools = preparedPools.filter(
    (prepared) =>
      prepared.windows.length > 0 ||
      prepared.pool.accounts.some((account) =>
        Boolean(account.redeem && account.limits.resetCredits?.availableCount),
      ),
  );
  const totalHiddenBySetting = preparedPools.reduce(
    (sum, prepared) => sum + prepared.hiddenCount,
    0,
  );
  const quotaSources = collectHttpQuotaSources(presentations);
  const notices = collectLimitNotices(withoutCoveredNotices(presentations), m);
  const externalLinks = collectExternalUsageLinks(presentations, m);
  const visibleDriverSet = new Set(visiblePools.map((prepared) => prepared.pool.driver));
  const unplacedLinks = externalLinks.filter((link) => !visibleDriverSet.has(link.driver));

  return (
    <div data-fork-ul="root" className="flex flex-col gap-6" data-testid="fork-usage-limits-view">
      {visiblePools.length === 0 &&
      notices.length === 0 &&
      externalLinks.length === 0 &&
      quotaSources.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          {totalHiddenBySetting > 0
            ? "All reported usage windows are hidden by your Usage · Limits settings."
            : "No provider on the selected environments reports subscription limits."}
        </p>
      ) : null}

      {visiblePools.map((prepared) => (
        <ForkProviderSection
          key={prepared.pool.driver}
          prepared={prepared}
          now={now}
          showUsed={showUsed}
          links={externalLinks.filter((link) => link.driver === prepared.pool.driver)}
        />
      ))}

      {quotaSources.map((source) => (
        <section key={source.key} className="space-y-3 rounded-xl border p-4">
          <h2 className="text-sm font-medium">{source.label}</h2>
          {source.quotaAccounts?.map((account) => (
            <div key={account.id} className="space-y-1">
              <h3 className="text-sm font-medium">{account.label}</h3>
              {account.windows.map((window) => {
                const remaining = remainingPercent(window);
                const reset = formatResetsIn(window, now, m);
                return (
                  <div
                    key={window.id}
                    className="flex justify-between gap-3 text-sm text-muted-foreground"
                  >
                    <span>{window.label}</span>
                    <span>
                      {showUsed
                        ? `${usageLimitDisplayPercent(remaining, true)}% used`
                        : `${remaining}% left`}
                      {reset ? ` · ${reset}` : ""}
                    </span>
                  </div>
                );
              })}
            </div>
          ))}
        </section>
      ))}

      {unplacedLinks.map((link) => (
        <section
          key={`${link.driver}:${link.url}`}
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border p-4"
        >
          <div className="flex min-w-0 flex-1 items-center gap-3">
            {link.url === CHATGPT_USAGE_URL ? (
              <OpenAI className="size-5 shrink-0" aria-hidden="true" />
            ) : null}
            <div className="min-w-0 space-y-1">
              <h2 className="text-sm font-medium">{link.label}</h2>
              <p className="text-xs break-words text-muted-foreground">
                {link.accounts.join(", ")}
              </p>
              <p className="max-w-xl text-xs text-muted-foreground empty:hidden">
                <ExternalUsageMessage link={link} />
              </p>
            </div>
          </div>
          <ManageUsageButton link={link} />
        </section>
      ))}

      {notices.length > 0 ? (
        <Alert variant="warning" controlAlignment="first-line">
          <AlertTriangleIcon />
          {notices.map((notice) => (
            <AlertTitle key={notice} className="break-words">
              {notice}
            </AlertTitle>
          ))}
        </Alert>
      ) : null}
    </div>
  );
}
