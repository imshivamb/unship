/** What the Jira page and the issue panel can ask for. Permissions are checked on every call. */
import Resolver, { type Request } from '@forge/resolver';

import { checkToken } from './github';
import { connect, getConnection, REPOSITORY } from './connection';
import * as db from './db';
import { DEMO_REPOSITORY, loadDemo, recordedHit } from './demo';
import { userMay, type Permission } from './jira';
import { approve, graceIsOver, propose, receive, Refusal } from './lifecycle';
import { originStory } from './origin';
import type { Retirement, Scan } from './types';

const resolver = new Resolver();

/** The Jira project around the page or panel. Forge fills the context, not the browser. */
const projectKey = (request: Request): string => String(request.context.extension.project.key);

async function need(request: Request, permission: Permission): Promise<string> {
  const project = projectKey(request);
  if (!(await userMay(project, permission))) {
    throw new Refusal('You do not have permission to do this in this project.');
  }
  return project;
}

/** A scan of a repository that belongs to the project around the page. */
async function scanIn(project: string, repository: string): Promise<Scan> {
  const scan = await db.getScan(repository);
  if (!scan || (await getConnection(repository))?.project !== project) {
    throw new Refusal('This repository does not belong to this project.');
  }
  return scan;
}

async function retirementIn(project: string, id: string): Promise<Retirement> {
  const retirement = await db.getRetirement(id);
  if (!retirement) {
    throw new Refusal('This retirement does not exist.');
  }
  await scanIn(project, retirement.repo);
  return retirement;
}

/** Register a resolver function; a refusal becomes `{ error }`, which the page shows. */
function define(name: string, permission: Permission, run: (request: Request, project: string) => Promise<unknown>): void {
  resolver.define(name, async (request) => {
    try {
      return await run(request, await need(request, permission));
    } catch (error) {
      if (!(error instanceof Refusal)) {
        console.error(name, error);
      }
      return { error: error instanceof Refusal ? error.message : 'Something went wrong. Try again in a moment.' };
    }
  });
}

define('overview', 'BROWSE_PROJECTS', async ({ payload }, project) => {
  const repositories: string[] = [];
  for (const repository of await db.listRepositories()) {
    if ((await getConnection(repository))?.project === project) {
      repositories.push(repository);
    }
  }
  const selected = repositories.includes(payload.repository) ? payload.repository : repositories[0];
  if (!selected) {
    return { repositories, scan: null, items: [], retirements: [], project };
  }
  const [scan, items, retirements] = await Promise.all([
    db.getScan(selected),
    db.listItems(selected),
    db.listRetirements(selected),
  ]);
  return { repositories, scan, items, retirements, project };
});

define('origin', 'BROWSE_PROJECTS', async ({ payload, context }, project) => {
  await scanIn(project, payload.repository);
  const item = (await db.listItems(payload.repository)).find((candidate) => candidate.id === payload.itemId);
  if (!item) {
    throw new Refusal('This item is not in the last scan.');
  }
  return originStory(payload.repository, item, String(context.cloudId));
});

define('retirement', 'BROWSE_PROJECTS', async ({ payload, context }, project) => {
  const issueKey = context.extension.issue?.key as string | undefined;
  const found = issueKey ? await db.findRetirementByIssue(issueKey) : await retirementIn(project, payload.id);
  if (!found) {
    return null;
  }
  const [events, scan, ready] = await Promise.all([db.listEvents(found.id), db.getScan(found.repo), graceIsOver(found)]);
  return { retirement: found, events, mode: scan?.mode, grace_over: ready };
});

define('propose', 'EDIT_ISSUES', async ({ payload }, project) => {
  const scan = await scanIn(project, payload.repository);
  const item = (await db.listItems(scan.repository)).find((candidate) => candidate.id === payload.itemId);
  if (!item) {
    throw new Refusal('This item is not in the last scan.');
  }
  return propose(scan, item, project);
});

define('approve', 'EDIT_ISSUES', async ({ payload, context }, project) => {
  await approve(await retirementIn(project, payload.id), String(context.accountId));
  return { ok: true };
});

define('connect', 'ADMINISTER_PROJECTS', async ({ payload }, project) => {
  const repository = String(payload.repository ?? '').trim();
  const token = String(payload.token ?? '').trim();
  if (!REPOSITORY.test(repository) || repository === DEMO_REPOSITORY) {
    throw new Refusal('Write the repository as owner/name.');
  }
  const current = await getConnection(repository);
  if (current && current.project !== project && !(await userMay(current.project, 'ADMINISTER_PROJECTS'))) {
    throw new Refusal('This repository is connected to another project.');
  }
  const problem = token ? await checkToken(repository, token) : 'Paste a GitHub token.';
  if (problem) {
    throw new Refusal(problem);
  }
  return connect(repository, project, token);
});

define('loadDemo', 'ADMINISTER_PROJECTS', async (_request, project) => {
  await loadDemo(project);
  return { repository: DEMO_REPOSITORY };
});

/** Demo only: what happens when production calls the tombstone. */
define('demoHit', 'EDIT_ISSUES', async ({ payload }, project) => {
  const retirement = await retirementIn(project, payload.id);
  if (!retirement.demo) {
    throw new Refusal('Only demo data can simulate a production call.');
  }
  await receive(retirement.repo, retirement.symbol, recordedHit(retirement));
  return { ok: true };
});

export const handler = resolver.getDefinitions();
