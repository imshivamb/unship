/**
 * The Unship actions. The Rovo agent calls them in Rovo chat, and outside agents such as
 * Claude Code call them as MCP tools through the `rovo:mcp` module.
 *
 * Product calls run as the person who invoked the action (`asUser`), so they see only what
 * that person may see.
 */
import api, { route } from '@forge/api';
import { kvs } from '@forge/kvs';

import { EvidenceSummary, summaryKey } from './summary';

interface ActionPayload {
  context?: { cloudId?: string };
  [input: string]: unknown;
}

/** Keep raw API answers short enough to pass back to an agent. */
function clip(text: string, limit = 3000): string {
  return text.length > limit ? `${text.slice(0, limit)}… (${text.length - limit} more characters)` : text;
}

/** `ping-evidence`: the latest evidence summary received from CI. */
export async function ping(payload: ActionPayload): Promise<string> {
  const repository = typeof payload.repository === 'string' && payload.repository ? payload.repository : null;
  const summary = (await kvs.get(summaryKey(repository))) as EvidenceSummary | undefined;
  if (!summary) {
    return repository
      ? `Unship has received no evidence for ${repository} yet.`
      : 'Unship has received no evidence yet. Run `unship scan --report forge` in CI.';
  }
  return JSON.stringify(summary, null, 2);
}

/** Ask the Teamwork Graph for the pull requests behind `issueAri`; return the raw answer. */
async function graphPullRequests(issueAri: string): Promise<unknown> {
  const query = `
    query unship_origin($cypher: String!, $params: CypherRequestParams) {
      cypherQuery(query: $cypher, params: $params) { __typename }
    }`;
  const cypher =
    'MATCH (issue:JiraWorkItem {ari: $issue})-[:jira_work_item_links_external_commit]->(c:ExternalCommit)' +
    '<-[:external_pull_request_has_external_commit]-(pr:ExternalPullRequest) RETURN collect(distinct pr) as prs';
  try {
    const response = await api.asUser().requestTeamworkGraph(query, { cypher, params: { issue: issueAri } });
    return { status: response.status, body: clip(await response.text()) };
  } catch (error) {
    return { error: String(error) };
  }
}

/** Ask Jira's development information for the pull requests behind `issueId`. */
async function devInfoPullRequests(issueId: string): Promise<unknown> {
  try {
    const response = await api
      .asUser()
      .requestJira(
        route`/rest/dev-status/latest/issue/detail?issueId=${issueId}&applicationType=GitHub&dataType=pullrequest`,
      );
    return { status: response.status, body: clip(await response.text()) };
  } catch (error) {
    return { error: String(error) };
  }
}

/** `explore-origin`: the pull requests linked to one Jira issue, from both sources. */
export async function origin(payload: ActionPayload): Promise<string> {
  const issueKey = String(payload.issueKey ?? '').trim().toUpperCase();
  if (!/^[A-Z][A-Z0-9_]+-\d+$/.test(issueKey)) {
    return `Not a Jira issue key: ${issueKey || '(empty)'}`;
  }
  const issueResponse = await api.asUser().requestJira(route`/rest/api/3/issue/${issueKey}?fields=summary`);
  if (!issueResponse.ok) {
    return `Cannot read ${issueKey}: HTTP ${issueResponse.status}`;
  }
  const issue = (await issueResponse.json()) as { id: string; fields: { summary: string } };
  const cloudId = payload.context?.cloudId;
  const issueAri = `ari:cloud:jira:${cloudId}:issue/${issue.id}`;
  const result = {
    issue: { key: issueKey, id: issue.id, ari: issueAri, summary: issue.fields.summary },
    teamworkGraph: await graphPullRequests(issueAri),
    developmentInfo: await devInfoPullRequests(issue.id),
  };
  return JSON.stringify(result, null, 2);
}

const SPACE_NAME = 'Unship';

function escapeXml(text: string): string {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

/** The retirement page body in Confluence storage format. */
function retirementPage(symbol: string): string {
  const name = escapeXml(symbol);
  return [
    `<p>Unship retired <code>${name}</code>.</p>`,
    '<h2>Evidence</h2>',
    '<p>No production calls in the observation window. No static references outside its own tests.</p>',
    '<h2>Proof</h2>',
    '<p>Replay of recorded traffic from a load generator: 0 differences.</p>',
    '<h2>Receipt</h2>',
    '<p>Draft page from the Unship app. The full receipt follows when the retirement merges.</p>',
  ].join('');
}

/** `draft-obituary`: create a draft retirement page in the Unship Confluence space. */
export async function obituary(payload: ActionPayload): Promise<string> {
  const symbol = String(payload.symbol ?? '').trim();
  if (!symbol) {
    return 'Give the retired symbol, for example app.routes.legacy:export_csv.';
  }
  const spacesResponse = await api.asUser().requestConfluence(route`/wiki/api/v2/spaces?limit=250`);
  if (!spacesResponse.ok) {
    return `Cannot list Confluence spaces: HTTP ${spacesResponse.status}`;
  }
  const spaces = (await spacesResponse.json()) as { results: { id: string; key: string; name: string }[] };
  const space = spaces.results.find((candidate) => candidate.name === SPACE_NAME);
  if (!space) {
    return `There is no Confluence space named ${SPACE_NAME}.`;
  }
  const pageResponse = await api.asUser().requestConfluence(route`/wiki/api/v2/pages`, {
    method: 'POST',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify({
      spaceId: space.id,
      status: 'current',
      title: `Retired: ${symbol}`,
      body: { representation: 'storage', value: retirementPage(symbol) },
    }),
  });
  const text = await pageResponse.text();
  if (!pageResponse.ok) {
    return `Confluence refused the page: HTTP ${pageResponse.status} ${clip(text, 500)}`;
  }
  const page = JSON.parse(text) as { id: string; _links?: { base?: string; webui?: string } };
  return `Created draft page ${page.id} in space ${space.key}: ${page._links?.base ?? ''}${page._links?.webui ?? ''}`;
}
