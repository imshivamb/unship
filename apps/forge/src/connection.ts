/**
 * The link between one GitHub repository, its CI and a Jira project.
 *
 * Each repository has its own signing secret and its own GitHub token, in Forge's encrypted
 * storage. They are set on the Unship page in Jira and never shown again.
 *
 * The Forge variables `UNSHIP_FORGE_SECRET`, `GITHUB_TOKEN` and `UNSHIP_PROJECT` are a
 * shortcut for the development environment only. Never set them in production: they would
 * apply to every site that installs the app.
 */
import { randomBytes } from 'node:crypto';

import { webTrigger } from '@forge/api';
import { kvs } from '@forge/kvs';

export interface Connection {
  project: string;
  secret: string;
  token?: string;
}

export const REPOSITORY = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;

// Storage keys cannot hold '/', so owner/name becomes owner:name.
const key = (repository: string): string => `connection:${repository.replace('/', ':')}`;

/** How to talk to `repository`, or undefined when it is not connected. */
export async function getConnection(repository: string): Promise<Connection | undefined> {
  const stored = (await kvs.getSecret(key(repository))) as Connection | undefined;
  if (stored) {
    return stored;
  }
  const { UNSHIP_FORGE_SECRET: secret, UNSHIP_PROJECT: project, GITHUB_TOKEN: token } = process.env;
  return secret && project ? { project, secret, token } : undefined;
}

/** Connect a repository; returns what its CI needs. The secret is shown only this once. */
export async function connect(
  repository: string,
  project: string,
  token: string,
): Promise<{ url: string; secret: string }> {
  const secret = randomBytes(32).toString('hex');
  await kvs.setSecret(key(repository), { project, secret, token });
  return { url: await webTrigger.getUrl('scan-intake'), secret };
}
