/**
 * Everything the app remembers, in Forge SQL: scans, their items, retirements and the events
 * of each retirement. Only evidence is stored, never source code.
 *
 * Forge SQL has no foreign keys, so deletes are explicit. Ids are UUIDs: the database
 * advises against AUTO_INCREMENT.
 */
import { randomUUID } from 'node:crypto';

import { migrationRunner, sql } from '@forge/sql';

import type { Evidence, EvidenceItem, LifeEvent, Retirement, Scan, Status } from './types';

const MIGRATIONS: [string, string][] = [
  [
    'v001_scans',
    `CREATE TABLE IF NOT EXISTS scans (
      repo VARCHAR(190) NOT NULL PRIMARY KEY,
      commit_sha VARCHAR(64),
      generated_at VARCHAR(40) NOT NULL,
      received_at VARCHAR(40) NOT NULL,
      mode VARCHAR(20) NOT NULL,
      status VARCHAR(40) NOT NULL,
      demo BOOLEAN NOT NULL DEFAULT FALSE,
      summary MEDIUMTEXT NOT NULL
    )`,
  ],
  [
    'v002_items',
    `CREATE TABLE IF NOT EXISTS items (
      repo VARCHAR(190) NOT NULL,
      item_id VARCHAR(500) NOT NULL,
      kind VARCHAR(20) NOT NULL,
      symbol VARCHAR(500) NOT NULL,
      verdict VARCHAR(20) NOT NULL,
      body MEDIUMTEXT NOT NULL,
      PRIMARY KEY (repo, item_id)
    )`,
  ],
  [
    'v003_retirements',
    `CREATE TABLE IF NOT EXISTS retirements (
      id VARCHAR(36) NOT NULL PRIMARY KEY,
      repo VARCHAR(190) NOT NULL,
      symbol VARCHAR(500) NOT NULL,
      kind VARCHAR(20) NOT NULL,
      status VARCHAR(20) NOT NULL,
      issue_key VARCHAR(50),
      created_at VARCHAR(40) NOT NULL,
      updated_at VARCHAR(40) NOT NULL,
      body MEDIUMTEXT NOT NULL
    )`,
  ],
  ['v004_retirements_by_issue', 'CREATE INDEX IF NOT EXISTS by_issue ON retirements (issue_key)'],
  [
    'v005_events',
    `CREATE TABLE IF NOT EXISTS events (
      id VARCHAR(36) NOT NULL PRIMARY KEY,
      retirement_id VARCHAR(36) NOT NULL,
      event VARCHAR(30) NOT NULL,
      at VARCHAR(40) NOT NULL,
      body MEDIUMTEXT NOT NULL
    )`,
  ],
  ['v006_events_by_retirement', 'CREATE INDEX IF NOT EXISTS by_retirement ON events (retirement_id, at)'],
];

let ready: Promise<unknown> | undefined;

/** Create or update the tables, once per running function instance. */
function schema(): Promise<unknown> {
  ready ??= MIGRATIONS.reduce((runner, [name, statement]) => runner.enqueue(name, statement), migrationRunner)
    .run()
    .catch((error: unknown) => {
      ready = undefined; // the next request tries again
      throw error;
    });
  return ready;
}

type Value = string | number | boolean | null;

async function query<Row>(text: string, ...values: Value[]): Promise<Row[]> {
  await schema();
  const result = await sql.prepare<Row>(text).bindParams(...values).execute();
  return result.rows as Row[];
}

async function change(text: string, ...values: Value[]): Promise<number> {
  await schema();
  const result = await sql.prepare(text).bindParams(...values).execute();
  return (result.rows as unknown as { affectedRows?: number }).affectedRows ?? 0;
}

const now = (): string => new Date().toISOString();

// -- scans and items -----------------------------------------------------------------------------

