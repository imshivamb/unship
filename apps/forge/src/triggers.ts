/** Moving a retirement issue to In Progress approves it, like the button in the panel. */
import * as db from './db';
import { comment, paragraph } from './jira';
import { approve, Refusal } from './lifecycle';

interface IssueUpdated {
  atlassianId?: string;
  issue: { key: string; fields: { status?: { statusCategory?: { key?: string } } } };
  changelog?: { items?: { field: string }[] };
}

export async function issueUpdated(event: IssueUpdated): Promise<void> {
  const moved = event.changelog?.items?.some((item) => item.field === 'status');
  if (!moved || event.issue.fields.status?.statusCategory?.key !== 'indeterminate') {
    return;
  }
  const retirement = await db.findRetirementByIssue(event.issue.key);
  if (retirement?.status !== 'proposed') {
    return;
  }
  try {
    await approve(retirement, event.atlassianId ?? 'unknown');
  } catch (error) {
    if (!(error instanceof Refusal)) {
      throw error;
    }
    await comment(event.issue.key, [paragraph(`Unship cannot start: ${error.message}`)]);
  }
}
