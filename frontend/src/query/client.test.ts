import { QueryObserver } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';
import {
  PayloadValidationError, createHttpClient,
} from '../api/index';
import {
  ROUTER_PRELOAD_STALE_TIME_MS,
  createAppQueryClient,
  createSignInLock,
  invalidateQueriesSafely,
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
    expect(ROUTER_PRELOAD_STALE_TIME_MS).toBeGreaterThan(0);
  });

  it('blocks speculative reads on sign-in exclusive paths while active sign-in lock is held', () => {
    const lock = createSignInLock();

    expect(lock.isActive()).toBe(false);
    expect(lock.canSpeculativelyRead('/api/busy')).toBe(true);
    expect(lock.canSpeculativelyRead('/api/status?auth=1')).toBe(true);
    expect(lock.canSpeculativelyRead('/api/counts')).toBe(true);

    const releaseFirst = lock.begin('ATVP');
    const releaseSecond = lock.begin('DSNP');
    expect(lock.isActive()).toBe(true);
    expect(lock.canSpeculativelyRead('/api/busy')).toBe(false);
    expect(lock.canSpeculativelyRead('/api/status?auth=1')).toBe(false);
    expect(lock.canSpeculativelyRead('/api/status?full=1')).toBe(false);
    expect(lock.canSpeculativelyRead('/api/counts')).toBe(true);

    releaseFirst();
    releaseFirst();
    expect(lock.isActive()).toBe(true);
    expect(lock.canSpeculativelyRead('/api/busy')).toBe(false);

    releaseSecond();
    expect(lock.isActive()).toBe(false);
    expect(lock.canSpeculativelyRead('/api/busy')).toBe(true);

    lock.begin('ATVP');
    lock.end('ATVP');
    expect(lock.isActive()).toBe(false);

    lock.begin('ATVP');
    lock.begin('STAN');
    lock.reset();
    expect(lock.isActive()).toBe(false);
  });

  it('treats only busy and auth/full status as sign-in exclusive paths', () => {
    const lock = createSignInLock();
    const release = lock.begin('ATVP');
    for (const path of [
      '/api/busy',
      '/api/status?auth=1',
      '/api/status?full=1',
      '/api/status?foo=bar&auth=1',
      'http://localhost:8788/api/status?full=1',
    ]) {
      expect(lock.canSpeculativelyRead(path)).toBe(false);
    }
    for (const path of ['/api/status', '/api/status?auth=0', '/api/counts', '/api/state', '/api/runs']) {
      expect(lock.canSpeculativelyRead(path)).toBe(true);
    }
    release();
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