/**
 * Checks the signature that the Unship CLI's `forge` reporter puts on every request.
 *
 * The CLI sends two headers:
 * - `X-Unship-Timestamp`: Unix seconds when it sent the request.
 * - `X-Unship-Signature`: `sha256=` + HMAC-SHA256 of `"<timestamp>." + body`, keyed with
 *   the secret shared between the repository's CI and this app.
 */
import { createHmac, timingSafeEqual } from 'node:crypto';

/** Requests older or newer than this many seconds are refused, so they cannot be replayed. */
export const MAX_SKEW_SECONDS = 300;

export type SignatureCheck = { ok: true } | { ok: false; reason: string };

/** The signature header value for `body` sent at `timestamp`. */
export function sign(secret: string, timestamp: string, body: string): string {
  return 'sha256=' + createHmac('sha256', secret).update(`${timestamp}.${body}`).digest('hex');
}

/** Check one request's timestamp and signature against the shared secret. */
export function verify(
  secret: string,
  timestamp: string | undefined,
  signature: string | undefined,
  body: string,
  nowSeconds: number = Math.floor(Date.now() / 1000),
): SignatureCheck {
  if (!timestamp || !signature) {
    return { ok: false, reason: 'missing signature headers' };
  }
  const sentAt = Number(timestamp);
  if (!Number.isInteger(sentAt) || Math.abs(nowSeconds - sentAt) > MAX_SKEW_SECONDS) {
    return { ok: false, reason: 'stale or invalid timestamp' };
  }
  const expected = Buffer.from(sign(secret, timestamp, body));
  const received = Buffer.from(signature);
  if (expected.length !== received.length || !timingSafeEqual(expected, received)) {
    return { ok: false, reason: 'bad signature' };
  }
  return { ok: true };
}
