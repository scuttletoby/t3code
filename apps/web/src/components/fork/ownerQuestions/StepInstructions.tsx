import { useState } from "react";
import { T, useGT } from "gt-react";
import { ExternalLinkIcon } from "lucide-react";
import { useOpenLink } from "~/browser/useOpenLink";
import { MessageCopyButton } from "../../chat/MessageCopyButton";
import { Button } from "../../ui/button";

export function StepInstructions({
  link,
  code,
}: {
  readonly link?: string | undefined;
  readonly code?: string | undefined;
}) {
  const gt = useGT();
  const open = useOpenLink(null);
  const [failed, setFailed] = useState(false);
  const url = link && URL.canParse(link) ? new URL(link) : null;
  return (
    <>
      {url?.protocol === "https:" && !url.username && !url.password ? (
        <div>
          <Button
            type="button"
            size="sm"
            variant="outline"
            title={url.href}
            onClick={() => {
              setFailed(false);
              void open(url.href).catch(() => setFailed(true));
            }}
          >
            <ExternalLinkIcon />
            <span className="truncate">{gt`Open ${{ host: url.host }}`}</span>
          </Button>
          {failed ? (
            <p role="alert" className="text-destructive">
              <T>Could not open the link.</T>
            </p>
          ) : null}
        </div>
      ) : null}
      {code ? (
        <div className="flex min-w-0 items-start gap-2 rounded-md border bg-background p-2 text-foreground">
          <code className="min-w-0 flex-1 self-center text-xs whitespace-pre-wrap wrap-anywhere">
            {code}
          </code>
          <MessageCopyButton
            text={code}
            label={gt`Copy`}
            className="after:content-[attr(aria-label)]"
          />
        </div>
      ) : null}
    </>
  );
}
