/**
 * Fork: what Work and its Free time say to each other, and how each knows the other. Free time
 * proves its environment's key, so Work never goes by a name; Work signs each order with the key
 * Free time was started with, so no agent and no other program can give one.
 */
import { EnvironmentId } from "@t3tools/contracts";
import { hostKeyThumbprint } from "@t3tools/shared/hostRequest";
import { decodeRelayJwt, verifyRelayJwt } from "@t3tools/shared/relayJwt";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";

import type { EnvironmentSigningKey } from "../cloud/environmentKeys.ts";
import type { FreeTimeDesk } from "./freeTimePass.ts";

/** Where the T3 of Free time answers, on its own computer only. */
export const FREE_TIME_PATH = "/api/fork/free-time";

const WORK = "t3-work";
const FREE_TIME = "t3-free-time";
const ORDER_TYP = "t3-work-order+jwt";
const WHO_TYP = "t3-free-time-who+jwt";

type Signer = Pick<EnvironmentSigningKey["Service"], "sign" | "publicKey">;

const Who = Schema.Struct({
  /** Work's own random text: an answer given to somebody else does not fit. */
  nonce: Schema.String,
  environmentId: EnvironmentId,
  publicKey: Schema.String,
  question: Schema.String,
});

const Order = Schema.Union([
  Schema.Struct({ do: Schema.Literal("pass"), question: Schema.String }),
  /** Ask to be added to the T3 account with this address, as `t3 connect --for` does. */
  Schema.Struct({
    do: Schema.Literal("connect"),
    question: Schema.String,
    address: Schema.String,
  }),
]);
export type Order = typeof Order.Type;

export const Ask = Schema.Union([
  Schema.Struct({ ask: Schema.Literal("who"), nonce: Schema.String }),
  Schema.Struct({ ask: Schema.Literal("order"), order: Schema.String }),
]);

/** The request a person approves: they compare `code` with the one on their device. */
export const ConnectRequest = Schema.Struct({
  status: Schema.String,
  code: Schema.optionalKey(Schema.String),
  for: Schema.optionalKey(Schema.String),
  expiresAt: Schema.optionalKey(Schema.String),
});
export type ConnectRequest = typeof ConnectRequest.Type;

export const Answer = Schema.Union([
  Schema.Struct({ who: Schema.String }),
  Schema.Struct({ done: Schema.Literal("pass") }),
  Schema.Struct({ done: Schema.Literal("connect"), request: ConnectRequest }),
  Schema.Struct({ refused: Schema.String }),
]);
export type Answer = typeof Answer.Type;

const sign = Effect.fn("FreeTimeTalk.sign")(function* (
  signer: Signer,
  typ: string,
  [issuer, audience]: readonly [string, string],
  claims: Readonly<Record<string, unknown>>,
) {
  const at = Math.floor((yield* Clock.currentTimeMillis) / 1_000);
  return yield* signer.sign({
    typ,
    payload: { ...claims, iss: issuer, aud: audience, iat: at, exp: at + 60 },
  });
});

export const signWho = (signer: Signer, claims: Omit<typeof Who.Type, "publicKey">) =>
  sign(signer, WHO_TYP, [FREE_TIME, WORK], { ...claims, publicKey: signer.publicKey.trim() });

/** Who answered: its environment, the key it proved, and the question it wants signed. */
export const readWho = Effect.fn("FreeTimeTalk.readWho")(
  function* (token: string, nonce: string) {
    const { publicKey } = yield* decodeRelayJwt(token);
    const who = yield* verifyRelayJwt(Who, {
      token,
      publicKey: String(publicKey),
      typ: WHO_TYP,
      issuer: FREE_TIME,
      audience: WORK,
    });
    const key = hostKeyThumbprint(who.publicKey);
    return key === null || who.nonce !== nonce
      ? undefined
      : { environmentId: who.environmentId, key, question: who.question };
  },
  Effect.option,
  Effect.map(Option.getOrUndefined),
);

export const signOrder = (signer: Signer, order: Order) =>
  sign(signer, ORDER_TYP, [WORK, FREE_TIME], order);

/** The order, when the Work this Free time belongs to gave it, for a question asked here just now. */
export const readOrder = Effect.fn("FreeTimeTalk.readOrder")(function* (
  desk: FreeTimeDesk,
  token: string,
) {
  const order = yield* verifyRelayJwt(Order, {
    token,
    publicKey: desk.work.publicKey,
    typ: ORDER_TYP,
    issuer: WORK,
    audience: FREE_TIME,
  }).pipe(Effect.option);
  return Option.isSome(order) && (yield* desk.asked(order.value.question))
    ? order.value
    : undefined;
});
