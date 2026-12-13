/**
 * The `scan-intake` web trigger: the one door from a repository's CI into the app.
 *
 * Every request must carry the `forge` reporter's signature. Two kinds of body come in:
 * - an evidence document (`schema: unship.evidence/v1`): the app keeps its summary;
 * - a dispatch request (`event: unship.dispatch`): the app starts a GitHub workflow.
 */
import type { WebTriggerRequest, WebTriggerResponse } from '@forge/api';
import { kvs } from '@forge/kvs';

import { repositoryDispatch } from './github';
import { verify } from './signature';
import { EvidenceSummary, summaryKey } from './summary';

function header(request: WebTriggerRequest, name: string): string | undefined {
  return request.headers[name.toLowerCase()]?.[0];
}

function reply(statusCode: number, body: Record<string, unknown>): WebTriggerResponse {
  return {
    statusCode,
    headers: { 'Content-Type': ['application/json'] },
    body: JSON.stringify(body),
  };
}

type Item = { verdict?: string };

function summarise(document: Record<string, any>): EvidenceSummary {
  const verdicts: Record<string, number> = {};
  for (const item of (document.items ?? []) as Item[]) {
    const verdict = item.verdict ?? 'unknown';
    verdicts[verdict] = (verdicts[verdict] ?? 0) + 1;
  }
  return {
    repository: document.repo?.name ?? null,
    commit: document.repo?.commit ?? null,
    generatedAt: document.generated_at ?? null,
    receivedAt: new Date().toISOString(),
    mode: document.mode ?? null,
    status: document.status ?? null,
    verdicts,
    tombstones: Object.keys(document.tombstones ?? {}).length,
  };
}

export async function handler(request: WebTriggerRequest): Promise<WebTriggerResponse> {
  if (request.method !== 'POST') {
    return reply(405, { error: 'POST only' });
  }
  const secret = process.env.UNSHIP_FORGE_SECRET;
  if (!secret) {
    return reply(503, { error: 'the app has no shared secret yet' });
  }
  const check = verify(
    secret,
    header(request, 'x-unship-timestamp'),
    header(request, 'x-unship-signature'),
    request.body ?? '',
  );
  if (!check.ok) {
    return reply(401, { error: check.reason });
  }

  let body: Record<string, any>;
  try {
    body = JSON.parse(request.body);
  } catch {
    return reply(400, { error: 'body is not JSON' });
  }

  if (body.schema === 'unship.evidence/v1') {
    const summary = summarise(body);
    await kvs.set(summaryKey(null), summary);
    if (summary.repository) {
      await kvs.set(summaryKey(summary.repository), summary);
    }
    console.log('evidence received', JSON.stringify(summary));
    return reply(202, { accepted: 'evidence', summary });
  }

  if (body.event === 'unship.dispatch') {
    try {
      const status = await repositoryDispatch(body.repository, body.event_type ?? 'unship', body.payload ?? {});
      console.log('dispatch sent', body.repository, body.event_type);
      return reply(202, { accepted: 'dispatch', github: status });
    } catch (error) {
      console.error('dispatch failed', String(error));
      return reply(502, { error: String(error) });
    }
  }

  return reply(400, { error: 'unknown body: expected an evidence document or a dispatch request' });
}
