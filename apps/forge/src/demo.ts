/**
 * Demo data: a real scan of the Shelf example repository and the real lifecycle events of its
 * retirements, recorded once. It lets anyone try the whole flow without connecting a GitHub
 * repository. Nothing is invented: `demo/record.py` produced the file by running the CLI.
 * Everything made from it is labelled as demo data.
 */
import data from './demo-data.json';

import { connect } from './connection';
import * as db from './db';
import * as jira from './jira';
import type { Evidence, LifeEvent, Retirement } from './types';

export const DEMO_REPOSITORY = 'demo/shelf';
const SOURCE_REPOSITORY = 'imshivamb/shelf';

const FEATURE_LABEL = 'shelf-feature';

type Phase = 'tombstone' | 'remove' | 'restore';
type Receive = (repository: string, symbol: string, event: LifeEvent) => Promise<void>;

const recorded = data as unknown as {
  evidence: Evidence;
  runs: Record<Phase, Record<string, LifeEvent[]>>;
};

/** The features behind the candidates, as Jira issues, in the order they were built. */
const FEATURES: [summary: string, description: string][] = [
  [
    'Import reading lists from Pocket',
    'Pocket users ask how to move to Shelf. Let them upload the HTML file that Pocket exports, keep their tags, and skip links they already saved.',
  ],
  [
    'Export a collection to Excel',
    'A pilot customer reviews reading lists in Excel. Offer an .xlsx download next to the CSV export.',
  ],
  [
    'Preview the weekly digest email',
    'We want to review the layout of the weekly digest before we send it. Show the signed-in user their digest as a page.',
  ],
  [
    'Show a year in review',
    'For the December campaign: one page with what a user saved and read in a calendar year, and their top tags.',
  ],
];

export const isDemo = (retirement: Pick<Retirement, 'demo'>): boolean => Boolean(retirement.demo);

/** The GitHub repository that holds the code of `repository`. */
export const codeRepository = (repository: string): string =>
  repository === DEMO_REPOSITORY ? SOURCE_REPOSITORY : repository;

/** Load the demo scan into `project`, with the Jira issues its origin stories refer to. */
export async function loadDemo(project: string): Promise<void> {
  await db.forgetRepository(DEMO_REPOSITORY);
  await connect(DEMO_REPOSITORY, project, '');
  const existing = await jira.issuesLabelled(project, FEATURE_LABEL);
  const keys = new Map<string, string>();
  for (const [index, [summary, description]] of FEATURES.entries()) {
    let key = existing.get(summary); // loading the demo again adds no duplicates
    if (!key) {
      key = await jira.createIssue(project, summary, [jira.paragraph(description)], [FEATURE_LABEL]);
      await jira.moveTo(key, 'done');
    }
    keys.set(`SHELF-${index + 1}`, key);
  }
  const evidence = structuredClone(recorded.evidence);
  for (const { origin } of evidence.items) {
    if (origin) {
      origin.issues = origin.issues.map((issue) => keys.get(issue) ?? issue);
      origin.title = origin.title.replace(/SHELF-\d+/g, (issue) => keys.get(issue) ?? issue);
    }
  }
  await db.saveScan(DEMO_REPOSITORY, evidence, true);
}

/** Play the recorded events of one step, as if CI sent them now. */
export async function playRecorded(retirement: Retirement, phase: Phase, receive: Receive): Promise<void> {
  const events = recorded.runs[phase][retirement.symbol];
  if (!events) {
    throw new Error(`The recorded run does not cover ${retirement.symbol}. Try an endpoint.`);
  }
  for (const event of events) {
    await receive(retirement.repo, retirement.symbol, { ...event, at: new Date().toISOString() });
  }
}

/** The recorded production call to a tombstone. */
export function recordedHit(retirement: Retirement): LifeEvent {
  const at = new Date().toISOString();
  return { event: 'tombstone_hit', at, data: { id: retirement.tombstone, hits: 1, first: at, last: at } };
}
