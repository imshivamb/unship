/** Calls from the page to the app's resolver. */
import { invoke, router } from '@forge/bridge';

import type { EvidenceItem, LifeEvent, OriginStory, Retirement, Scan } from '../../src/types';

export interface Overview {
  repositories: string[];
  scan: Scan | null;
  items: EvidenceItem[];
  retirements: Retirement[];
  project: string;
}

export interface RetirementView {
  retirement: Retirement;
  events: LifeEvent[];
  mode: Scan['mode'];
  grace_over: boolean;
}

/** Call a resolver function; its refusals become errors with a message for the person. */
async function call<Result>(name: string, payload: Record<string, unknown> = {}): Promise<Result> {
  const result = (await invoke(name, payload)) as Result & { error?: string };
  if (result && typeof result === 'object' && result.error) {
    throw new Error(result.error);
  }
  return result;
}

export const api = {
  overview: (repository?: string) => call<Overview>('overview', { repository }),
  origin: (repository: string, itemId: string) => call<OriginStory>('origin', { repository, itemId }),
  retirement: (id?: string) => call<RetirementView | null>('retirement', { id }),
  propose: (repository: string, itemId: string) => call<Retirement>('propose', { repository, itemId }),
  approve: (id: string) => call('approve', { id }),
  demoHit: (id: string) => call('demoHit', { id }),
  loadDemo: () => call<{ repository: string }>('loadDemo'),
  connect: (repository: string, token: string) =>
    call<{ url: string; secret: string }>('connect', { repository, token }),
};

export const open = (url: string): void => void router.open(url);
