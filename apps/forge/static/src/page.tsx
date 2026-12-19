/** The project page: what production uses, what it does not, and what is being retired. */
import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react';

import type { EvidenceItem, Retirement, Scan, Verdict } from '../../src/types';
import { api, type Overview } from './bridge';
import { mount } from './mount';
import { Action, Badge, Origin, RetirementDetail, when } from './parts';

const VERDICTS: [Verdict, string][] = [
  ['alive', 'In use'],
  ['protected', 'Protected'],
  ['escalated', 'Unsure'],
  ['candidate', 'Unused'],
];

const KIND: Record<EvidenceItem['kind'], string> = {
  endpoint: 'Route',
  function: 'Function',
  flag: 'Flag',
  dependency: 'Dependency',
  image: 'Image',
};

/** The whole codebase as one bar, so the unused share is visible at once. */
function Census({ items, verdict, choose }: { items: EvidenceItem[]; verdict: Verdict; choose: (v: Verdict) => void }) {
  const counts = new Map<Verdict, number>();
  items.forEach((item) => counts.set(item.verdict, (counts.get(item.verdict) ?? 0) + 1));
  return (
    <div className="census" role="tablist" aria-label="Code by verdict">
      {VERDICTS.map(([name, label]) => {
        const count = counts.get(name) ?? 0;
        return (
          <button
            key={name}
            role="tab"
            aria-selected={verdict === name}
            className={name}
            style={{ flexGrow: Math.max(count, items.length * 0.09) }}
            onClick={() => choose(name)}
          >
            <strong>{count}</strong> {label}
          </button>
        );
      })}
    </div>
  );
}

/** The observation window in words. Demo windows last seconds, production windows weeks. */
function span({ start, end }: Scan['window']): string {
  const days = (Date.parse(end) - Date.parse(start)) / 86_400_000;
  if (days >= 1) {
    return `in ${Math.round(days)} ${Math.round(days) === 1 ? 'day' : 'days'}, up to ${when(end)}`;
  }
  const time = (iso: string) => new Date(iso).toLocaleTimeString();
  return `in the recorded window (${time(start)} to ${time(end)})`;
}

function Why({ item, scan }: { item: EvidenceItem; scan: Scan }) {
  if (item.verdict !== 'candidate') {
    return <p>{item.detail || item.reason}</p>;
  }
  const users = item.evidence.used_only_by as string[] | undefined;
  return (
    <ul className="plain">
      <li>
        No requests and no calls {span(scan.window)}, while {scan.usage.requests.toLocaleString()} recorded requests
        reached {scan.usage.routes_with_traffic} other routes
      </li>
      <li>No live code, config, scheduled job or open issue refers to it</li>
      {Boolean(users?.length) && <li>Only unused code imports it: {users!.join(', ')}. It goes when that goes.</li>}
      {Boolean(item.includes?.length) && (
        <li>
          Goes with it:{' '}
          {item.includes!.map((name) => (
            <code key={name}>{name}</code>
          ))}
        </li>
      )}
      {item.warnings?.map((warning) => <li key={warning}>{warning}</li>)}
      {item.caveats?.map((caveat) => <li key={caveat}>Note: {caveat}</li>)}
    </ul>
  );
}

