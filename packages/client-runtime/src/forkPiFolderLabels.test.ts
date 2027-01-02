import { assert, it } from "@effect/vitest";
import { PI_LIMITS_UNREADABLE } from "@t3tools/contracts";

import { errorDisplayMessage } from "./errors/translatable.ts";
import { withPiLimitText } from "./forkPiFolderLabels.ts";

it("shows the server's refusal to add a project in the person's language", () => {
  const shown = (message: string) =>
    errorDisplayMessage(
      withPiLimitText(new Error(message)),
      ((text: string) => `de:${text}`) as never,
    );
  assert.equal(shown(PI_LIMITS_UNREADABLE), `de:${PI_LIMITS_UNREADABLE}`);
  assert.equal(shown("Another error"), "Another error");
});
