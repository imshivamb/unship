/** Parts that the project page and the issue panel share. */
import { useCallback, useEffect, useState, type ReactNode } from 'react';

import type { LifeEvent, OriginStory, Proof, Receipt, Retirement, Status } from '../../src/types';
import { api, open, type RetirementView } from './bridge';

const BUSY: Status[] = ['working', 'removing', 'restoring'];
const POLL_MS = 4000;

export const when = (iso: string): string =>
  new Date(iso).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
export const day = (iso: string): string =>
  new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });

export function Link({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a
      href={href}
      onClick={(event) => {
        event.preventDefault();
        open(href);
      }}
    >
      {children}
    </a>
  );
}

/** A button that shows its own progress and its own error. */
export function Action({
  run,
  children,
  kind = 'primary',
}: {
  run: () => Promise<unknown>;
  children: ReactNode;
  kind?: 'primary' | 'plain';
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  return (
    <span className="action">
      <button
        className={`button ${kind}`}
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          setError('');
          try {
            await run();
          } catch (problem) {
            setError(problem instanceof Error ? problem.message : String(problem));
          } finally {
            setBusy(false);
          }
        }}
      >
        {busy ? 'Working…' : children}
      </button>
      {error && (
        <span className="error" role="alert">
          {error}
        </span>
      )}
    </span>
  );
}

const STATUS: Record<Status, { label: string; tone: string }> = {
  proposed: { label: 'Needs approval', tone: 'info' },
  working: { label: 'Proving', tone: 'busy' },
  proven: { label: 'Proven, ready to merge', tone: 'info' },
  watching: { label: 'Tombstone, watching', tone: 'watch' },
  removing: { label: 'Deleting', tone: 'busy' },
  restoring: { label: 'Restoring', tone: 'busy' },
  kept: { label: 'Restored and kept', tone: 'kept' },
  buried: { label: 'Retired', tone: 'done' },
  failed: { label: 'Stopped, nothing merged', tone: 'stop' },
};

export const Badge = ({ status }: { status: Status }) => (
  <span className={`badge ${STATUS[status].tone}`}>{STATUS[status].label}</span>
);

const STEPS = ['Proposed', 'Proven', 'Tombstone', 'Retired'];
const REACHED: Record<Status, number> = {
  proposed: 0,
  working: 0,
  proven: 1,
  watching: 2,
  removing: 2,
  restoring: 2,
  kept: 2,
  buried: 3,
  failed: 0,
};

/** Where a retirement is in its life. */
export function Track({ retirement }: { retirement: Retirement }) {
  const { status } = retirement;
  const reached = status === 'failed' && retirement.tombstone ? 2 : REACHED[status];
  const steps = status === 'kept' || status === 'restoring' ? [...STEPS.slice(0, 3), 'Restored'] : STEPS;
  const last = status === 'kept' ? 3 : reached;
  return (
    <ol className={`track ${status}`} aria-label={`Status: ${STATUS[status].label}`}>
      {steps.map((step, index) => (
        <li key={step} className={index <= last ? 'reached' : index === last + 1 && BUSY.includes(status) ? 'next' : ''}>
          {step}
        </li>
      ))}
    </ol>
  );
}

function ProofView({ proof }: { proof: Proof }) {
  const { coverage } = proof;
  return (
    <section>
      <h3>Proof</h3>
      <div className={`proof ${proof.passed ? 'passed' : 'failed'}`}>
        {(proof.passed || proof.differences > 0) && <strong>{proof.differences}</strong>}
        <div>
          <p>
            {proof.passed || proof.differences > 0
              ? `behaviour ${proof.differences === 1 ? 'difference' : 'differences'} between the old and the new version`
              : 'A check failed, so the change is not proven'}
          </p>
          {coverage.replayed !== undefined && (
            <p className="quiet">
              {coverage.replayed.toLocaleString()} recorded requests replayed against both, on{' '}
              {coverage.live_routes_hit} of {coverage.live_routes} live routes
            </p>
          )}
        </div>
      </div>
      <ul className="checks">
        {proof.checks.map((check) => (
          <li key={check.command} className={check.passed ? 'passed' : 'failed'}>
            <code>{check.command}</code> {check.passed ? 'passed' : 'failed'} in {check.seconds}s
          </li>
        ))}
        {proof.examples.map((example, index) => (
          <li key={index} className="failed">
            <code>
              {example.method} {example.route}
            </code>{' '}
            {example.changes[0]}
          </li>
        ))}
      </ul>
    </section>
  );
}

