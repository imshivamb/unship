/**
 * Calls from the app to GitHub.
 *
 * The token comes from the encrypted Forge variable `GITHUB_TOKEN`. A background trigger
 * (a tombstone hit) has no signed-in user, so the app cannot act through a person's
 * external account; a GitHub App replaces this token later.
 */
import { fetch } from '@forge/api';

const REPOSITORY = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;

/** Start the `repository_dispatch` workflows of `repository` with `eventType` and `payload`. */
export async function repositoryDispatch(
  repository: string,
  eventType: string,
  payload: Record<string, unknown>,
): Promise<number> {
  const token = process.env.GITHUB_TOKEN;
  if (!token) {
    throw new Error('the GITHUB_TOKEN variable is not set');
  }
  if (!REPOSITORY.test(repository)) {
    throw new Error(`not an owner/name repository: ${repository}`);
  }
  const response = await fetch(`https://api.github.com/repos/${repository}/dispatches`, {
    method: 'POST',
    headers: {
      Accept: 'application/vnd.github+json',
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
      'User-Agent': 'unship-forge',
      'X-GitHub-Api-Version': '2022-11-28',
    },
    body: JSON.stringify({ event_type: eventType, client_payload: payload }),
  });
  if (response.status !== 204) {
    throw new Error(`GitHub refused the dispatch: HTTP ${response.status} ${await response.text()}`);
  }
  return response.status;
}
