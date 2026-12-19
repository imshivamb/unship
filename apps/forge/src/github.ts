/** Calls from the app to GitHub, with the token of one connected repository. */
import { fetch } from '@forge/api';

import { getConnection } from './connection';

async function call(repository: string, token: string, path: string, body?: unknown): Promise<Response> {
  return (await fetch(`https://api.github.com/repos/${repository}${path}`, {
    method: body ? 'POST' : 'GET',
    headers: {
      Accept: 'application/vnd.github+json',
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
      'User-Agent': 'unship-forge',
      'X-GitHub-Api-Version': '2022-11-28',
    },
    ...(body ? { body: JSON.stringify(body) } : {}),
  })) as unknown as Response;
}

/** Check that `token` can write to `repository`; returns a problem, or null when it can. */
export async function checkToken(repository: string, token: string): Promise<string | null> {
  const response = await call(repository, token, '');
  if (!response.ok) {
    return `GitHub answered HTTP ${response.status} for ${repository}. Check the name and the token.`;
  }
  const { permissions } = (await response.json()) as { permissions?: { push?: boolean } };
  return permissions?.push ? null : `The token cannot write to ${repository}. Give it Contents: read and write.`;
}

/** Start the repository's Unship workflow. The change itself runs in the repository's CI. */
export async function dispatch(
  repository: string,
  type: 'unship-retire' | 'unship-merge' | 'unship-restore',
  payload: Record<string, unknown>,
): Promise<void> {
  const token = (await getConnection(repository))?.token;
  if (!token) {
    throw new Error(`${repository} has no GitHub token. Connect it on the Unship page.`);
  }
  const response = await call(repository, token, '/dispatches', { event_type: type, client_payload: payload });
  if (response.status !== 204) {
    throw new Error(`GitHub refused to start the workflow: HTTP ${response.status}`);
  }
}
