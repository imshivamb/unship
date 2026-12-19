/** Shapes shared by the backend and the Custom UI. Evidence shapes follow `evidence.v1.json`. */

export type Verdict = 'candidate' | 'escalated' | 'protected' | 'alive';

export interface Origin {
  commit: string;
  author: string;
  date: string;
  title: string;
  pull_request: number | null;
  issues: string[];
}

export interface EvidenceItem {
  id: string;
  kind: 'endpoint' | 'function' | 'flag' | 'dependency' | 'image';
  symbol: string;
  location: { file: string; line: number };
  verdict: Verdict;
  reason: string;
  detail: string;
  evidence: Record<string, unknown>;
  phase?: 'tombstone' | 'remove' | 'hard-delete';
  confidence?: 'high' | 'medium' | 'low';
  includes?: string[];
  test_refs?: string[];
  warnings?: string[];
  caveats?: string[];
  origin?: Origin | null;
}

export interface Evidence {
  schema: 'unship.evidence/v1';
  generated_at: string;
  repo: { name: string | null; commit: string | null };
  mode: 'report-only' | 'supervised' | 'hands-off';
  windows: { observation: string; recency: string; grace: string };
  window: { start: string; end: string };
  status: string;
  problems: string[];
  usage: { requests: number; min_requests: number; routes_with_traffic: number };
  items: EvidenceItem[];
  tombstones: { id: string; item: string; decision: string; detail: string; hits: number }[];
}

export type Scan = Omit<Evidence, 'items'> & { repository: string; received_at: string; demo: boolean };

/**
 * proposed → working → proven → watching → removing → buried, with two exits:
 * restoring → kept when production calls the code, and failed when a step is not proven.
 */
export type Status =
  | 'proposed'
  | 'working'
  | 'proven'
  | 'watching'
  | 'removing'
  | 'restoring'
  | 'kept'
  | 'buried'
  | 'failed';

export interface PullRequest {
  number: number;
  url: string;
}

export interface Receipt {
  lines_added: number;
  lines_removed: number;
  symbols: number;
  routes: string[];
  dependencies: string[];
  files: string[];
  tests: string[];
}

export interface Proof {
  passed: boolean;
  summary: string;
  checks: { command: string; passed: boolean; seconds: number }[];
  differences: number;
  coverage: { replayed?: number; live_routes?: number; live_routes_hit?: number };
  examples: { method: string; route: string; changes: string[] }[];
}

export interface Retirement {
  id: string;
  repo: string;
  symbol: string;
  kind: string;
  status: Status;
  issue_key: string | null;
  created_at: string;
  updated_at: string;
  item?: EvidenceItem;
  window?: { start: string; end: string; requests: number };
  pull?: PullRequest;
  action?: 'tombstone' | 'remove';
  proof?: Proof;
  approval?: Record<string, unknown>;
  tombstone?: string;
  grace_ends?: string;
  receipt?: Receipt;
  reason?: string;
  story?: string;
  page_url?: string;
  demo?: boolean;
}

export interface LifeEvent {
  event: string;
  at: string;
  data: Record<string, any>;
}

export interface OriginIssue {
  key: string;
  url: string;
  summary: string;
  status: string;
  type: string;
  assignee: string | null;
  created: string;
  resolved: string | null;
  parent: string | null;
  description: string;
}

export interface OriginStory {
  origin: Origin | null;
  pull: PullRequest | null;
  issues: OriginIssue[];
  graph: { type: string; title: string }[];
  pages: { title: string; url: string }[];
  sources: string[];
}
