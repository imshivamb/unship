/**
 * The life of a retirement. A person decides in Jira; CI does the work and reports back; the
 * running app reports calls to retired code. This module moves each retirement between its
 * states and keeps the Jira issue and the Confluence page in step.
 */
import { getConnection } from './connection';
import { publishObituary } from './confluence';
import * as db from './db';
import { dispatch } from './github';
import * as jira from './jira';
import { isDemo, playRecorded } from './demo';
import type { EvidenceItem, LifeEvent, Retirement, Scan } from './types';

/** A request that cannot be done now; the message is for the person who asked. */
export class Refusal extends Error {}

const LABEL = 'unship';

/** The project that a repository's issues go to. */
async function projectOf(repository: string): Promise<string> {
  const project = (await getConnection(repository))?.project;
  if (!project) {
    throw new Refusal(`${repository} is not connected to a Jira project.`);
  }
  return project;
}

/** Open the Jira issue that proposes to retire one candidate. */
export async function propose(scan: Scan, item: EvidenceItem, project?: string): Promise<Retirement> {
  if (item.verdict !== 'candidate') {
    throw new Refusal(`${item.symbol} is ${item.verdict}: ${item.detail || item.reason}`);
  }
  if (item.evidence.used_only_by instanceof Array && item.evidence.used_only_by.length) {
    throw new Refusal(`${item.symbol} is still imported for ${item.evidence.used_only_by.join(', ')}. Retire that first.`);
  }
  const current = await db.findRetirement(scan.repository, item.symbol);
  if (current && !['failed', 'kept', 'buried'].includes(current.status)) {
    return current;
  }
  const origin = item.origin;
  const content = [
    ...(scan.demo ? [jira.paragraph('**Demo data:** a recorded run on the Shelf example repository.')] : []),
    jira.paragraph(
      `Unship found no use of \`${item.symbol}\` and proposes to retire it. Nothing changes until a person approves.`,
    ),
    jira.heading('Evidence'),
    jira.bullets([
      `No requests and no calls from ${scan.window.start} to ${scan.window.end}, while ${scan.usage.requests} recorded requests reached ${scan.usage.routes_with_traffic} other routes.`,
      'No live code, config, scheduled job or open issue refers to it.',
      `Location: \`${item.location.file}:${item.location.line}\`. Confidence: ${item.confidence}.`,
      ...(item.includes?.length ? [`Only used by it, so it goes too: ${item.includes.map((i) => `\`${i}\``).join(', ')}.`] : []),
      ...(item.warnings ?? []),
    ]),
    jira.heading('Origin'),
    jira.paragraph(
      origin
        ? `Added by ${origin.author} on ${origin.date.slice(0, 10)}: "${origin.title}"${origin.issues.length ? `, for ${origin.issues.join(', ')}` : ''}.`
        : 'Git does not say which commit introduced it.',
    ),
    jira.heading('How to decide'),
    jira.bullets([
      'Approve in the **Unship** panel of this issue, or move the issue to In Progress.',
      'Close the issue to keep the code as it is.',
    ]),
  ];
  const key = await jira.createIssue(project ?? (await projectOf(scan.repository)), `Retire ${item.symbol}`, content, [LABEL]);
  const retirement = await db.createRetirement({
    repo: scan.repository,
    symbol: item.symbol,
    kind: item.kind,
    issue_key: key,
    item,
    window: { start: scan.window.start, end: scan.window.end, requests: scan.usage.requests },
    demo: scan.demo,
  });
  await record(retirement, 'proposed', {});
  return retirement;
}

/** A person approved the next step: start the retirement, merge it, or delete for good. */
export async function approve(retirement: Retirement, by: string): Promise<void> {
  const scan = await db.getScan(retirement.repo);
  if (scan?.mode === 'report-only') {
    throw new Refusal('The policy mode is report-only, so Unship changes nothing.');
  }
  const steps = {
    proposed: { to: 'working', type: 'unship-retire' },
    failed: { to: 'working', type: 'unship-retire' },
    proven: { to: 'working', type: 'unship-merge' },
    watching: { to: 'removing', type: 'unship-retire' },
  } as const;
  const step = steps[retirement.status as keyof typeof steps];
  if (!step) {
    throw new Refusal(`There is nothing to approve: the retirement is ${retirement.status}.`);
  }
  if (retirement.status === 'watching' && !(await graceIsOver(retirement))) {
    throw new Refusal('The grace period is not over, or the last scan has not confirmed it yet.');
  }
  if (!(await db.moveRetirement(retirement.id, [retirement.status], step.to))) {
    return; // someone else approved it a moment ago
  }
  await record(retirement, 'approved', { by, step: step.type });
  try {
    if (isDemo(retirement)) {
      await playRecorded(retirement, step.to === 'removing' ? 'remove' : 'tombstone', receive);
      return;
    }
    await dispatch(retirement.repo, step.type, { item: retirement.symbol, approved: retirement.approval ?? null });
  } catch (error) {
    await db.moveRetirement(retirement.id, [step.to], retirement.status); // nothing started
    throw new Refusal(error instanceof Error ? error.message : String(error));
  }
  await quietly(() => retirement.issue_key && jira.moveTo(retirement.issue_key, 'indeterminate'));
}

/** The last scan says that the tombstone's grace period passed with no calls. */
export async function graceIsOver(retirement: Retirement): Promise<boolean> {
  if (isDemo(retirement)) {
    return true; // the recorded run already had its grace period
  }
  const scan = await db.getScan(retirement.repo);
  return scan?.tombstones.some((t) => t.item === retirement.symbol && t.decision === 'hard-delete') ?? false;
}

/** Apply one lifecycle event from CI or from the running app. */
export async function receive(repository: string, symbol: string, event: LifeEvent): Promise<void> {
  const retirement = await db.findRetirement(repository, symbol);
  if (!retirement) {
    console.log('event for an item without a retirement', repository, symbol, event.event);
    return;
  }
  const { data } = event;
  const issue = retirement.issue_key;
  const say = (...content: Parameters<typeof jira.comment>[1]) =>
    quietly(() => issue && jira.comment(issue, content));

  switch (event.event) {
    case 'pull_request': {
      await db.updateRetirement(retirement, {
        pull: data.url ? { number: data.number, url: data.url } : undefined,
        action: data.action,
        receipt: data.receipt,
        proof: undefined,
        reason: undefined,
      });
      await say(
        jira.paragraph(`Unship opened a pull request to ${data.action} \`${symbol}\`. Tests and the replay are running.`),
        ...(data.url ? [jira.link(`Pull request #${data.number}`, data.url)] : []),
      );
      break;
    }
    case 'proof': {
      const approval = { number: data.number, url: data.url, base: data.base, head: data.head, title: data.title, outcome: data.outcome };
      const { passed, summary, checks, differences, coverage, examples } = data as any;
      await db.updateRetirement(retirement, { proof: { passed, summary, checks, differences, coverage, examples }, approval });
      const scan = await db.getScan(repository);
      if (passed && scan?.mode === 'supervised') {
        await db.moveRetirement(retirement.id, ['working', 'removing'], 'proven');
      }
      await say(jira.paragraph(`${passed ? '**Proven.**' : '**Not proven.**'} ${summary.replace(/\*\*/g, '')}`));
      break;
    }
    case 'merged': {
      if (data.action === 'tombstone') {
        await db.updateRetirement(retirement, { tombstone: data.tombstone, grace_ends: data.grace_ends });
        await db.moveRetirement(retirement.id, ['working', 'proven'], 'watching');
        await say(
          jira.paragraph(
            `Merged. \`${symbol}\` is now a tombstone: it still works, and every call is reported. One call restores it. The grace period ends ${data.grace_ends}.`,
          ),
        );
      } else {
        await bury(await db.updateRetirement(retirement, { receipt: data.receipt }));
      }
      break;
    }
    case 'tombstone_hit': {
      // Only the first hit acts. A hit after the restoration started changes nothing.
      if (!(await db.moveRetirement(retirement.id, ['watching'], 'restoring'))) {
        return;
      }
      await say(
        jira.paragraph(`**Production called \`${symbol}\`** at ${data.first ?? event.at}. Unship is restoring it now.`),
      );
      if (isDemo(retirement)) {
        await db.addEvent(retirement.id, event);
        await playRecorded(retirement, 'restore', receive);
        return;
      }
      try {
        await dispatch(repository, 'unship-restore', { item: symbol, tombstone: data.id, hit: data });
      } catch (error) {
        await fail(retirement, `the restoration could not start: ${error instanceof Error ? error.message : error}`);
      }
      break;
    }
    case 'resurrected': {
      await db.updateRetirement(retirement, {
        pull: data.url ? { number: data.number, url: data.url } : undefined,
        story: data.story,
      });
      await db.moveRetirement(retirement.id, ['restoring', 'watching'], 'kept');
      await say(
        jira.paragraph(
          `**Restored.** \`${symbol}\` works as before and is marked \`unship: keep\`, so Unship never proposes it again. The observation window had no calls to it; the tombstone exists to catch exactly this.`,
        ),
        ...(data.url ? [jira.link(`Pull request #${data.number}`, data.url)] : []),
      );
      await quietly(() => issue && jira.label(issue, 'unship-kept'));
      await quietly(() => issue && jira.moveTo(issue, 'done'));
      break;
    }
    case 'failed': {
      await fail(retirement, data.reason);
      break;
    }
    default:
      break;
  }
  await db.addEvent(retirement.id, event);
}

