/** The obituary: a Confluence page that says what was retired, why it existed and the proof. */
import api, { route } from '@forge/api';

import type { Retirement } from './types';

const SPACE_NAME = 'Unship';

export function escapeXml(text: string): string {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

const code = (text: string): string => `<code>${escapeXml(text)}</code>`;
const row = (name: string, value: string): string => `<tr><th><p>${name}</p></th><td><p>${value}</p></td></tr>`;
const day = (date: string | undefined): string => (date ? date.slice(0, 10) : 'unknown');

/** The page body in Confluence storage format. It states only what the records hold. */
export function obituaryBody(retirement: Retirement): string {
  const { symbol, item, window, proof, receipt, pull, issue_key: issueKey } = retirement;
  const origin = item?.origin;
  const born = origin
    ? `<p>${code(symbol)} was added on ${day(origin.date)} by ${escapeXml(origin.author)}: &ldquo;${escapeXml(origin.title)}&rdquo;` +
      `${origin.pull_request ? ` (pull request #${origin.pull_request})` : ''}` +
      `${origin.issues.length ? `, for ${origin.issues.map(escapeXml).join(', ')}` : ''}.</p>`
    : '<p>Git does not say where this code came from.</p>';
  const removed = receipt
    ? [
        row('Lines removed', String(receipt.lines_removed)),
        row('Routes closed', receipt.routes.map(code).join('<br/>') || 'none'),
        row('Dependencies dropped', receipt.dependencies.map(code).join('<br/>') || 'none'),
        row('Files deleted', receipt.files.map(code).join('<br/>') || 'none'),
        row('Definitions removed', String(receipt.symbols)),
      ].join('')
    : '';
  const usage = window
    ? `<p>No requests and no calls from ${escapeXml(window.start)} to ${escapeXml(window.end)}, while the application served ${window.requests} recorded requests. The tombstone then received no calls in its grace period.</p>`
    : '';
  const evidence = proof
    ? `<p>${escapeXml(proof.summary.replace(/\*\*/g, ''))}</p><ul>${proof.checks
        .map((check) => `<li><p>${code(check.command)}: ${check.passed ? 'passed' : 'failed'}</p></li>`)
        .join('')}</ul>`
    : '';
  const links = [
    pull ? `<a href="${escapeXml(pull.url)}">Pull request #${pull.number}</a>` : '',
    issueKey ? `Jira issue ${escapeXml(issueKey)}` : '',
  ].filter(Boolean);
  return [
    retirement.demo ? '<p><em>Demo data: a recorded run on the Shelf example repository.</em></p>' : '',
    `<h2>Why it lived</h2>${born}`,
    `<h2>Why it was retired</h2>${usage}`,
    `<h2>Proof that nothing broke</h2>${evidence}`,
    removed ? `<h2>Receipt</h2><table><tbody>${removed}</tbody></table>` : '',
    links.length ? `<p>${links.join(' &middot; ')}</p>` : '',
  ].join('');
}

/** Publish the obituary in the Unship space, or else in the first shared space; returns the page's URL. */
export async function publishObituary(retirement: Retirement): Promise<string> {
  const spaces = await api.asApp().requestConfluence(route`/wiki/api/v2/spaces?limit=250`);
  if (!spaces.ok) {
    throw new Error(`cannot list Confluence spaces: HTTP ${spaces.status}`);
  }
  const { results } = (await spaces.json()) as { results: { id: string; name: string; type: string }[] };
  const space =
    results.find((candidate) => candidate.name === SPACE_NAME) ??
    results.find((candidate) => candidate.type === 'global');
  if (!space) {
    throw new Error('there is no Confluence space for the obituary');
  }
  const response = await api.asApp().requestConfluence(route`/wiki/api/v2/pages`, {
    method: 'POST',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify({
      spaceId: space.id,
      status: 'current',
      title: `Retired: ${retirement.symbol} (${retirement.issue_key ?? retirement.id.slice(0, 8)})`,
      body: { representation: 'storage', value: obituaryBody(retirement) },
    }),
  });
  if (!response.ok) {
    throw new Error(`Confluence refused the page: HTTP ${response.status} ${(await response.text()).slice(0, 200)}`);
  }
  const page = (await response.json()) as { _links: { base?: string; webui: string } };
  return `${page._links.base ?? ''}${page._links.webui}`;
}