function ReceiptView({ receipt }: { receipt: Receipt }) {
  const rows: [string, string[]][] = [
    ['Routes closed', receipt.routes],
    ['Dependencies dropped', receipt.dependencies],
    ['Files deleted', receipt.files],
  ];
  return (
    <section>
      <h3>Receipt</h3>
      <dl className="facts">
        <dt>Lines removed</dt>
        <dd>{receipt.lines_removed}</dd>
        {rows
          .filter(([, values]) => values.length)
          .map(([name, values]) => (
            <div key={name} className="pair">
              <dt>{name}</dt>
              <dd>
                {values.map((value) => (
                  <code key={value}>{value}</code>
                ))}
              </dd>
            </div>
          ))}
      </dl>
    </section>
  );
}

const SAID: Record<string, (data: LifeEvent['data']) => string> = {
  proposed: () => 'Proposed for retirement',
  approved: ({ step }) => (step === 'unship-merge' ? 'Merge approved by a person' : 'Approved by a person'),
  started: () => 'CI started: scan, change, prove',
  pull_request: ({ action }) => `Pull request opened to ${action} the code`,
  proof: ({ passed }) => (passed ? 'Proven: checks and replay passed' : 'Not proven'),
  merged: ({ action }) => (action === 'tombstone' ? 'Merged: the code is now a tombstone' : 'Merged: the code is deleted'),
  tombstone_hit: () => 'Production called the tombstone',
  resurrected: () => 'Restored and marked “keep”',
  failed: ({ reason }) => `Stopped: ${reason}`,
};

