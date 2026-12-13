/** The short form of an evidence document that the app keeps per repository. */
export interface EvidenceSummary {
  repository: string | null;
  commit: string | null;
  generatedAt: string | null;
  receivedAt: string;
  mode: string | null;
  status: unknown;
  verdicts: Record<string, number>;
  tombstones: number;
}

/** Storage key of the latest summary for `repository`, or of the latest one overall. */
export function summaryKey(repository: string | null): string {
  // Storage keys cannot hold '/', so owner/name becomes owner:name.
  return repository ? `evidence-summary:${repository.replace('/', ':')}` : 'evidence-summary:latest';
}
