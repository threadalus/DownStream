import { QueryObserver } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';
import {
  PayloadValidationError, createHttpClient,
} from '../api/index';
import {
  askAhead,
  beginVisit,
  createAppQueryClient,
  createSignInLock,
  isSignInExclusivePath,
  invalidateQueriesSafely, isSignInExclusiveQueryKey,
  unlessAskedAhead,
} from './client';
import {
  queryKeys, uiConfigQueryOptions,
  inboxQueryOptions, leftoversQueryOptions, moviesQueryOptions, runsListQueryOptions,
  runsLiveQueryOptions, serviceChecksQueryOptions, serviceCookiesQueryOptions, serviceStatusQueryOptions, stateQueryOptions,
} from './keys';

describe('query client, keys, and active sign-in lock', () => {
  it('configures staleTime 0 and refetchOnMount always with retry disabled', () => {
    const client = createAppQueryClient();
    const defaults = client.getDefaultOptions();
    expect(defaults.queries?.staleTime).toBe(0);
    expect(defaults.queries?.refetchOnMount).toBe('always');
    expect(defaults.queries?.retry).toBe(false);
    expect(defaults.mutations?.retry).toBe(false);
  });

  it('reads once on a first visit when the route asked ahead, and again on the next', async () => {
    const client = createAppQueryClient();
    let reads = 0;
    const options = { queryKey: ['ahead'], queryFn: () => Promise.resolve(++reads) };
    const visit = async (wait: boolean) => {
      beginVisit(client);
      askAhead(client, options);
      if (wait) await vi.waitFor(() => { expect(client.getQueryData(options.queryKey)).toBeDefined(); });
      const leave = new QueryObserver(client, { ...options, refetchOnMount: unlessAskedAhead(client) }).subscribe(() => {});
      await vi.waitFor(() => { expect(client.isFetching()).toBe(0); });
      leave();
    };

    await visit(true); // the answer came before the screen
    expect(reads).toBe(1);
    await visit(true);
    expect(reads).toBe(2);

    client.clear();
    await visit(false); // the screen came first and joins the request
    expect(reads).toBe(3);
  });

  it('asks again as the screen mounts when the request sent ahead failed', async () => {
    const client = createAppQueryClient();
    let reads = 0;
    const options = {
      queryKey: ['ahead'],
      queryFn: () => (++reads === 1 ? Promise.reject(new Error('down')) : Promise.resolve(reads)),
    };
    beginVisit(client);
    askAhead(client, options);
    await vi.waitFor(() => { expect(client.getQueryState(options.queryKey)?.status).toBe('error'); });
    const leave = new QueryObserver(client, { ...options, refetchOnMount: unlessAskedAhead(client) }).subscribe(() => {});
    await vi.waitFor(() => { expect(client.getQueryData(options.queryKey)).toBe(2); });
    leave();
    expect(reads).toBe(2);
  });

  it('identifies sign-in exclusive endpoints accurately', () => {
    expect(isSignInExclusivePath('/api/busy')).toBe(true);
    expect(isSignInExclusivePath('/api/status?auth=1')).toBe(true);
    expect(isSignInExclusivePath('/api/status?full=1')).toBe(true);
    expect(isSignInExclusivePath('/api/status?foo=bar&auth=1')).toBe(true);
    expect(isSignInExclusivePath('http://localhost:8788/api/status?full=1')).toBe(true);

    expect(isSignInExclusivePath('/api/status')).toBe(false);
    expect(isSignInExclusivePath('/api/status?auth=0')).toBe(false);
    expect(isSignInExclusivePath('/api/counts')).toBe(false);
    expect(isSignInExclusivePath('/api/state')).toBe(false);
    expect(isSignInExclusivePath('/api/runs')).toBe(false);
  });

  it('tracks nested sign-in lock ownership and idempotent release', () => {
    const lock = createSignInLock();
    expect(lock.isActive()).toBe(false);
    const releaseFirst = lock.begin('ATVP');
    const releaseSecond = lock.begin('DSNP');
    expect(lock.isActive()).toBe(true);
    releaseFirst();
    releaseFirst();
    expect(lock.isActive()).toBe(true);
    releaseSecond();
    expect(lock.isActive()).toBe(false);
    lock.begin('ATVP');
    lock.end('ATVP');
    expect(lock.isActive()).toBe(false);
    lock.begin('ATVP');
    lock.begin('STAN');
    lock.reset();
    expect(lock.isActive()).toBe(false);
  });

  it('validates /api/ui/config payloads through uiConfigQueryOptions', async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(JSON.stringify({ config: { versions: { settings: 1 } } }), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    );
    await expect(createAppQueryClient().query(uiConfigQueryOptions(createHttpClient({ fetchImpl: fetchMock })))).rejects.toThrow(PayloadValidationError);
  });

  it('rejects malformed payloads on shared query options and guards SignInLock-safe invalidation', async () => {
    const http = createHttpClient({ fetchImpl: vi.fn<typeof fetch>().mockImplementation(() => Promise.resolve(new Response('null', { status: 200, headers: { 'Content-Type': 'application/json' } }))) });
    const client = createAppQueryClient(), lock = createSignInLock();
    for (const run of [
      () => client.query(stateQueryOptions(http)), () => client.query(moviesQueryOptions(http)),
      () => client.query(inboxQueryOptions(http)), () => client.query(runsListQueryOptions(http)),
      () => client.query(runsLiveQueryOptions(http)), () => client.query(leftoversQueryOptions(http)),
      () => client.query(serviceStatusQueryOptions(http)), () => client.query(serviceCookiesQueryOptions(http)),
      () => client.query(serviceChecksQueryOptions(http)),
    ]) await expect(run()).rejects.toThrow(PayloadValidationError);

    expect([isSignInExclusiveQueryKey(queryKeys.busy), isSignInExclusiveQueryKey(queryKeys.services.status('auth')), isSignInExclusiveQueryKey(queryKeys.services.status('full')), isSignInExclusiveQueryKey(queryKeys.services.status('default')), isSignInExclusiveQueryKey(queryKeys.state)]).toEqual([true, true, true, false, false]);
    const calls: Record<string, number> = { busy: 0, auth: 0, full: 0, def: 0, state: 0 };
    const unsubs = ([['busy', queryKeys.busy], ['auth', queryKeys.services.status('auth')], ['full', queryKeys.services.status('full')], ['def', queryKeys.services.status('default')], ['state', queryKeys.state]] as const).map(([n, k]) =>
      new QueryObserver(client, { queryKey: k, queryFn: () => { calls[n] = (calls[n] ?? 0) + 1; return Promise.resolve({ ok: true }); } }).subscribe(() => {}),
    );
    await vi.waitFor(() => { expect(Object.values(calls)).toEqual([1, 1, 1, 1, 1]); expect(client.isFetching()).toBe(0); });
    const release = lock.begin('ATVP');
    await invalidateQueriesSafely(client, lock, { refetchType: 'active' });
    await invalidateQueriesSafely(client, lock, { queryKey: queryKeys.busy, exact: true });
    await invalidateQueriesSafely(client, lock, { queryKey: queryKeys.services.all });
    expect(calls).toEqual({ busy: 1, auth: 1, full: 1, def: 3, state: 2 });
    release();
    await invalidateQueriesSafely(client, lock, { refetchType: 'active', predicate: (q) => q.queryKey[0] !== 'state' });
    expect(calls).toEqual({ busy: 2, auth: 2, full: 2, def: 4, state: 2 });
    for (const unsub of unsubs) unsub();
  });
});
