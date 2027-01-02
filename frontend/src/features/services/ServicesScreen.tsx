import { useMutation, useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { isRecord } from '../../api/schemas/primitives';
import { parseServiceChecksPayload, type BusyPayload } from '../../api/index';
import { useAppRuntime, useAppState, useSignInLock } from '../../app/index';
import {
  queryKeys,
  serviceChecksQueryOptions,
  type ServiceChecksPayload,
  serviceCookiesQueryOptions,
  serviceStatusQueryOptions,
  uiConfigQueryOptions,
  useSensitiveMutation,
} from '../../query/index';
import {
  EmptyState,
  FailedScreen,
  Field,
  Glyph,
  GoRow,
  Icon,
  Sheet,
  Skeleton,
  activation,
  copyToClipboard,
  day,
  safeExternalUrl,
  say,
  useConfirm,
  when,
} from '../../ui/index';

export interface ServicesScreenProps {
  signin?: string;
  returnTo?: string;
}

interface CookieFileInfo {
  profile: string;
  unreadable?: boolean;
  expired?: boolean;
  expires?: number | null;
}

function isCookieFile(file: unknown): file is CookieFileInfo {
  return isRecord(file) && typeof file['profile'] === 'string'
    && (file['expires'] == null || typeof file['expires'] === 'number')
    && (file['expired'] === undefined || typeof file['expired'] === 'boolean')
    && (file['unreadable'] === undefined || typeof file['unreadable'] === 'boolean');
}

interface AuthSetupItem {
  service: string;
  backend?: string;
  state: string;
  prompt?: string;
  approval?: { message: string };
  failure?: string;
}

interface ServicesSnapshot {
  names: Record<string, string>;
  downloader: { ok: boolean; error?: string; proxy_refused?: string | number | null };
  auth: Record<string, { state?: string; validated_at?: string; needs_user_action?: boolean }>;
  methods: Record<string, string[]>;
  cookies: {
    used: string[];
    files: Record<string, CookieFileInfo[]>;
    error?: string;
  };
  checks: ServiceChecksPayload;
  busy: BusyPayload;
}

interface ToldModalState {
  title: string;
  text: string;
  onCloseFocus?: string;
}

interface CookiesModalState {
  serviceKey: string;
  tag: string;
  title: string;
}

interface SignInModalState {
  serviceKey: string;
  tag: string;
  title: string;
  prompt: string;
  message: string;
  promptVersion: number;
}

const STAGES: Record<string, string> = {
  search: 'Search',
  list: 'Listing',
  tracks: 'Tracks',
};

const ENDED = new Set(['authenticated', 'timed_out', 'cancelled', 'error']);

const noOfflineQueue = { networkMode: 'always' } as const;
const readOptions = {
  ...noOfflineQueue,
  refetchOnWindowFocus: false,
  refetchOnReconnect: false,
} as const;

function splitServiceKey(t: string): readonly [string, string] {
  const i = t.indexOf('@');
  return i < 0 ? [t, ''] : [t.slice(0, i), t.slice(i + 1)];
}

function formatEnding(s: { failure?: string; state?: string }, serviceName: string): string {
  if (s.failure?.toLowerCase() === 'network') {
    return `DownStream couldn’t reach ${serviceName} to sign you in. Check your connection, then try again.`;
  }
  const raw = s.failure || s.state || 'Sign-in failed';
  return raw.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());
}

function cookieKeptText(f: CookieFileInfo): string {
  if (f.unreadable) {
    return 'Unreadable';
  }
  if (f.expired) {
    return 'Expired';
  }
  if (f.expires) {
    return `Expires ${day(f.expires * 1000)}`;
  }
  return 'Session';
}

function parseAuthSetups(raw: unknown): AuthSetupItem[] {
  if (!Array.isArray(raw)) {
    return [];
  }
  return raw.filter(
    (item): item is AuthSetupItem =>
      isRecord(item) && typeof item['service'] === 'string',
  );
}