function ItemDetail({ item, scan, onPropose }: { item: EvidenceItem; scan: Scan; onPropose: (r: Retirement) => void }) {
  const blocked = Boolean((item.evidence.used_only_by as string[] | undefined)?.length);
  return (
    <div className="detail">
      <header>
        <code className="symbol">{item.symbol}</code>
        {item.confidence && <span className="badge plain">{item.confidence} confidence</span>}
      </header>
      <p className="quiet">
        {KIND[item.kind]} in {item.location.file}:{item.location.line}
      </p>
      <section>
        <h3>{item.verdict === 'candidate' ? 'Why it can go' : 'Why it stays'}</h3>
        <Why item={item} scan={scan} />
      </section>
      {item.verdict === 'candidate' && (
        <>
          <section>
            <h3>Why it exists</h3>
            <Origin repository={scan.repository} itemId={item.id} />
          </section>
          {!blocked && (
            <div className="step">
              <p>This opens a Jira issue with the evidence. Nothing changes until a person approves it.</p>
              <Action run={async () => onPropose(await api.propose(scan.repository, item.id))}>Propose retirement</Action>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function Connect({ done }: { done: () => void }) {
  const [repository, setRepository] = useState('');
  const [token, setToken] = useState('');
  const [result, setResult] = useState<{ url: string; secret: string }>();
  const [error, setError] = useState('');
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    try {
      setResult(await api.connect(repository, token));
      setToken('');
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : String(problem));
    }
  };
  if (result) {
    return (
      <section className="connect">
        <h2>Add two secrets to {repository}</h2>
        <p>
          In GitHub, open Settings, then Secrets and variables, then Actions. Copy the values now: Unship does not show the
          secret again.
        </p>
        <dl className="facts">
          <dt>UNSHIP_FORGE_URL</dt>
          <dd>
            <code>{result.url}</code>
          </dd>
          <dt>UNSHIP_FORGE_SECRET</dt>
          <dd>
            <code>{result.secret}</code>
          </dd>
        </dl>
        <p>Then run the unship-scan workflow. Its results appear here.</p>
        <button className="button primary" onClick={done}>
          Done
        </button>
      </section>
    );
  }
  return (
    <form className="connect" onSubmit={submit}>
      <h2>Connect a repository</h2>
      <p>Your code stays in your own CI. Unship receives evidence only, never source files.</p>
      <label>
        GitHub repository
        <input value={repository} onChange={(e) => setRepository(e.target.value)} placeholder="owner/name" required />
      </label>
      <label>
        Fine-grained token for this repository, with Contents: read and write
        <input type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} required />
      </label>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="buttons">
        <button className="button primary">Connect</button>
        <button type="button" className="button plain" onClick={done}>
          Cancel
        </button>
      </div>
    </form>
  );
}

type Selection = { item: string } | { retirement: string } | null;

function Page() {
  const [data, setData] = useState<Overview>();
  const [error, setError] = useState('');
  const [repository, setRepository] = useState<string>();
  const [verdict, setVerdict] = useState<Verdict>('candidate');
  const [selection, setSelection] = useState<Selection>(null);
  const [connecting, setConnecting] = useState(false);

  const load = useCallback(async () => {
    try {
      setData(await api.overview(repository));
      setError('');
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : String(problem));
    }
  }, [repository]);
  useEffect(() => void load(), [load]);

  const items = useMemo(() => {
    const tracked = new Set(data?.retirements.map((retirement) => retirement.symbol));
    return (data?.items ?? []).filter((item) => !tracked.has(item.symbol));
  }, [data]);

  if (error) {
    return <p className="error">{error}</p>;
  }
  if (!data) {
    return <p className="quiet">Loading…</p>;
  }
  if (connecting) {
    return (
      <Connect
        done={() => {
          setConnecting(false);
          void load();
        }}
      />
    );
  }
  const demo = async () => {
    const { repository: loaded } = await api.loadDemo();
    setSelection(null);
    setRepository(loaded);
    setData(await api.overview(loaded));
  };
  const { scan, retirements, repositories } = data;
  if (!scan) {
    return (
      <section className="empty">
        <h2>Find the code that production no longer uses</h2>
        <p>
          Unship watches what your application really runs, proves which code is dead, and retires it step by step. Every
          step can be undone.
        </p>
        <div className="buttons">
          <Action run={demo}>Load demo data</Action>
          <button className="button plain" onClick={() => setConnecting(true)}>
            Connect a repository
          </button>
        </div>
        <p className="quiet">The demo is a recorded run on an example API. It adds a few issues to this project.</p>
      </section>
    );
  }
  const shown = items.filter((item) => item.verdict === verdict);
  const item = selection && 'item' in selection ? items.find((i) => i.id === selection.item) : undefined;
  return (
    <>
      <header className="top">
        <div>
          {repositories.length > 1 ? (
            <select
              aria-label="Repository"
              value={scan.repository}
              onChange={(event) => {
                setSelection(null);
                setRepository(event.target.value);
              }}
            >
              {repositories.map((name) => (
                <option key={name}>{name}</option>
              ))}
            </select>
          ) : (
            <h2>{scan.repository}</h2>
          )}
          <p className="quiet">
            {scan.demo ? 'Demo data, recorded' : 'Scanned'} {when(scan.generated_at)} at commit{' '}
            {scan.repo.commit?.slice(0, 7)}. {scan.usage.requests.toLocaleString()} recorded requests. Mode: {scan.mode}.
          </p>
        </div>
        <div className="buttons">
          {!repositories.includes('demo/shelf') && (
            <Action kind="plain" run={demo}>
              Load demo data
            </Action>
          )}
          <button className="button plain" onClick={() => setConnecting(true)}>
            Connect a repository
          </button>
        </div>
      </header>
      {scan.problems.length > 0 && <p className="notice">No candidates: {scan.problems.join('; ')}.</p>}
      <Census
        items={items}
        verdict={verdict}
        choose={(next) => {
          setVerdict(next);
          setSelection(null);
        }}
      />
      <div className="columns">
        <div className="lists">
          {retirements.length > 0 && (
            <section>
              <h3>Retirements</h3>
              <ul className="rows">
                {retirements.map((retirement) => (
                  <li key={retirement.id}>
                    <button
                      aria-pressed={Boolean(selection && 'retirement' in selection && selection.retirement === retirement.id)}
                      onClick={() => setSelection({ retirement: retirement.id })}
                    >
                      <code>{retirement.symbol}</code>
                      <Badge status={retirement.status} />
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          )}
          <section>
            <h3>{VERDICTS.find(([name]) => name === verdict)![1]}</h3>
            {shown.length === 0 && <p className="quiet">Nothing here.</p>}
            <ul className="rows">
              {shown.map((entry) => (
                <li key={entry.id}>
                  <button aria-pressed={item?.id === entry.id} onClick={() => setSelection({ item: entry.id })}>
                    <code>{entry.symbol}</code>
                    <span className="quiet">{KIND[entry.kind]}</span>
                  </button>
                </li>
              ))}
            </ul>
          </section>
        </div>
        <aside>
          {selection && 'retirement' in selection ? (
            <RetirementDetail id={selection.retirement} onChange={load} />
          ) : item ? (
            <ItemDetail
              key={item.id}
              item={item}
              scan={scan}
              onPropose={(retirement) => {
                setSelection({ retirement: retirement.id });
                void load();
              }}
            />
          ) : (
            <p className="quiet">Select an item to see the evidence and where it came from.</p>
          )}
        </aside>
      </div>
    </>
  );
}

mount(
  <main className="page">
    <Page />
  </main>,
);
