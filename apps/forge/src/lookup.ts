/** Answers "what does Unship know about this code?" from the stored evidence. */
import type { EvidenceItem, Scan } from './types';

/** The items that `target` names: a symbol, a function name, a route path, a file or words. */
export function match(items: EvidenceItem[], target: string): EvidenceItem[] {
  const wanted = target.trim().replace(/^\.?\//, (start) => (start === '/' ? '/' : ''));
  const exact = items.filter((item) => item.symbol === wanted || item.id === wanted);
  if (exact.length) {
    return exact;
  }
  const covering = items.filter((item) =>
    [item.symbol, ...(item.includes ?? [])].some(
      (name) => name === wanted || (name.endsWith(':*') && wanted.startsWith(name.slice(0, -1))),
    ),
  );
  if (covering.length) {
    return covering;
  }
  const bare = wanted.replace(/\(\)$/, '');
  const named = items.filter((item) => {
    const handler = String(item.evidence.handler ?? '');
    return (
      item.location.file === wanted ||
      item.symbol.split(' ')[1] === wanted || // "/imports/pocket"
      item.symbol.split(':')[1] === bare || // "import_pocket"
      handler.split(':')[1] === bare
    );
  });
  if (named.length || bare.length < 4) {
    return named;
  }
  const words = bare.toLowerCase().split(/[\s_-]+/); // "pocket import"
  return items.filter((item) => {
    const text = [item.symbol, item.origin?.title ?? '', ...(item.includes ?? [])].join(' ').toLowerCase();
    return words.every((word) => text.includes(word));
  });
}

export interface Safety {
  symbol: string;
  verdict: 'dead' | 'alive' | 'protected' | 'unsure';
  safe: boolean;
  why: string;
  location: string;
  next: string;
}

/** Whether one item is safe to delete, in words an agent can act on. */
export function safety(scan: Scan, item: EvidenceItem): Safety {
  const location = `${item.location.file}:${item.location.line}`;
  const base = { symbol: item.symbol, location };
  const window = `${scan.window.start} to ${scan.window.end}, ${scan.usage.requests} recorded requests`;
  switch (item.verdict) {
    case 'candidate': {
      const users = (item.evidence.used_only_by ?? []) as string[];
      if (users.length) {
        return {
          ...base,
          verdict: 'dead',
          safe: false,
          why: `Only unused code imports it (${users.join(', ')}).`,
          next: 'Retire that code first; this goes with it.',
        };
      }
      return {
        ...base,
        verdict: 'dead',
        safe: true,
        why: `No usage (${window}) and no live reference. ${(item.warnings ?? []).join(' ')}`.trim(),
        next: 'Do not delete it by hand. Call propose_retirement, so it is tombstoned, proven and reversible.',
      };
    }
    case 'alive':
      return { ...base, verdict: 'alive', safe: false, why: item.detail, next: 'Keep it.' };
    case 'protected':
      return {
        ...base,
        verdict: 'protected',
        safe: false,
        why: `${item.reason}: ${item.detail}`,
        next: 'Keep it. The policy protects it, even without usage.',
      };
    default:
      return { ...base, verdict: 'unsure', safe: false, why: item.detail, next: 'Ask a person to decide.' };
  }
}