function CookiesSheetContent({
  modal,
  onClose,
  onSaved,
}: {
  modal: CookiesModalState;
  onClose: () => void;
  onSaved: (serviceKey: string) => void;
}) {
  const runtime = useAppRuntime();
  const [profile, setProfile] = useState('');
  const [text, setText] = useState('');
  const upload = useSensitiveMutation(
    (body: { service: string; profile: string; text: string }) =>
      runtime.http.request('/api/cookies', { method: 'POST', body }),
    noOfflineQueue,
  );

  return (
    <Sheet
      open
      title={`${modal.title} Cookies`}
      action="Save"
      onClose={onClose}
      onSubmit={async () => {
        await upload.mutateAsync({ service: modal.tag, profile: profile.trim(), text });
        onSaved(modal.serviceKey);
      }}
    >
      <div className="group">
        <Field
          name="profile"
          label="Profile"
          placeholder="Default"
          autoComplete="off"
          value={profile}
          onChange={(e) => {
            setProfile(e.target.value);
          }}
        />
        <Field
          name="text"
          label="Cookies"
          type="textarea"
          value={text}
          onChange={(e) => {
            setText(e.target.value);
          }}
        />
      </div>
    </Sheet>
  );
}

function SignInSheetContent({
  modal,
  signInError,
  onSendResponse,
  onCancel,
}: {
  modal: SignInModalState;
  signInError: string | undefined;
  onSendResponse: (response: string) => Promise<void>;
  onCancel: () => void;
}) {
  const [response, setResponse] = useState('');
  const [sending, setSending] = useState(false);
  const codeRef = useRef<HTMLDivElement | null>(null);

  const parsed = modal.message ? activation(modal.message) : null;
  const safeUrl = safeExternalUrl(parsed?.url);

  return (
    <Sheet
      open
      title={modal.title}
      busy={sending}
      onClose={onCancel}
      onSubmit={async () => {
        if (!modal.prompt) {
          return false;
        }
        setSending(true);
        try {
          await onSendResponse(response);
        } finally {
          setSending(false);
        }
        return false;
      }}
    >
      {signInError ? <p className="fnote bad" role="status">{signInError}</p> : null}
      {modal.prompt ? (
        <>
          <div className="group signin">
            <Field
              name="response"
              label={modal.prompt}
              autoComplete="one-time-code"
              value={response}
              onChange={(e) => {
                setResponse(e.target.value);
              }}
            />
          </div>
          <div className="stack">
            <button
              className="btn primary block lg"
              type="submit"
              aria-busy={sending ? 'true' : undefined}
              aria-label={sending ? 'Send' : undefined}
            >
              {sending ? <span className="spin" /> : 'Send'}
            </button>
          </div>
        </>
      ) : (
        <div className="group">
          {parsed?.text ? <p className="msg">{parsed.text}</p> : null}
          {safeUrl || parsed?.code ? (
            <div className="cell act-code">
              {safeUrl ? (
                <a className="link" href={safeUrl} target="_blank" rel="noreferrer">
                  {safeUrl.replace(/^https?:\/\//, '')}
                </a>
              ) : null}
              {parsed?.code ? (
                <>
                  <div ref={codeRef} className="code">
                    {parsed.code}
                  </div>
                  <div>
                    <button
                      className="btn sm"
                      type="button"
                      data-copy=""
                      onClick={() => {
                        const code = parsed.code;
                        if (!code) {
                          return;
                        }
                        void copyToClipboard(code).catch(() => {
                          if (codeRef.current) {
                            window.getSelection()?.selectAllChildren(codeRef.current);
                          }
                        });
                      }}
                    >
                      <Icon name="copy" />
                      Copy Code
                    </button>
                  </div>
                </>
              ) : null}
            </div>
          ) : null}
          <div className="cell">
            <span className="status">
              <span className="spin" aria-hidden="true" />
              {modal.message ? 'Waiting for approval' : 'Signing in'}
            </span>
          </div>
        </div>
      )}
    </Sheet>
  );
}

export function ServicesScreen({ signin, returnTo }: ServicesScreenProps) {
  const runtime = useAppRuntime();
  const confirm = useConfirm();
  const signInLock = useSignInLock();
  const { state: appState, updateSignIns } = useAppState();

  const exclusive = { ...readOptions, enabled: () => !signInLock.isActive() };
  const status = useQuery({ ...serviceStatusQueryOptions(runtime.http, 'auth'), ...exclusive });
  const busy = useQuery({
    queryKey: queryKeys.busy,
    queryFn: ({ signal }) => runtime.live.askBusy(signal),
    ...exclusive,
  });
  const cookies = useQuery({ ...serviceCookiesQueryOptions(runtime.http), ...readOptions });
  const checks = useQuery({
    ...serviceChecksQueryOptions(runtime.http),
    ...readOptions,
    refetchInterval: (query) => query.state.data?.running ? 2000 : false,
    refetchIntervalInBackground: true,
  });
  const config = useQuery({
    ...uiConfigQueryOptions(runtime.http),
    ...readOptions,
    enabled: !appState?.service_names,
  });

  const { mutateAsync: authenticate } = useMutation({
    ...noOfflineQueue,
    mutationFn: async ({ url, method }: { url: string; method: 'POST' | 'DELETE' }) => {
      await runtime.http.request(url, { method, body: {} });
    },
  });
  const { mutateAsync: sendInput } = useSensitiveMutation(
    ({ tag, response, signal }: { tag: string; response: string; signal: AbortSignal }) =>
      runtime.http.request(`/api/downloader/authentication/${encodeURIComponent(tag)}/input`, {
        method: 'POST', body: { response }, signal,
      }),
    noOfflineQueue,
  );
  const deleteCookies = useSensitiveMutation(
    (body: { service: string; profile: string }) => runtime.http.request('/api/cookies/delete', { method: 'POST', body }),
    noOfflineQueue,
  );
  const startChecks = useMutation({
    ...noOfflineQueue,
    mutationFn: () => runtime.http.request('/api/service-checks', {
      method: 'POST', body: {}, validate: parseServiceChecksPayload,
    }),
  });
  const allowProxies = useMutation({
    ...noOfflineQueue,
    mutationFn: () => runtime.http.request('/api/downloader/allow-proxies', { method: 'POST', body: {} }),
  });

  const readError = status.error ?? cookies.error ?? busy.error ?? (checks.data?.running ? null : checks.error);
  const names = appState?.service_names ?? config.data?.service_names;
  const ready = status.isFetchedAfterMount && busy.isFetchedAfterMount && cookies.isFetchedAfterMount &&
    checks.isFetchedAfterMount && (names !== undefined || config.isError);
  const snapshot = useMemo<ServicesSnapshot | null>(() => {
    if (!ready || !status.data?.downloader?.ok || !cookies.data || !checks.data || !busy.data) return null;
    return {
      names: names ?? {},
      downloader: { ...status.data.downloader, ok: true },
      auth: status.data.authentication ?? {},
      methods: status.data.authentication_methods ?? {},
      cookies: {
        ...cookies.data,
        files: Object.fromEntries(Object.entries(cookies.data.files).map(([tag, files]) => [tag, files.filter(isCookieFile)])),
      },
      checks: checks.data,
      busy: busy.data,
    };
  }, [ready, names, status.data, cookies.data, checks.data, busy.data]);

  useEffect(() => {
    if (status.isFetchedAfterMount && status.data?.downloader?.ok && !status.isError) {
      updateSignIns(status.data.authentication ?? {});
    }
  }, [status.data, status.dataUpdatedAt, status.isFetchedAfterMount, status.isError, updateSignIns]);

  const [errText, setErrText] = useState('');
  const [signingKey, setSigningKey] = useState('');
  const [busyBtn, setBusyBtn] = useState<string | null>(null);
  const [toldModal, setToldModal] = useState<ToldModalState | null>(null);
  const [cookiesModal, setCookiesModal] = useState<CookiesModalState | null>(null);
  const [signInModal, setSignInModal] = useState<SignInModalState | null>(null);
  const [pendingFocus, setPendingFocus] = useState<{ sel: string; seq: number } | null>(null);

  const mountedRef = useRef(true);
  const isMounted = useCallback(() => mountedRef.current, []);
  const checkingRef = useRef(false);
  const focusSeqRef = useRef(0);
  const signingRef = useRef('');
  const startSigninRef = useRef<string>(signin ?? '');
  const backTargetRef = useRef<{ service: string; returnHash: string } | null>(
    signin && returnTo && /^#\/[\w/-]*$/.test(returnTo)
      ? { service: signin, returnHash: returnTo }
      : null,
  );
  const activeSignInControlRef = useRef<{
    cancel: () => void;
    submitInput: (response: string) => Promise<void>;
  } | null>(null);

  // Strip query parameters from hash immediately so a reload does not re-trigger sign-in.
  useEffect(() => {
    if (signin || returnTo || window.location.hash.includes('?')) {
      window.history.replaceState(window.history.state, '', '#/services');
    }
  }, [signin, returnTo]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      activeSignInControlRef.current?.cancel();
    };
  }, []);

  const focusSelector = useCallback((selector: string) => {
    if (!selector) {
      return;
    }
    focusSeqRef.current += 1;
    setPendingFocus({ sel: selector, seq: focusSeqRef.current });
  }, []);

  useEffect(() => {
    if (!pendingFocus) {
      return;
    }
    const main = document.getElementById('main');
    const target = main?.querySelector<HTMLElement>(pendingFocus.sel);
    if (target) {
      if (target.matches('h1') && !target.hasAttribute('tabindex')) {
        target.tabIndex = -1;
      }
      target.focus();
    }
  }, [pendingFocus]);

  const getName = useCallback((snap: ServicesSnapshot, t: string): string => {
    const [tag, b] = splitServiceKey(t);
    const base = snap.names[tag] || tag;
    return b ? `${base} (${b})` : base;
  }, []);

  const getReturnHash = useCallback((t: string): string => {
    const back = backTargetRef.current;
    if (!back) {
      return '';
    }
    const [tag] = splitServiceKey(t);
    return back.service === t || back.service === tag ? back.returnHash : '';
  }, []);

  const openCookiesSheet = useCallback(
    (t: string, snap: ServicesSnapshot) => {
      const title = getName(snap, t);
      if (snap.cookies.error) {
        setToldModal({ title: `${title} Cookies`, text: snap.cookies.error });
        return;
      }
      const [tag] = splitServiceKey(t);
      setCookiesModal({ serviceKey: t, tag, title });
    },
    [getName],
  );

  const load = useCallback(async (at = '', includeChecks = true) => {
    if (!isMounted()) return;
    await Promise.all([
      runtime.invalidateQueries({ queryKey: queryKeys.services.status('auth'), exact: true }),
      runtime.invalidateQueries({ queryKey: queryKeys.busy, exact: true }),
      runtime.invalidateQueries({ queryKey: queryKeys.services.cookies, exact: true }),
      includeChecks && runtime.invalidateQueries({ queryKey: queryKeys.services.checks, exact: true }),
    ]);
    if (at && isMounted()) focusSelector(at);
  }, [focusSelector, isMounted, runtime]);

  // A previous screen can still own its final busy request when this one mounts.
  useEffect(() => {
    if (!signInLock.isActive()) return;
    const timer = window.setInterval(() => {
      if (signInLock.isActive()) return;
      window.clearInterval(timer);
      void load();
    }, 1000);
    return () => { window.clearInterval(timer); };
  }, [load, signInLock]);

  const finishChecks = useCallback(async () => {
    const focused = document.activeElement;
    const target = focused?.matches('[data-checkall]')
      ? '[data-checkall]'
      : document.getElementById('main')?.contains(focused) ? '#view-h' : '';
    await load(target, false);
    if (isMounted()) say('Check finished');
  }, [isMounted, load]);

  useEffect(() => {
    if (!checks.isFetchedAfterMount || !checks.data) return;
    const wasRunning = checkingRef.current;
    checkingRef.current = checks.data.running;
    if (wasRunning && !checks.data.running) void finishChecks();
  }, [checks.data, checks.isFetchedAfterMount, finishChecks]);

  const startSignIn = useCallback(
    async (t: string, snap: ServicesSnapshot) => {
      if (signingRef.current || signInLock.isActive()) {
        return;
      }
      const [tag, backend] = splitServiceKey(t);
      const title = getName(snap, t);
      if (backend) {
        setToldModal({
          title,
          text: `Sign in to ${snap.names[tag] || tag} on the ${backend} worker. This server signs in only its own downloader.`,
        });
        return;
      }

      const url = `/api/downloader/authentication/${encodeURIComponent(tag)}`;
      const focusTarget = `[data-service="${CSS.escape(t)}"] [data-signin]`;

      signingRef.current = t;
      setSigningKey(t);
      setErrText('');
      const releaseSignIn = signInLock.begin(tag);

      try {
        await Promise.all([
          runtime.queryClient.cancelQueries({ queryKey: queryKeys.services.status('auth'), exact: true }),
          runtime.queryClient.cancelQueries({ queryKey: queryKeys.busy, exact: true }),
        ]);
        await authenticate({ url, method: 'POST' });
      } catch (caught: unknown) {
        releaseSignIn();
        signingRef.current = '';
        if (mountedRef.current) {
          setSigningKey('');
          setErrText(caught instanceof Error ? caught.message : String(caught));
          focusSelector(focusTarget);
        }
        return;
      }

      const poll = new AbortController();
      const isQuit = () => poll.signal.aborted;
      let shown: string | null = '';
      let sent = 0;
      let promptVersion = 0;
      let sheetShown = false;
      let end: AuthSetupItem | Record<string, never> | null = null;
      let wake: () => void = () => {};
      let moved: () => void = () => {};

      activeSignInControlRef.current = {
        cancel() {
          poll.abort();
          setSignInModal(null);
          wake();
        },
        async submitInput(response: string) {
          await sendInput({ tag, response, signal: poll.signal });
          if (isQuit() || !isMounted() || end) return;
          shown = null;
          sent += 1;
          await new Promise<void>((resolve) => {
            moved = resolve;
          });
        },
      };

      try {
        while (!end && isMounted() && !isQuit()) {
          const n = sent;
          const now = await runtime.live.askBusy(poll.signal).catch(() => null);
          if (!isMounted() || isQuit()) {
            break;
          }
          const setup = parseAuthSetups(now?.authentication_setups).find(
            (s) => s.service === tag && (s.backend || '') === backend,
          );
          if (now && setup?.state !== 'unavailable' && (setup || !now.remote_sign_in_error)) {
            const asked = setup?.prompt || setup?.approval?.message || '';
            if (!setup || ENDED.has(setup.state)) {
              end = setup ?? {};
            } else if (n === sent && asked !== shown && (asked || sheetShown)) {
              shown = asked;
              sheetShown = true;
              promptVersion += 1;
              setSignInModal({
                serviceKey: t,
                tag,
                title,
                prompt: setup.prompt ?? '',
                message: setup.approval?.message ?? '',
                promptVersion,
              });
            }
            if (end || n === sent) {
              moved();
            }
          }
          if (!end) {
            await new Promise<void>((resolve) => {
              const timer = window.setTimeout(resolve, 1000);
              wake = () => { window.clearTimeout(timer); resolve(); };
            });
          }
        }
      } finally {
        releaseSignIn();
        moved();
        activeSignInControlRef.current = null;
        signingRef.current = '';
        if (isMounted()) {
          setSigningKey('');
        }
      }

      if (!isMounted()) {
        void authenticate({ url, method: 'DELETE' }).catch(() => {});
        return;
      }

      if (isQuit()) {
        setSignInModal(null);
        const refused = await authenticate({ url, method: 'DELETE' })
          .then(
            () => null,
            (e: unknown) => (e instanceof Error ? e : new Error(String(e))),
          );
        await load(focusTarget);
        if (refused && isMounted()) {
          setErrText(refused.message);
        }
        return;
      }

      setSignInModal(null);

      if (end?.state && end.state !== 'authenticated') {
        setToldModal({
          title,
          text: formatEnding(end, title),
          onCloseFocus: focusTarget,
        });
        return;
      }

      if (end?.state) {
        say('Signed in');
      }

      const to = getReturnHash(t);
      if (to) {
        backTargetRef.current = null;
        window.location.hash = to;
        return;
      }
      await load(focusTarget);
    },
    [authenticate, focusSelector, getName, getReturnHash, isMounted, load, runtime, sendInput, signInLock],
  );

  useEffect(() => {
    const requested = startSigninRef.current;
    if (!requested || !snapshot || readError || signInLock.isActive()) return;
    startSigninRef.current = '';
    const keys = Object.keys(snapshot.methods)
      .filter((k) => k === requested || k.startsWith(`${requested}@`))
      .sort((a, b) => Number(b === requested) - Number(a === requested));
    const target = keys.find((k) => Boolean(snapshot.auth[k]?.needs_user_action)) ?? keys[0] ?? requested;
    const [, backend] = splitServiceKey(target);
    const methods = snapshot.methods[target] ?? [];
    if (backend || methods.some((m) => m !== 'cookies')) {
      void startSignIn(target, snapshot);
    } else if (methods.includes('cookies')) {
      openCookiesSheet(target, snapshot);
    } else {
      const title = getName(snapshot, target);
      setToldModal({ title, text: `${title} has no sign-in here.` });
    }
  }, [getName, openCookiesSheet, readError, signInLock, snapshot, startSignIn]);

  const handleCheckAll = async () => {
    if (!snapshot || snapshot.cookies.used.length === 0 || busyBtn !== null) {
      return;
    }
    const wasFocused =
      document.activeElement instanceof HTMLElement &&
      document.activeElement.matches('[data-checkall]');
    setBusyBtn('checkall');
    try {
      const result = await startChecks.mutateAsync();
      if (!isMounted()) return;
      await runtime.queryClient.cancelQueries({ queryKey: queryKeys.services.checks, exact: true });
      if (!isMounted()) {
        return;
      }
      setErrText('');
      runtime.queryClient.setQueryData(queryKeys.services.checks, result);
      if (wasFocused) focusSelector('[data-checkall]');
      if (!result.running) void finishChecks();
    } catch (caught: unknown) {
      if (isMounted()) {
        setErrText(caught instanceof Error ? caught.message : String(caught));
      }
    } finally {
      if (isMounted()) {
        setBusyBtn(null);
      }
    }
  };

  const handleAllowProxies = async () => {
    if (busyBtn !== null) {
      return;
    }
    setBusyBtn('allow');
    try {
      await allowProxies.mutateAsync();
      if (!isMounted()) {
        return;
      }
      setErrText('');
      await load('#view-h');
      if (isMounted()) {
        say('Proxies allowed');
      }
    } catch (caught: unknown) {
      if (isMounted()) {
        setErrText(caught instanceof Error ? caught.message : String(caught));
      }
    } finally {
      if (isMounted()) {
        setBusyBtn(null);
      }
    }
  };

  const handleDeleteCookies = async (t: string, profile: string) => {
    if (!snapshot || busyBtn !== null) {
      return;
    }
    const title = getName(snapshot, t);
    const yes = await confirm({ title: `Delete ${title} cookies?`, action: 'Delete' });
    if (!yes || !isMounted()) {
      return;
    }
    const key = `del:${t}:${profile}`;
    setBusyBtn(key);
    try {
      const [tag] = splitServiceKey(t);
      await deleteCookies.mutateAsync({ service: tag, profile });
      if (!isMounted()) {
        return;
      }
      setErrText('');
      await load('#view-h');
      if (isMounted()) {
        say('Cookies deleted');
      }
    } catch (caught: unknown) {
      if (isMounted()) {
        setErrText(caught instanceof Error ? caught.message : String(caught));
      }
    } finally {
      if (isMounted()) {
        setBusyBtn(null);
      }
    }
  };

  const moreNav = (
    <nav className="group ways narrow-only" aria-label="More services">
      <GoRow to="/services/devices" label="Devices" />
    </nav>
  );

  const unreachable = status.isFetchedAfterMount && status.isSuccess && !status.data.downloader?.ok;
  const keepSheet = snapshot && (signingKey || cookiesModal || toldModal);
  if ((readError || unreachable) && !keepSheet) {
    return (
      <>
        <FailedScreen
          label="Services"
          title={readError ? 'Can’t Load Services' : 'Can’t Reach Downloader'}
          message={readError?.message ?? (status.data?.downloader?.error || 'Downloader unreachable')}
          onRetry={() => {
            void load();
          }}
        />
        {moreNav}
      </>
    );
  }

  if (!snapshot) {
    return (
      <>
        <div className="titlebar">
          <h1 className="large" id="view-h">
            Services
          </h1>
          <button className="btn" type="button" data-checkall="" aria-disabled="true">
            Check All
          </button>
        </div>
        <div className="svc-grid">
          <Skeleton rows={3} />
          <Skeleton rows={3} />
          <Skeleton rows={2} />
        </div>
        {moreNav}
        <span className="sr" role="status">
          Loading services
        </span>
      </>
    );
  }

  const isConnected = (t: string): boolean => {
    const [tag] = splitServiceKey(t);
    return (
      snapshot.cookies.used.includes(tag) ||
      Boolean(snapshot.cookies.files[tag]?.length) ||
      snapshot.auth[t]?.state === 'validated'
    );
  };

  const allServices = [
    ...new Set([
      ...snapshot.cookies.used,
      ...Object.keys(snapshot.methods),
      ...Object.keys(snapshot.auth),
      ...Object.keys(snapshot.cookies.files),
    ]),
  ].sort((a, b) => getName(snapshot, a).localeCompare(getName(snapshot, b)));

  const renderStatus = (t: string) => {
    const [tag] = splitServiceKey(t);
    const a = snapshot.auth[t] ?? {};
    const check = snapshot.checks.services[tag];
    const used = snapshot.cookies.used.includes(tag);
    const signed =
      a.state === 'validated' && a.validated_at
        ? `Signed in ${day(a.validated_at)}`
        : a.state === 'anonymous'
          ? 'No sign-in needed'
          : '';

    if (!isConnected(t)) {
      if (a.needs_user_action) {
        return (
          <div className="status warn">
            <Glyph tone="warn" icon="bang" />
            Needs Sign-In
          </div>
        );
      }
      return signed ? <div className="s">{signed}</div> : null;
    }

    if (check?.ok === false) {
      const stage = check.failed?.[0] ?? '';
      const stageLabel = STAGES[stage] ?? stage;
      const stageMsg = check.stages?.[stage]?.message;
      return (
        <>
          <div className="status bad">
            <Glyph tone="bad" icon="x" />
            {stageLabel} Failed · {check.checked ? when(check.checked) : ''}
          </div>
          {stageMsg ? <div className="s">{stageMsg}</div> : null}
        </>
      );
    }

    if (a.needs_user_action) {
      return (
        <div className="status warn">
          <Glyph tone="warn" icon="bang" />
          Needs Sign-In
        </div>
      );
    }

    if (check?.ok) {
      return (
        <>
          <div className="status ok">
            <Glyph tone="ok" icon="check" />
            Passed · {check.checked ? when(check.checked) : ''}
          </div>
          {signed ? <div className="s">{signed}</div> : null}
        </>
      );
    }

    if (!used) {
      return (
        <>
          <div className="status ok">
            <Glyph tone="ok" icon="check" />
            Connected
          </div>
          {signed ? <div className="s">{signed}</div> : null}
        </>
      );
    }

    return (
      <>
        <div className="status">Not Checked</div>
        {signed ? <div className="s">{signed}</div> : null}
      </>
    );
  };

  const setups = parseAuthSetups(snapshot.busy.authentication_setups);
  const renderCard = (t: string) => {
    const [tag, backend] = splitServiceKey(t);
    const n = getName(snapshot, t);
    const methods = snapshot.methods[t] ?? [];
    const waits =
      setups.some(
        (s) => s.service === tag && (s.backend || '') === backend && !ENDED.has(s.state),
      ) || snapshot.busy.approvals.some((a) => a.service === tag && !a.run);
    const remoteInProgress = snapshot.busy.authentication?.some(
      (item) => !item.run && item.service === tag && !ENDED.has(item.observation.state),
    );
    const hot = snapshot.auth[t]?.needs_user_action || waits ? ' primary' : '';
    const files = snapshot.cookies.files[tag] ?? [];
    const hasCookiesMethod = methods.includes('cookies');
    const hasOtherMethod = methods.some((m) => m !== 'cookies');
    const initials = n
      .split(/\s+/)
      .map((w) => w[0] ?? '')
      .join('')
      .slice(0, 2)
      .toUpperCase();

    return (
      <section className="svc" aria-labelledby={`svc-${t}`} data-service={t} key={t}>
        <div className="svc-h">
          <span className="mono" aria-hidden="true">
            {initials}
          </span>
          <div>
            <h3 id={`svc-${t}`}>{n}</h3>
            {renderStatus(t)}
          </div>
        </div>

        {files.map((f, idx) => {
          const delKey = `del:${t}:${f.profile}`;
          const deleting = busyBtn === delKey;
          return (
            <div className="ck" key={`${f.profile}-${String(idx)}`}>
              <div>
                <div>Cookies{f.profile ? ` · ${f.profile}` : ''}</div>
                <div className={`s${f.unreadable || f.expired ? ' bad' : ''}`}>
                  {cookieKeptText(f)}
                </div>
              </div>
              <button
                className="icon-btn"
                type="button"
                data-delete={f.profile}
                aria-busy={deleting ? 'true' : undefined}
                aria-label={
                  deleting
                    ? 'Deleting'
                    : `Delete Cookies${f.profile ? ` (${f.profile})` : ''} for ${n}`
                }
                onClick={() => {
                  void handleDeleteCookies(t, f.profile);
                }}
              >
                {deleting ? <span className="spin" /> : <Icon name="trash" />}
              </button>
            </div>
          );
        })}

        {waits || remoteInProgress ? (
          <div className="ck">
            <div className="status warn">
              <Glyph tone="warn" icon="clock" />
              {waits ? 'Sign-in waiting for you' : 'Signing in'}
            </div>
          </div>
        ) : null}

        {hasCookiesMethod || hasOtherMethod ? (
          <div className="acts">
            {hasCookiesMethod ? (
              <button
                className={`btn sm${hot}`}
                type="button"
                data-cookies=""
                aria-label={`Add Cookies for ${n}`}
                onClick={() => {
                  openCookiesSheet(t, snapshot);
                }}
              >
                Add Cookies
              </button>
            ) : null}
            {hasOtherMethod ? (
              <button
                className={`btn sm${hot}`}
                type="button"
                data-signin=""
                aria-label={`Sign In to ${n}`}
                aria-busy={signingKey === t ? 'true' : undefined}
                aria-disabled={signingKey && signingKey !== t ? 'true' : undefined}
                onClick={() => {
                  if (!signingKey) {
                    void startSignIn(t, snapshot);
                  }
                }}
              >
                {signingKey === t ? <span className="spin" /> : 'Sign In'}
              </button>
            ) : null}
          </div>
        ) : null}
      </section>
    );
  };

  const signInError = setups.some(
    (s) => s.state === 'unavailable' && (!signingKey || (s.service === signingKey && !s.backend)),
  )
    ? 'DownStream couldn’t check this sign-in. Check that Downloader is running, then try again.'
    : snapshot.busy.remote_sign_in_error;
  const signInWarning = signInError && !signInModal
    ? <p className="fnote bad" role="status">{signInError}</p>
    : null;
  if (allServices.length === 0) {
    return (
      <>
        <div className="titlebar">
          <h1 className="large" id="view-h">
            Services
          </h1>
        </div>
        {signInWarning ?? <EmptyState icon="key" title="No Services" />}
        {moreNav}
      </>
    );
  }

  const connectedList = allServices.filter(isConnected);
  const availableList = allServices.filter((t) => !isConnected(t));
  const checkRunning = snapshot.checks.running || busyBtn === 'checkall';
  const checkOff = !checkRunning && snapshot.cookies.used.length === 0;
  const refused = snapshot.downloader.proxy_refused;

  return (
    <>
      <div className="titlebar">
        <h1 className="large" id="view-h">
          Services
        </h1>
        {checkRunning ? (
          <button className="btn" type="button" data-checkall="" aria-busy="true">
            <span className="spin" aria-hidden="true" />
            Checking
          </button>
        ) : (
          <button
            className="btn"
            type="button"
            data-checkall=""
            aria-disabled={checkOff ? 'true' : undefined}
            onClick={() => {
              void handleCheckAll();
            }}
          >
            Check All
          </button>
        )}
      </div>

      <p className="fnote bad" data-err="" role="alert">
        {errText ? (
          <>
            <Icon name="alert" />
            {errText}
          </>
        ) : null}
      </p>

      {signInWarning}
      {refused ? (
        <div className="group proxies">
          <div className="banner">
            <Glyph tone="warn" large icon="shield" />
            <div>
              <div className="t">Downloader Refused Its Proxies</div>
              <div className="s">{when(refused)}</div>
            </div>
            <button
              className="btn sm"
              type="button"
              data-allow=""
              aria-busy={busyBtn === 'allow' ? 'true' : undefined}
              aria-label={busyBtn === 'allow' ? 'Allowing' : undefined}
              onClick={() => {
                void handleAllowProxies();
              }}
            >
              {busyBtn === 'allow' ? <span className="spin" /> : 'Allow'}
            </button>
          </div>
        </div>
      ) : null}

      {connectedList.length > 0 ? (
        <section aria-labelledby="connected">
          <div className="sec">
            <h2 id="connected">Connected</h2>
          </div>
          <div className="svc-grid">{connectedList.map(renderCard)}</div>
        </section>
      ) : null}

      {availableList.length > 0 ? (
        <section aria-labelledby="available">
          <div className="sec">
            <h2 id="available">Available Services</h2>
          </div>
          <div className="svc-grid">{availableList.map(renderCard)}</div>
        </section>
      ) : null}

      {moreNav}

      {cookiesModal ? (
        <CookiesSheetContent
          modal={cookiesModal}
          onClose={() => {
            setCookiesModal(null);
          }}
          onSaved={(serviceKey) => {
            if (!isMounted()) return;
            say('Cookies saved');
            const to = getReturnHash(serviceKey);
            if (to) {
              backTargetRef.current = null;
              window.location.hash = to;
              return;
            }
            void load(`[data-service="${CSS.escape(serviceKey)}"] [data-cookies]`);
          }}
        />
      ) : null}

      {signInModal ? (
        <SignInSheetContent
          key={signInModal.promptVersion}
          modal={signInModal}
          signInError={signInError}
          onSendResponse={async (response) => {
            await activeSignInControlRef.current?.submitInput(response);
          }}
          onCancel={() => {
            activeSignInControlRef.current?.cancel();
          }}
        />
      ) : null}

      {toldModal ? (
        <Sheet
          open
          title={toldModal.title}
          cancel=""
          action="Done"
          onClose={() => {
            const focusBack = toldModal.onCloseFocus;
            setToldModal(null);
            if (focusBack) {
              void load(focusBack);
            }
          }}
          onSubmit={() => {
            // Closing via Done button.
          }}
        >
          <p className="fnote bad" role="alert">
            <Icon name="alert" />
            {toldModal.text}
          </p>
        </Sheet>
      ) : null}
    </>
  );
}
