/**
 * The `scan-intake` web trigger: the one door into the app from a repository's CI and from a
 * running application. Every request must be signed with the repository's own secret.
 *
 * Two kinds of body come in: evidence documents (`unship.evidence/v1`) and lifecycle events
 * (`unship.event/v1`).
 */
import type { WebTriggerRequest, WebTriggerResponse } from '@forge/api';

import { getConnection } from './connection';
import { getScan, saveScan } from './db';
import { receive } from './lifecycle';
import { verify } from './signature';

const header = (request: WebTriggerRequest, name: string): string | undefined => request.headers[name]?.[0];

const reply = (statusCode: number, body: Record<string, unknown>): WebTriggerResponse => ({
  statusCode,
  headers: { 'Content-Type': ['application/json'] },
  body: JSON.stringify(body),
});

export async function handler(request: WebTriggerRequest): Promise<WebTriggerResponse> {
  if (request.method !== 'POST') {
    return reply(405, { error: 'POST only' });
  }
  let body: Record<string, any>;
  try {
    body = JSON.parse(request.body);
  } catch {
    return reply(400, { error: 'the body is not JSON' });
  }
  // The body only says which secret to check; nothing in it is trusted before that check.
  const repository = typeof body?.repo?.name === 'string' ? body.repo.name : '';
  const connection = repository ? await getConnection(repository) : undefined;
  const check = verify(
    connection?.secret ?? '',
    header(request, 'x-unship-timestamp'),
    header(request, 'x-unship-signature'),
    request.body,
  );
  if (!connection || !check.ok) {
    return reply(401, { error: connection && !check.ok ? check.reason : 'unknown repository or bad signature' });
  }

  if (body.schema === 'unship.evidence/v1' && Array.isArray(body.items)) {
    const last = await getScan(repository);
    if (last && !last.demo && last.generated_at > body.generated_at) {
      return reply(200, { accepted: false, reason: 'a newer scan is already here' });
    }
    await saveScan(repository, body as any);
    console.log('evidence', repository, body.status, body.items.length, 'items');
    return reply(202, { accepted: 'evidence', items: body.items.length });
  }
  if (body.schema === 'unship.event/v1' && typeof body.item === 'string') {
    console.log('event', repository, body.item, body.event);
    await receive(repository, body.item, { event: body.event, at: body.at, data: body.data ?? {} });
    return reply(202, { accepted: 'event' });
  }
  return reply(400, { error: 'expected an evidence document or a lifecycle event' });
}
