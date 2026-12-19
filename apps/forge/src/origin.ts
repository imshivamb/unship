/**
 * The origin story of a piece of code: which commit and pull request added it, for which
 * Jira issues, and what was written about them.
 *
 * Git gives the first link (the evidence document carries it). The Teamwork Graph and Jira
 * give the rest. Everything here runs as the signed-in user, so nobody reads an issue or a
 * page through Unship that they could not open themselves.
 */
import api, { route } from '@forge/api';

import { codeRepository } from './demo';
import type { EvidenceItem, OriginIssue, OriginStory } from './types';

const ARTIFACTS = `query unship_originArtifacts($id: ID!) {
  jiraWorkItemDevelopmentArtifacts(id: $id) {
    edges { node {
      __typename
      ... on ExternalPullRequest { id title }
      ... on ExternalRepository { id name }
    } }
  }
}`;

/** Plain text of an Atlassian Document Format value. */
function plain(node: any): string {
  if (!node) {
    return '';
  }
  return (node.text ?? '') + (node.content ?? []).map(plain).join(node.type === 'doc' ? ' ' : '');
}

async function readIssue(key: string): Promise<(OriginIssue & { id: string }) | null> {
  const response = await api
    .asUser()
    .requestJira(
      route`/rest/api/3/issue/${key}?fields=summary,status,issuetype,assignee,created,resolutiondate,parent,description`,
    );
  if (!response.ok) {
    return null; // deleted, or the user may not see it
  }
  const { id, self, fields } = (await response.json()) as { id: string; self: string; fields: any };
  return {
    id,
    key,
    url: `/browse/${key}`,
    summary: fields.summary,
    status: fields.status?.name ?? '',
    type: fields.issuetype?.name ?? '',
    assignee: fields.assignee?.displayName ?? null,
    created: fields.created,
    resolved: fields.resolutiondate ?? null,
    parent: fields.parent ? `${fields.parent.key} ${fields.parent.fields?.summary ?? ''}`.trim() : null,
    description: plain(fields.description).slice(0, 400),
  };
}

/** Pull requests and repositories that the Teamwork Graph links to an issue. */
async function readGraph(cloudId: string, issueId: string): Promise<{ type: string; title: string }[]> {
  try {
    const id = `ari:cloud:jira:${cloudId}:issue/${issueId}`;
    const response = await api.asUser().requestTeamworkGraph(ARTIFACTS, { id });
    const body = (await response.json()) as { data?: any; errors?: unknown };
    if (body.errors) {
      console.warn('teamwork graph', JSON.stringify(body.errors).slice(0, 500));
    }
    const edges = (body.data?.jiraWorkItemDevelopmentArtifacts?.edges ?? []) as { node: any }[];
    return edges
      .map(({ node }) => ({
        type: String(node.__typename).replace(/^External/, ''),
        title: String(node.title ?? node.name ?? ''),
      }))
      .filter((artifact) => artifact.title);
  } catch (error) {
    console.warn('teamwork graph', String(error));
    return [];
  }
}

/** Confluence pages that mention the issue, such as its spec. */
async function readPages(key: string): Promise<{ title: string; url: string }[]> {
  try {
    const cql = `type = page AND text ~ "${key}" AND title !~ "Retired"`;
    const response = await api.asUser().requestConfluence(route`/wiki/rest/api/search?cql=${cql}&limit=3`);
    if (!response.ok) {
      return [];
    }
    const { results = [] } = (await response.json()) as { results?: { title: string; url: string }[] };
    return results.map((page) => ({ title: page.title.replace(/@@@\w+@@@/g, ''), url: `/wiki${page.url}` }));
  } catch {
    return []; // the app is not installed in Confluence
  }
}

/** Tell where `item` came from. `cloudId` is the site the user is on. */
export async function originStory(repository: string, item: EvidenceItem, cloudId: string): Promise<OriginStory> {
  const origin = item.origin ?? null;
  const issues = (await Promise.all((origin?.issues ?? []).slice(0, 3).map(readIssue))).filter((i) => i !== null);
  const graph = (await Promise.all(issues.map((issue) => readGraph(cloudId, issue.id)))).flat();
  const pages = (await Promise.all(issues.map((issue) => readPages(issue.key)))).flat();
  const sources = [
    origin && 'Git history',
    issues.length && 'Jira',
    graph.length && 'Teamwork Graph',
    pages.length && 'Confluence',
  ].filter((source): source is string => Boolean(source));
  return {
    origin,
    pull: origin?.pull_request
      ? { number: origin.pull_request, url: `https://github.com/${codeRepository(repository)}/pull/${origin.pull_request}` }
      : null,
    issues: issues.map(({ id, ...issue }) => issue),
    graph,
    pages,
    sources,
  };
}

/** The story in one or two sentences, for agents and issue text. */
export function tell(story: OriginStory): string {
  const { origin, issues } = story;
  if (!origin) {
    return 'Origin unknown: git does not say which commit introduced this code.';
  }
  const pull = origin.pull_request ? ` in pull request #${origin.pull_request}` : '';
  const reasons = issues.map((issue) => `${issue.key} "${issue.summary}" (${issue.status})`);
  const why = reasons.length ? ` It was built for ${reasons.join(' and ')}.` : '';
  return `Added by ${origin.author} on ${origin.date.slice(0, 10)}${pull}: "${origin.title}".${why}`;
}