/** Replace what is known about one repository with a new evidence document. */
export async function saveScan(repo: string, document: Evidence, demo = false): Promise<void> {
  const { items, ...summary } = document;
  await change('DELETE FROM items WHERE repo = ?', repo);
  for (let start = 0; start < items.length; start += 40) {
    const batch = items.slice(start, start + 40);
    await change(
      `INSERT INTO items (repo, item_id, kind, symbol, verdict, body) VALUES ${batch.map(() => '(?, ?, ?, ?, ?, ?)').join(', ')}`,
      ...batch.flatMap((item) => [repo, item.id, item.kind, item.symbol, item.verdict, JSON.stringify(item)]),
    );
  }
  await change(
    `REPLACE INTO scans (repo, commit_sha, generated_at, received_at, mode, status, demo, summary)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
    repo,
    document.repo.commit,
    document.generated_at,
    now(),
    document.mode,
    document.status,
    demo,
    JSON.stringify(summary),
  );
}

interface ScanRow {
  repo: string;
  received_at: string;
  demo: number | boolean;
  summary: string;
}

const toScan = (row: ScanRow): Scan => ({
  ...(JSON.parse(row.summary) as Omit<Evidence, 'items'>),
  repository: row.repo,
  received_at: row.received_at,
  demo: Boolean(row.demo),
});

/** The latest scan of `repo`, or of the repository scanned last. */
export async function getScan(repo?: string | null): Promise<Scan | undefined> {
  const rows = repo
    ? await query<ScanRow>('SELECT * FROM scans WHERE repo = ?', repo)
    : await query<ScanRow>('SELECT * FROM scans ORDER BY received_at DESC LIMIT 1');
  return rows[0] && toScan(rows[0]);
}

/** Every repository that has sent evidence, last scan first. */
export async function listRepositories(): Promise<string[]> {
  const rows = await query<{ repo: string }>('SELECT repo FROM scans ORDER BY received_at DESC');
  return rows.map((row) => row.repo);
}

const parseItems = (rows: { body: string }[]): EvidenceItem[] =>
  rows.map((row) => JSON.parse(row.body) as EvidenceItem);

/** All items of one repository, in no particular order. */
export async function listItems(repo: string): Promise<EvidenceItem[]> {
  return parseItems(await query('SELECT body FROM items WHERE repo = ?', repo));
}

// -- retirements ---------------------------------------------------------------------------------

type RetirementBody = Omit<Retirement, 'id' | 'repo' | 'symbol' | 'kind' | 'status' | 'issue_key' | 'created_at' | 'updated_at'>;
type RetirementRow = Omit<Retirement, keyof RetirementBody> & { body: string };

const toRetirement = ({ body, ...row }: RetirementRow): Retirement => ({
  ...(JSON.parse(body) as RetirementBody),
  ...row,
});

/** Start tracking one retirement. */
export async function createRetirement(
  values: Pick<Retirement, 'repo' | 'symbol' | 'kind' | 'issue_key'> & Partial<RetirementBody>,
): Promise<Retirement> {
  const { repo, symbol, kind, issue_key, ...body } = values;
  const at = now();
  const id = randomUUID();
  await change(
    `INSERT INTO retirements (id, repo, symbol, kind, status, issue_key, created_at, updated_at, body)
     VALUES (?, ?, ?, ?, 'proposed', ?, ?, ?, ?)`,
    id,
    repo,
    symbol,
    kind,
    issue_key,
    at,
    at,
    JSON.stringify(body),
  );
  return { id, repo, symbol, kind, status: 'proposed', issue_key, created_at: at, updated_at: at, ...body };
}

/** Merge `body` into a retirement's details. */
export async function updateRetirement(retirement: Retirement, body: Partial<RetirementBody>): Promise<Retirement> {
  const { id, repo, symbol, kind, status, issue_key, created_at, updated_at, ...current } = { ...retirement, ...body };
  await change('UPDATE retirements SET body = ?, updated_at = ? WHERE id = ?', JSON.stringify(current), now(), id);
  return { ...retirement, ...body };
}

/**
 * Move a retirement to `to`, only if it still is in one of `from`. The database decides, so
 * two requests at the same moment (two hits, two clicks) cannot both act.
 */
export async function moveRetirement(id: string, from: Status[], to: Status): Promise<boolean> {
  const marks = from.map(() => '?').join(', ');
  return (
    (await change(
      `UPDATE retirements SET status = ?, updated_at = ? WHERE id = ? AND status IN (${marks})`,
      to,
      now(),
      id,
      ...from,
    )) > 0
  );
}

/** One retirement by id. */
export async function getRetirement(id: string): Promise<Retirement | undefined> {
  const rows = await query<RetirementRow>('SELECT * FROM retirements WHERE id = ?', id);
  return rows[0] && toRetirement(rows[0]);
}

/** The newest retirement of an item. */
export async function findRetirement(repo: string, symbol: string): Promise<Retirement | undefined> {
  const rows = await query<RetirementRow>(
    'SELECT * FROM retirements WHERE repo = ? AND symbol = ? ORDER BY created_at DESC LIMIT 1',
    repo,
    symbol,
  );
  return rows[0] && toRetirement(rows[0]);
}

/** The retirement that a Jira issue tracks. */
export async function findRetirementByIssue(issueKey: string): Promise<Retirement | undefined> {
  const rows = await query<RetirementRow>('SELECT * FROM retirements WHERE issue_key = ?', issueKey);
  return rows[0] && toRetirement(rows[0]);
}

/** All retirements of one repository, newest first. */
export async function listRetirements(repo: string): Promise<Retirement[]> {
  const rows = await query<RetirementRow>('SELECT * FROM retirements WHERE repo = ? ORDER BY created_at DESC', repo);
  return rows.map(toRetirement);
}

/** Add one step to a retirement's timeline. */
export async function addEvent(retirementId: string, event: LifeEvent): Promise<void> {
  await change(
    'INSERT INTO events (id, retirement_id, event, at, body) VALUES (?, ?, ?, ?, ?)',
    randomUUID(),
    retirementId,
    event.event,
    event.at,
    JSON.stringify(event),
  );
}

/** A retirement's timeline, oldest first. */
export async function listEvents(retirementId: string): Promise<LifeEvent[]> {
  const rows = await query<{ body: string }>(
    'SELECT body FROM events WHERE retirement_id = ? ORDER BY at',
    retirementId,
  );
  return rows.map((row) => JSON.parse(row.body) as LifeEvent);
}

/** Forget one repository: its scan, items, retirements and events. */
export async function forgetRepository(repo: string): Promise<void> {
  await change('DELETE FROM events WHERE retirement_id IN (SELECT id FROM retirements WHERE repo = ?)', repo);
  for (const table of ['retirements', 'items', 'scans']) {
    await change(`DELETE FROM ${table} WHERE repo = ?`, repo);
  }
}
