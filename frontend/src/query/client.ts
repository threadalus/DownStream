import {
  QueryClient,
  hashKey,
  type InvalidateOptions,
  type InvalidateQueryFilters,
  type QueryExecuteOptions,
  type QueryKey,
} from '@tanstack/react-query';

export const ROUTER_PRELOAD_STALE_TIME_MS = 30_000;

export function createAppQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 0,
        refetchOnMount: 'always',
        retry: false,
      },
      mutations: {
        retry: false,
      },
    },
  });
}

/** What the current route asked for itself, ahead of its screen. */
const askedThisVisit = new WeakMap<QueryClient, Set<string>>();

export function beginVisit(client: QueryClient): void {
  askedThisVisit.set(client, new Set());
}

/** Asks for data never read before, so that it is on its way while the screen's code loads. */
export function askAhead<T, K extends QueryKey>(client: QueryClient, options: QueryExecuteOptions<T, Error, T, T, K>): void {
  if (client.getQueryData(options.queryKey) !== undefined) return;
  askedThisVisit.get(client)?.add(hashKey(options.queryKey));
  client.query(options).catch(() => {
    // The screen asks again as it mounts and shows what went wrong.
  });
}

/** For a screen's refetchOnMount: reads on every visit, except when its route has just done so. */
export const unlessAskedAhead = (client: QueryClient) =>
  ({ queryHash }: { readonly queryHash: string }): 'always' | false =>
    askedThisVisit.get(client)?.has(queryHash) ? false : 'always';

/**
 * Endpoints whose backend handlers call authentication_setups() and can consume a
 * one-shot terminal service sign-in result (sync.py / web.py). Speculative reads
 * and router preloads must never touch them while a service sign-in is active.
 */
export function isSignInExclusivePath(path: string): boolean {
  let url: URL;
  try {
    url = new URL(path, 'http://downstream.local');
  } catch {
    return false;
  }
  const { pathname, searchParams } = url;
  if (pathname === '/api/busy') {
    return true;
  }
  if (pathname === '/api/status') {
    return searchParams.get('auth') === '1' || searchParams.get('full') === '1';
  }
  return false;
}

export interface SignInLock {
  begin(owner?: string): () => void;
  end(owner?: string): void;
  isActive(): boolean;
  reset(): void;
}

export function createSignInLock(): SignInLock {
  const activeTokens = new Set<symbol>();
  const ownerTokens = new Map<string, symbol[]>();

  function releaseToken(token: symbol, owner?: string): void {
    activeTokens.delete(token);
    if (owner !== undefined) {
      const list = ownerTokens.get(owner);
      if (list) {
        const index = list.indexOf(token);
        if (index !== -1) {
          list.splice(index, 1);
        }
        if (list.length === 0) {
          ownerTokens.delete(owner);
        }
      }
    }
  }

  return {
    begin(owner?: string): () => void {
      const token = Symbol(owner ?? 'service-sign-in');
      activeTokens.add(token);
      if (owner !== undefined) {
        const list = ownerTokens.get(owner) ?? [];
        list.push(token);
        ownerTokens.set(owner, list);
      }
      let released = false;
      return () => {
        if (released) {
          return;
        }
        released = true;
        releaseToken(token, owner);
      };
    },

    end(owner?: string): void {
      if (owner !== undefined) {
        const list = ownerTokens.get(owner);
        const token = list?.pop();
        if (token !== undefined) {
          activeTokens.delete(token);
        }
        if (list && list.length === 0) {
          ownerTokens.delete(owner);
        }
        return;
      }
      const iterator = activeTokens.values();
      let last: symbol | undefined;
      for (const token of iterator) {
        last = token;
      }
      if (last !== undefined) {
        activeTokens.delete(last);
        for (const [key, list] of ownerTokens.entries()) {
          const index = list.indexOf(last);
          if (index !== -1) {
            list.splice(index, 1);
            if (list.length === 0) {
              ownerTokens.delete(key);
            }
          }
        }
      }
    },

    isActive(): boolean {
      return activeTokens.size > 0;
    },

    reset(): void {
      activeTokens.clear();
      ownerTokens.clear();
    },
  };
}

export const isSignInExclusiveQueryKey = (queryKey: QueryKey): boolean =>
  queryKey[0] === 'busy' ||
  (queryKey[0] === 'services' && queryKey[1] === 'status' && (queryKey[2] === 'auth' || queryKey[2] === 'full'));

export function invalidateQueriesSafely<TQueryKey extends QueryKey = QueryKey>(
  queryClient: QueryClient, lock: SignInLock, filters: InvalidateQueryFilters<TQueryKey> = {}, options?: InvalidateOptions,
): Promise<void> {
  const callerPredicate = filters.predicate;
  return queryClient.invalidateQueries({
    ...filters,
    predicate: (q) => (!lock.isActive() || !isSignInExclusiveQueryKey(q.queryKey)) && (callerPredicate ? callerPredicate(q) : true),
  }, options);
}