async function fail(retirement: Retirement, reason: string): Promise<void> {
  const { issue_key: issue, symbol } = retirement;
  await db.updateRetirement(retirement, { reason });
  await db.moveRetirement(retirement.id, ['working', 'proven', 'removing', 'restoring'], 'failed');
  await quietly(
    () => issue && jira.comment(issue, [jira.paragraph(`**Stopped.** Nothing was merged for \`${symbol}\`: ${reason}`)]),
  );
  await quietly(() => issue && jira.label(issue, 'unship-failed'));
}

async function bury(retirement: Retirement): Promise<void> {
  const { issue_key: issue, symbol } = retirement;
  await db.moveRetirement(retirement.id, ['removing', 'working', 'proven'], 'buried');
  let url: string | undefined;
  await quietly(async () => {
    url = await publishObituary(retirement);
    await db.updateRetirement(retirement, { page_url: url });
  });
  const content = [
    jira.paragraph(`**Retired.** \`${symbol}\` is deleted: ${retirement.receipt?.lines_removed ?? 0} lines removed.`),
    ...(url ? [jira.link('Read its obituary', url)] : []),
  ];
  await quietly(() => issue && jira.comment(issue, content));
  await quietly(() => issue && jira.moveTo(issue, 'done'));
}

async function record(retirement: Retirement, event: string, data: Record<string, unknown>): Promise<void> {
  await db.addEvent(retirement.id, { event, at: new Date().toISOString(), data });
}

/** Run a side effect in Jira or Confluence; a failure there never loses the state change. */
async function quietly(action: () => unknown): Promise<void> {
  try {
    await action();
  } catch (error) {
    console.error('side effect failed:', String(error));
  }
}
