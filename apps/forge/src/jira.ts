/** Jira calls: the retirement issue, its comments and its status. The app writes as itself. */
import api, { route } from '@forge/api';

type Node = Record<string, unknown>;

// -- Atlassian Document Format ---------------------------------------------------------------------

/** Text with `code` in backticks and **bold**, as ADF inline nodes. */
function inline(text: string): Node[] {
  return text
    .split(/(`[^`]+`|\*\*[^*]+\*\*)/)
    .filter(Boolean)
    .map((part) => {
      if (part.length > 2 && part.startsWith('`')) {
        return { type: 'text', text: part.slice(1, -1), marks: [{ type: 'code' }] };
      }
      if (part.length > 4 && part.startsWith('**')) {
        return { type: 'text', text: part.slice(2, -2), marks: [{ type: 'strong' }] };
      }
      return { type: 'text', text: part };
    });
}

export const paragraph = (text: string): Node => ({ type: 'paragraph', content: inline(text) });

export const heading = (text: string): Node => ({ type: 'heading', attrs: { level: 3 }, content: inline(text) });

export const bullets = (lines: string[]): Node => ({
  type: 'bulletList',
  content: lines.map((line) => ({ type: 'listItem', content: [paragraph(line)] })),
});

export const link = (text: string, href: string): Node => ({
  type: 'paragraph',
  content: [{ type: 'text', text, marks: [{ type: 'link', attrs: { href } }] }],
});

const doc = (content: Node[]): Node => ({ type: 'doc', version: 1, content });

// -- calls -----------------------------------------------------------------------------------------

async function send(method: string, path: ReturnType<typeof route>, body: unknown): Promise<any> {
  const response = await api.asApp().requestJira(path, {
    method,
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const text = await response.text();
  if (!response.ok) {
    throw new Error(`Jira refused ${method}: HTTP ${response.status} ${text.slice(0, 300)}`);
  }
  return text ? JSON.parse(text) : null;
}

/** Create a task in `project`; returns its key. */
export async function createIssue(project: string, summary: string, content: Node[], labels: string[]): Promise<string> {
  const issue = await send('POST', route`/rest/api/3/issue`, {
    fields: {
      project: { key: project },
      issuetype: { name: 'Task' },
      summary: summary.slice(0, 250),
      description: doc(content),
      labels,
    },
  });
  return issue.key as string;
}

/** Issues in `project` with a label, as summary -> key. */
export async function issuesLabelled(project: string, name: string): Promise<Map<string, string>> {
  const jql = `project = "${project}" AND labels = "${name}" ORDER BY created ASC`;
  const response = await api.asApp().requestJira(route`/rest/api/3/search/jql?jql=${jql}&fields=summary&maxResults=100`);
  const { issues = [] } = (await response.json()) as { issues?: { key: string; fields: { summary: string } }[] };
  return new Map(issues.map((issue) => [issue.fields.summary, issue.key]));
}

/** Comment on an issue. */
export async function comment(issueKey: string, content: Node[]): Promise<void> {
  await send('POST', route`/rest/api/3/issue/${issueKey}/comment`, { body: doc(content) });
}

/** Add a label to an issue. */
export async function label(issueKey: string, name: string): Promise<void> {
  await send('PUT', route`/rest/api/3/issue/${issueKey}`, { update: { labels: [{ add: name }] } });
}

/** Move an issue to the first status of a category, whatever the project calls it. */
export async function moveTo(issueKey: string, category: 'new' | 'indeterminate' | 'done'): Promise<void> {
  const response = await api.asApp().requestJira(route`/rest/api/3/issue/${issueKey}/transitions`);
  const { transitions = [] } = (await response.json()) as {
    transitions?: { id: string; to: { statusCategory: { key: string } } }[];
  };
  const target = transitions.find((transition) => transition.to.statusCategory.key === category);
  if (target) {
    await send('POST', route`/rest/api/3/issue/${issueKey}/transitions`, { transition: { id: target.id } });
  }
}

export type Permission = 'BROWSE_PROJECTS' | 'EDIT_ISSUES' | 'ADMINISTER_PROJECTS';

/** Whether the signed-in user has `permission` in the project. Checked before every action. */
export async function userMay(project: string, permission: Permission): Promise<boolean> {
  const response = await api
    .asUser()
    .requestJira(route`/rest/api/3/mypermissions?projectKey=${project}&permissions=${permission}`);
  if (!response.ok) {
    return false;
  }
  const { permissions } = (await response.json()) as { permissions: Record<string, { havePermission: boolean }> };
  return permissions[permission]?.havePermission ?? false;
}