function Timeline({ events }: { events: LifeEvent[] }) {
  return (
    <section>
      <h3>History</h3>
      <ol className="timeline">
        {events.map((event, index) => (
          <li key={index} className={event.event}>
            <time>{when(event.at)}</time>
            <span>{(SAID[event.event] ?? (() => event.event))(event.data)}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}

/** Says what happens now and offers the one next step, if a person has to take it. */
function NextStep({ view, refresh }: { view: RetirementView; refresh: () => Promise<void> }) {
  const { retirement, mode, grace_over: graceOver } = view;
  const act = (run: () => Promise<unknown>) => async () => {
    await run();
    await refresh();
  };
  const approve = act(() => api.approve(retirement.id));
  switch (retirement.status) {
    case 'proposed':
      return (
        <div className="step">
          <p>
            Unship replaces the code with a tombstone that still works and reports every call. It{' '}
            {mode === 'supervised' ? 'asks you again before it merges' : 'merges only if the tests and the replay pass'}.
          </p>
          <Action run={approve}>Approve retirement</Action>
        </div>
      );
    case 'proven':
      return (
        <div className="step">
          <p>The change is proven. This repository is supervised, so a person decides about the merge.</p>
          <Action run={approve}>Merge</Action>
        </div>
      );
    case 'watching':
      return (
        <div className="step">
          <p>
            The code still works. One production call restores it.{' '}
            {graceOver
              ? 'The grace period passed with no calls, so it can go for good.'
              : 'After the grace period with no calls, you can delete it for good.'}
          </p>
          <div className="buttons">
            {graceOver && <Action run={approve}>Delete for good</Action>}
            {retirement.demo && (
              <Action kind="plain" run={act(() => api.demoHit(retirement.id))}>
                Simulate a production call
              </Action>
            )}
          </div>
        </div>
      );
    case 'failed':
      return (
        <div className="step stop">
          <p>
            {(retirement.reason ?? 'The change was not proven').replace(/\.?$/, '.')} Nothing was merged. Fix the cause, then try again, or
            close the issue to keep the code.
          </p>
          <Action kind="plain" run={approve}>
            Try again
          </Action>
        </div>
      );
    case 'kept':
      return (
        <div className="step">
          <p>Production called this code, so Unship restored it and will never propose it again.</p>
        </div>
      );
    case 'buried':
      return (
        <div className="step">
          <p>The code is deleted.</p>
          {retirement.page_url && (
            <Link href={retirement.page_url}>Read its obituary in Confluence</Link>
          )}
        </div>
      );
    default:
      return (
        <div className="step busy">
          <p>Your CI is working. This page updates by itself.</p>
        </div>
      );
  }
}

/** Everything about one retirement. Without an id, the one of the surrounding Jira issue. */
export function RetirementDetail({ id, onChange }: { id?: string; onChange?: () => void }) {
  const [view, setView] = useState<RetirementView | null>();
  const [error, setError] = useState('');

  const refresh = useCallback(async () => {
    try {
      setView(await api.retirement(id));
      setError('');
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : String(problem));
    }
  }, [id]);

  useEffect(() => {
    setView(undefined);
    void refresh();
  }, [refresh]);

  const status = view?.retirement.status;
  useEffect(() => {
    onChange?.();
    if (!status || !BUSY.includes(status)) {
      return undefined;
    }
    const timer = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(timer);
    // onChange only reports a new status; it must not restart the timer.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status, refresh]);

  if (error) {
    return <p className="error">{error}</p>;
  }
  if (view === undefined) {
    return <p className="quiet">Loading…</p>;
  }
  if (view === null) {
    return <p className="quiet">Unship does not track this issue. Propose a retirement on the Unship page.</p>;
  }
  const { retirement, events } = view;
  return (
    <div className="detail">
      <header>
        <code className="symbol">{retirement.symbol}</code>
        <Badge status={retirement.status} />
        {retirement.demo && <span className="badge plain">Demo data, recorded run</span>}
      </header>
      <Track retirement={retirement} />
      <NextStep view={view} refresh={refresh} />
      {retirement.proof && <ProofView proof={retirement.proof} />}
      {retirement.status === 'buried' && retirement.receipt && <ReceiptView receipt={retirement.receipt} />}
      <p className="links">
        {retirement.issue_key && id && <Link href={`/browse/${retirement.issue_key}`}>{retirement.issue_key}</Link>}
        {retirement.pull && <Link href={retirement.pull.url}>Pull request #{retirement.pull.number}</Link>}
      </p>
      <Timeline events={events} />
    </div>
  );
}

/** Why the code exists. */
export function Origin({ repository, itemId }: { repository: string; itemId: string }) {
  const [story, setStory] = useState<OriginStory>();
  const [error, setError] = useState('');
  useEffect(() => {
    let current = true;
    setStory(undefined);
    setError('');
    api.origin(repository, itemId).then(
      (result) => current && setStory(result),
      (problem: Error) => current && setError(problem.message),
    );
    return () => {
      current = false;
    };
  }, [repository, itemId]);

  if (error) {
    return <p className="error">{error}</p>;
  }
  if (!story) {
    return <p className="quiet">Looking through git, Jira and the Teamwork Graph…</p>;
  }
  const { origin, pull, issues, graph, pages, sources } = story;
  if (!origin) {
    return <p className="quiet">Origin unknown. Git does not say which commit introduced this code.</p>;
  }
  return (
    <div className="origin">
      <p>
        Added by {origin.author} on {day(origin.date)}
        {pull && (
          <>
            {' '}
            in <Link href={pull.url}>pull request #{pull.number}</Link>
          </>
        )}
        {!issues.length && <>: “{origin.title}”</>}
      </p>
      {issues.map((issue) => (
        <blockquote key={issue.key}>
          <p>
            <Link href={issue.url}>{issue.key}</Link> {issue.summary}
          </p>
          {issue.description && <p>{issue.description}</p>}
          <p className="quiet">
            {issue.type}, {issue.status.toLowerCase()}. {issue.assignee ? `Assigned to ${issue.assignee}.` : 'No owner today.'}
            {issue.parent && ` Part of ${issue.parent}.`}
          </p>
        </blockquote>
      ))}
      {pages.length > 0 && (
        <p>
          Written about in{' '}
          {pages.map((page, index) => (
            <span key={page.url}>
              {index > 0 && ', '}
              <Link href={page.url}>{page.title}</Link>
            </span>
          ))}
        </p>
      )}
      {graph.length > 0 && <p className="quiet">Linked development work: {graph.map((g) => g.title).join(', ')}</p>}
      <p className="quiet">Sources: {sources.join(', ')}</p>
    </div>
  );
}
