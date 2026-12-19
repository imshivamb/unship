/**
 * The Unship actions. The Rovo agent calls them in chat, and outside agents such as Claude
 * Code call them as MCP tools. Each returns JSON text.
 *
 * An agent acts for a person: every call first checks what that person may do in the Jira
 * project that the repository belongs to.
 */
import { getConnection } from './connection';
import * as db from './db';
import * as jira from './jira';
import { propose, Refusal } from './lifecycle';
import { match, safety } from './lookup';
import { originStory, tell } from './origin';
import type { EvidenceItem, Scan } from './types';

interface Payload {
  context?: { cloudId?: string };
  [input: string]: unknown;
}

const text = (payload: Payload, name: string): string => String(payload[name] ?? '').trim();

/** The scan an agent asks about, after the permission check. */
async function scanFor(payload: Payload, permission: jira.Permission = 'BROWSE_PROJECTS'): Promise<Scan> {
  const scan = await db.getScan(text(payload, 'repository') || null);
  if (!scan) {
    const known = await db.listRepositories();
    throw new Refusal(
      known.length
        ? `No evidence for that repository. Known repositories: ${known.join(', ')}.`
        : 'Unship has no evidence yet. Run the unship-scan workflow, or load the demo data on the Unship page in Jira.',
    );
  }
  const project = (await getConnection(scan.repository))?.project;
  if (!project || !(await jira.userMay(project, permission))) {
    throw new Refusal(`You do not have the ${permission} permission in the Jira project of ${scan.repository}.`);
  }
  return scan;
}

async function oneItem(scan: Scan, target: string): Promise<EvidenceItem> {
  const found = match(await db.listItems(scan.repository), target);
  if (found.length !== 1) {
    throw new Refusal(
      found.length
        ? `${target} matches ${found.length} items; name one: ${found.slice(0, 10).map((i) => i.symbol).join(', ')}.`
        : `The last scan of ${scan.repository} does not know ${target}.`,
    );
  }
  return found[0];
}

/** Wrap a tool: refusals become a normal answer, so the agent can explain them. */
const tool =
  (run: (payload: Payload) => Promise<unknown>) =>
  async (payload: Payload): Promise<string> => {
    try {
      return JSON.stringify(await run(payload), null, 2);
    } catch (error) {
      if (!(error instanceof Refusal)) {
        console.error('tool failed', error);
      }
      return JSON.stringify({ error: error instanceof Refusal ? error.message : 'Unship could not answer.' });
    }
  };

/** `is_safe_to_delete`: the check to make before any deletion. */
export const isSafeToDelete = tool(async (payload) => {
  const scan = await scanFor(payload);
  const target = text(payload, 'target');
  const found = match(await db.listItems(scan.repository), target);
  if (!found.length) {
    return {
      target,
      verdict: 'unknown',
      safe: false,
      why: `The last scan of ${scan.repository} does not know ${target}.`,
      next: 'Do not delete it on this answer. Scan again or ask a person.',
    };
  }
  const answers = found.slice(0, 25).map((item) => safety(scan, item));
  return {
    repository: scan.repository,
    commit: scan.repo.commit,
    scanned_at: scan.generated_at,
    all_safe: answers.length === found.length && answers.every((answer) => answer.safe),
    matches: found.length,
    items: answers,
  };
});

/** `get_evidence`: everything the scan knows about one item. */
export const getEvidence = tool(async (payload) => {
  const scan = await scanFor(payload);
  const item = await oneItem(scan, text(payload, 'target'));
  const { repository, window, usage, mode } = scan;
  return { repository, window, usage, mode, item };
});

/** `get_origin`: why the code exists. */
export const getOrigin = tool(async (payload) => {
  const scan = await scanFor(payload);
  const item = await oneItem(scan, text(payload, 'target'));
  const story = await originStory(scan.repository, item, payload.context?.cloudId ?? '');
  return { symbol: item.symbol, story: tell(story), ...story };
});

/** `list_candidates`: unused code, best candidates first. */
export const listCandidates = tool(async (payload) => {
  const scan = await scanFor(payload);
  const kind = text(payload, 'kind').toLowerCase();
  const order = { high: 0, medium: 1, low: 2 };
  const candidates = (await db.listItems(scan.repository))
    .filter((item) => item.verdict === 'candidate' && (!kind || item.kind === kind))
    .sort((a, b) => order[a.confidence ?? 'low'] - order[b.confidence ?? 'low'] || a.symbol.localeCompare(b.symbol));
  const page = Math.max(1, Number(payload.page) || 1);
  return {
    repository: scan.repository,
    scanned_at: scan.generated_at,
    total: candidates.length,
    page,
    candidates: candidates.slice((page - 1) * 25, page * 25).map((item) => ({
      symbol: item.symbol,
      kind: item.kind,
      confidence: item.confidence,
      location: `${item.location.file}:${item.location.line}`,
      also_removes: item.includes,
      origin: item.origin?.title ?? null,
    })),
  };
});

/** `propose_retirement`: open the Jira issue. A person still has to approve it. */
export const proposeRetirement = tool(async (payload) => {
  const scan = await scanFor(payload, 'EDIT_ISSUES');
  const retirement = await propose(scan, await oneItem(scan, text(payload, 'target')));
  return {
    symbol: retirement.symbol,
    issue: retirement.issue_key,
    status: retirement.status,
    next: 'A person approves it in Jira. Unship then changes the code, proves the change and merges it.',
  };
});

/** `get_obituary`: what happened to a retired item, with its receipt. */
export const getObituary = tool(async (payload) => {
  const scan = await scanFor(payload);
  const target = text(payload, 'target');
  const retirement =
    (await db.findRetirementByIssue(target.toUpperCase())) ?? (await db.findRetirement(scan.repository, target));
  if (!retirement || retirement.repo !== scan.repository) {
    throw new Refusal(`There is no retirement of ${target} in ${scan.repository}.`);
  }
  const { symbol, status, issue_key: issue, page_url: page, receipt, proof, pull, reason } = retirement;
  return { symbol, status, issue, page, receipt, proof: proof?.summary, pull_request: pull?.url, reason };
});
