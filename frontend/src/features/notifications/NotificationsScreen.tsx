import { useMutation, useQuery } from '@tanstack/react-query';
import { Link } from '@tanstack/react-router';
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type SyntheticEvent,
} from 'react';
import type { ConfigNotificationTarget, ConfigNotifications, HttpClient, UiConfigPayload } from '../../api/index';
import { useAppRuntime } from '../../app/index';
import { isConfigConflictError, useConfigUnit } from '../../query/index';
import {
  Banner,
  FailedScreen,
  Field,
  Glyph,
  Icon,
  Sheet,
  Skeleton,
  say,
  useConfirm,
} from '../../ui/index';

type LevelKey = 'success' | 'warning' | 'error';
type EventKey = 'down' | 'cookies' | 'cdm' | 'precheck' | 'disk';

const LEVELS: ReadonlyArray<readonly [LevelKey, string]> = [
  ['success', 'Downloaded'],
  ['warning', 'Warnings'],
  ['error', 'Failures'],
];

const EVENTS: ReadonlyArray<readonly [EventKey, string]> = [
  ['down', 'Sonarr or Downloader Down'],
  ['cookies', 'Cookies Expiring'],
  ['cdm', 'CDM Devices'],
  ['precheck', 'Release Checks'],
  ['disk', 'Low Disk Space'],
];

const ALL_LEVELS: readonly LevelKey[] = LEVELS.map(([k]) => k);
const LEVEL_SET = new Set<string>(ALL_LEVELS);
const isLevelKey = (value: string): value is LevelKey => LEVEL_SET.has(value);

interface TargetTestResult {
  ok: boolean;
  error?: string;
}

type PushStatusKind = '' | 'home' | 'unsupported' | 'blocked' | 'off' | 'on';

interface PushInfo {
  state: PushStatusKind;
  sub?: PushSubscription;
}

const PUSH_SAID: Partial<Record<PushStatusKind, string>> = {
  home: 'Add to Home Screen First',
  unsupported: 'Not Supported',
  blocked: 'Blocked in Browser Settings',
};

const fetchPushKey = (http: HttpClient) => http.request<{ key: string; devices?: number }>('/api/push/key');
const fetchPushStatus = (http: HttpClient, endpoint: string, signal?: AbortSignal) =>
  http.request<{ subscribed: boolean; devices?: number }>('/api/push/status', { method: 'POST', body: { endpoint }, ...(signal ? { signal } : {}) });
const subscribePush = (http: HttpClient, body: { subscription: PushSubscriptionJSON; label: string }) =>
  http.request<{ devices?: number }>('/api/push/subscribe', { method: 'POST', body });
const unsubscribePush = (http: HttpClient, endpoint: string) =>
  http.request<{ devices?: number }>('/api/push/unsubscribe', { method: 'POST', body: { endpoint } });
const sendPushTest = (http: HttpClient, endpoint: string) =>
  http.request<{ sent?: number }>('/api/push/test', { method: 'POST', body: { endpoint } });
const testNotificationTargets = (http: HttpClient, urls: string[]) =>
  http.request<{ results: TargetTestResult[] }>('/api/notifications/test', { method: 'POST', body: { urls } });

function shownUrl(url: string): string {
  return url.replace(/#\w+$/, '');
}

function targetLevels(target: ConfigNotificationTarget | undefined): LevelKey[] {
  return Array.isArray(target?.levels) ? target.levels.filter(isLevelKey) : [...ALL_LEVELS];
}

function hhmm(value: string | number | null | undefined): string {
  if (typeof value === 'number' && Number.isFinite(value)) {
    const h = String(Math.floor(value / 60) % 24).padStart(2, '0');
    const m = String(Math.trunc(value) % 60).padStart(2, '0');
    return `${h}:${m}`;
  }
  return typeof value === 'string' ? value : '';
}

function whichLevels(levels: readonly LevelKey[]): string {
  if (levels.length === LEVELS.length) {
    return 'All';
  }
  if (levels.length > 0) {
    return LEVELS.filter(([k]) => levels.includes(k))
      .map(([, label]) => label)
      .join(', ');
  }
  return 'None';
}

function decodeBase64Url(input: string): Uint8Array<ArrayBuffer> {
  const padded =
    input.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (input.length % 4)) % 4);
  const raw = atob(padded);
  const bytes = new Uint8Array(new ArrayBuffer(raw.length));
  for (let i = 0; i < raw.length; i += 1) {
    bytes[i] = raw.charCodeAt(i);
  }
  return bytes;
}

function sameKey(a: ArrayBuffer | null | undefined, b: Uint8Array): boolean {
  if (!a || a.byteLength !== b.length) {
    return false;
  }
  const view = new Uint8Array(a);
  for (let i = 0; i < view.length; i += 1) {
    if (view[i] !== b[i]) {
      return false;
    }
  }
  return true;
}

function deviceLabel(): string {
  const ua = typeof navigator !== 'undefined' ? navigator.userAgent : '';
  if (/iPhone|iPad/.test(ua)) {
    return 'iPhone';
  }
  if (/Android/.test(ua)) {
    return 'Android';
  }
  return 'Computer';
}

function registerPushWorker(): Promise<ServiceWorkerRegistration> {
  return navigator.serviceWorker.register('/sw.js', { updateViaCache: 'none' });
}

async function readPushState(http: HttpClient, signal?: AbortSignal): Promise<PushInfo> {
  if (typeof window === 'undefined' || typeof navigator === 'undefined') {
    return { state: 'unsupported' };
  }
  const navWithStandalone = navigator as Navigator & { standalone?: boolean };
  if (
    /iPhone|iPad|iPod/.test(navigator.userAgent) &&
    !navWithStandalone.standalone &&
    !window.matchMedia('(display-mode: standalone)').matches
  ) {
    return { state: 'home' };
  }
  if (!('serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window)) {
    return { state: 'unsupported' };
  }
  if (Notification.permission === 'denied') {
    return { state: 'blocked' };
  }
  const reg = await registerPushWorker();
  const sub = await reg.pushManager.getSubscription();
  if (!sub) {
    return { state: 'off' };
  }
  const { subscribed } = await fetchPushStatus(http, sub.endpoint, signal);
  return { state: subscribed ? 'on' : 'off', sub };
}

async function turnPushOn(http: HttpClient): Promise<void> {
  if ((await Notification.requestPermission()) !== 'granted') {
    throw new Error('Notifications weren’t allowed in this browser.');
  }
  await registerPushWorker();
  const reg = await navigator.serviceWorker.ready;
  const { key } = await fetchPushKey(http);
  const want = decodeBase64Url(key);
  let sub = await reg.pushManager.getSubscription();
  const subOpts: Partial<PushSubscriptionOptions> | undefined = sub?.options;
  const subKey = subOpts?.applicationServerKey;
  if (sub && !sameKey(subKey, want)) {
    await sub.unsubscribe().catch(() => undefined);
    sub = null;
  }
  sub ??= await reg.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: want,
  });
  await subscribePush(http, { subscription: sub.toJSON(), label: deviceLabel() });
}

async function turnPushOff(http: HttpClient, existingSub?: PushSubscription): Promise<void> {
  const sub = existingSub ?? (await (await registerPushWorker()).pushManager.getSubscription());
  if (!sub) {
    return;
  }
  await unsubscribePush(http, sub.endpoint);
  await sub.unsubscribe();
}

/* ---------- Destination Sheet ---------- */

interface DestinationSheetProps {
  open: boolean;
  index: number;
  targets: readonly ConfigNotificationTarget[];
  onSaveTargets: (next: ConfigNotificationTarget[]) => Promise<void>;
  onClose: () => void;
}

function DestinationSheetContent({
  index,
  targets,
  onSaveTargets,
  onClose,
}: Omit<DestinationSheetProps, 'open'>) {
  const confirm = useConfirm();
  const existing = index >= 0 ? targets[index] : undefined;
  const initialLevels = existing ? targetLevels(existing) : [...ALL_LEVELS];

  const [url, setUrl] = useState('');
  const [levels, setLevels] = useState<Record<LevelKey, boolean>>({
    success: initialLevels.includes('success'),
    warning: initialLevels.includes('warning'),
    error: initialLevels.includes('error'),
  });
  const [removing, setRemoving] = useState(false);
  const [removeError, setRemoveError] = useState<string | null>(null);

  const handleSubmit = async () => {
    const resolvedUrl = url.trim() || existing?.url || '';
    if (!resolvedUrl) {
      throw new Error('Enter the destination’s Apprise URL.');
    }
    const chosenLevels = LEVELS.map(([k]) => k).filter((k) => levels[k]);
    const entry: ConfigNotificationTarget = { url: resolvedUrl, levels: chosenLevels };
    const next = existing
      ? targets.map((t, idx) => (idx === index ? entry : t))
      : [...targets, entry];
    await onSaveTargets(next);
  };

  const handleRemove = async () => {
    if (!existing || removing) {
      return;
    }
    const ok = await confirm({ title: 'Remove Destination?', action: 'Remove' });
    if (!ok) {
      return;
    }
    setRemoving(true);
    setRemoveError(null);
    try {
      await onSaveTargets(targets.filter((_, idx) => idx !== index));
      onClose();
    } catch (caught: unknown) {
      setRemoving(false);
      setRemoveError(caught instanceof Error ? caught.message : String(caught));
    }
  };

  return (
    <Sheet
      open
      title={existing ? 'Destination' : 'Add Destination'}
      action={existing ? 'Save' : 'Add'}
      error={removeError}
      onClose={onClose}
      onSubmit={handleSubmit}
    >
      <div className="group">
        <Field
          name="url"
          label="URL"
          type="url"
          value={url}
          autoComplete="off"
          spellCheck={false}
          inputProps={{ autoCapitalize: 'off' }}
          placeholder={existing ? shownUrl(existing.url) : 'tgram://'}
          onChange={(e) => {
            setUrl(e.target.value);
          }}
        />
        {LEVELS.map(([k, label]) => (
          <label className="cell" key={k}>
            <span>{label}</span>
            <input
              className="switch"
              type="checkbox"
              role="switch"
              name={k}
              checked={levels[k]}
              onChange={(e) => {
                setLevels((prev) => ({ ...prev, [k]: e.target.checked }));
              }}
            />
          </label>
        ))}
      </div>
      {existing ? (
        <div className="group out">
          <button
            className="cell destructive"
            type="button"
            data-remove=""
            aria-busy={removing ? 'true' : undefined}
            aria-label={removing ? 'Removing' : undefined}
            onClick={() => {
              void handleRemove();
            }}
          >
            {removing ? <span className="spin" /> : 'Remove Destination'}
          </button>
        </div>
      ) : null}
    </Sheet>
  );
}

function DestinationSheet({ open, ...rest }: DestinationSheetProps) {
  if (!open) {
    return null;
  }
  return <DestinationSheetContent {...rest} />;
}

/* ---------- Notifications Screen ---------- */

interface MessagesFormState {
  levels: Record<LevelKey, boolean>;
  quietFrom: string;
  quietTo: string;
  events: Record<EventKey, boolean>;
}

function messagesFromConfig(n: ConfigNotifications): MessagesFormState {
  const quiet = n.quiet ?? {};
  const events = n.events ?? {};
  return {
    levels: {
      success: n.success !== false,
      warning: n.warning !== false,
      error: n.error !== false,
    },
    quietFrom: hhmm(quiet.from),
    quietTo: hhmm(quiet.to),
    events: {
      down: events['down'] !== false,
      cookies: events['cookies'] !== false,
      cdm: events['cdm'] !== false,
      precheck: events['precheck'] !== false,
      disk: events['disk'] !== false,
    },
  };
}

function messagesFromPayload(payload: UiConfigPayload): MessagesFormState {
  return messagesFromConfig(payload.config.notifications ?? {});
}

export function NotificationsScreen() {
  const runtime = useAppRuntime();
  const unit = useConfigUnit<MessagesFormState>(runtime, { fromConfig: messagesFromPayload });

  const [pushBusy, setPushBusy] = useState(false);
  const [testResults, setTestResults] = useState<Record<number, TargetTestResult>>({});
  const [destIdx, setDestIdx] = useState<number | null>(null);
  const [savingMsg, setSavingMsg] = useState(false);
  const [refusal, setRefusal] = useState<{ message: string; isConflict: boolean } | null>(null);

  const mountedRef = useRef(true);
  const editsRef = useRef(0);
  const lastPushErrRef = useRef<Error | null>(null);

  const pushQuery = useQuery<PushInfo>({ queryKey: ['notifications', 'push'] as const, queryFn: ({ signal }) => readPushState(runtime.http, signal), staleTime: 0, refetchOnMount: 'always', retry: false, refetchOnWindowFocus: false });
  const pushToggleMutation = useMutation({ mutationFn: ({ checked, sub }: { checked: boolean; sub?: PushSubscription }) => (checked ? turnPushOn(runtime.http) : turnPushOff(runtime.http, sub)) });
  const pushTestMutation = useMutation({ mutationFn: (endpoint: string) => sendPushTest(runtime.http, endpoint) });
  const testAllMutation = useMutation({ mutationFn: (urls: string[]) => testNotificationTargets(runtime.http, urls) });

  const showRefusal = useCallback((msg: string | null, isConflict = false) => {
    setRefusal(msg ? { message: msg, isConflict } : null);
    if (msg) {
      say(msg);
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    const clear = () => { editsRef.current += 1; setRefusal(null); setTestResults({}); };
    const unsubReset = runtime.registerResetHook(clear);
    const unsubRestore = runtime.registerConfigRestoreHook(clear);
    return () => {
      mountedRef.current = false;
      unsubReset();
      unsubRestore();
    };
  }, [runtime]);

  useEffect(() => {
    if (pushQuery.error && pushQuery.error !== lastPushErrRef.current) { lastPushErrRef.current = pushQuery.error; showRefusal(pushQuery.error.message, false); }
    else if (!pushQuery.error) lastPushErrRef.current = null;
  }, [pushQuery.error, showRefusal]);

  const { refetch: refetchPush } = pushQuery;
  const refreshPush = useCallback(async () => {
    const result = await refetchPush();
    if (mountedRef.current && result.error) { lastPushErrRef.current = result.error; showRefusal(result.error.message, false); }
  }, [refetchPush, showRefusal]);

  const { config, draft: msgForm } = unit;
  const push: PushInfo = pushQuery.data ?? { state: pushQuery.isError ? 'off' : '' };
  const pushTesting = pushTestMutation.isPending, testingAll = testAllMutation.isPending;

  const handlePushToggle = async (checked: boolean) => {
    if (pushBusy) {
      return;
    }
    setPushBusy(true);
    try {
      await pushToggleMutation.mutateAsync({ checked, ...(push.sub ? { sub: push.sub } : {}) });
      if (mountedRef.current) {
        showRefusal(null);
        say(checked ? 'Notifications on for this device' : 'Notifications off for this device');
      }
    } catch (caught: unknown) {
      if (mountedRef.current) {
        showRefusal(caught instanceof Error ? caught.message : String(caught));
      }
    }
    if (mountedRef.current) {
      await refreshPush();
      setPushBusy(false);
    }
  };

  const handlePushTest = async () => {
    if (pushTesting || !push.sub) {
      return;
    }
    try {
      await pushTestMutation.mutateAsync(push.sub.endpoint);
      if (mountedRef.current) {
        say('Test sent to this device');
      }
    } catch (caught: unknown) {
      if (mountedRef.current) {
        showRefusal(caught instanceof Error ? caught.message : String(caught));
        await refreshPush();
      }
    }
  };

  const handleSaveTargets = async (nextTargets: ConfigNotificationTarget[]) => {
    if (!config) {
      return;
    }
    const q = config.notifications?.quiet;
    const edits: Partial<ConfigNotifications> = {
      targets: nextTargets,
      ...(q && (q.from != null || q.to != null) ? { quiet: { from: hhmm(q.from), to: hhmm(q.to) } } : {}),
    };
    try {
      await unit.save({ unit: 'notifications', edits, preserveDraft: true });
    } catch (caught: unknown) {
      if (mountedRef.current && isConfigConflictError(caught)) showRefusal(caught instanceof Error ? caught.message : String(caught), true);
      throw caught;
    }
    if (!mountedRef.current) {
      return;
    }
    setTestResults({});
    showRefusal(null);
    say('Saved');
  };

  const handleTestAll = async () => {
    if (!config || testingAll) {
      return;
    }
    try {
      const { results } = await testAllMutation.mutateAsync((config.notifications?.targets ?? []).map((t) => t.url));
      if (!mountedRef.current) {
        return;
      }
      showRefusal(null);
      const nextMap: Record<number, TargetTestResult> = {};
      results.forEach((r, idx) => {
        nextMap[idx] = r;
      });
      setTestResults(nextMap);
      say(results.every((r) => r.ok) ? 'Test sent' : 'Some tests failed');
    } catch (caught: unknown) {
      if (mountedRef.current) {
        showRefusal(caught instanceof Error ? caught.message : String(caught));
      }
    }
  };

  const markMsgEdited = (updater: (prev: MessagesFormState) => MessagesFormState) => {
    editsRef.current += 1;
    setRefusal(null);
    unit.clearSaveError();
    unit.edit(updater);
  };

  const handleMessagesSubmit = async (event: SyntheticEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!config || !msgForm || savingMsg) {
      return;
    }
    const from = msgForm.quietFrom;
    const to = msgForm.quietTo;
    if (Boolean(from) !== Boolean(to)) {
      showRefusal('Quiet hours need both a start and an end.');
      return;
    }
    const at = editsRef.current;
    setSavingMsg(true);
    try {
      await unit.save({
        unit: 'notifications',
        edits: {
          success: msgForm.levels.success,
          warning: msgForm.levels.warning,
          error: msgForm.levels.error,
          quiet: from ? { from, to } : null,
          events: { ...msgForm.events },
        },
      });
      if (!mountedRef.current) {
        return;
      }
      showRefusal(null);
      if (editsRef.current === at) {
        say('Saved');
      }
    } catch (caught: unknown) {
      if (mountedRef.current) {
        showRefusal(caught instanceof Error ? caught.message : String(caught), isConfigConflictError(caught));
      }
    } finally {
      if (mountedRef.current) {
        setSavingMsg(false);
      }
    }
  };

  const backNav = (
    <div className="navrow">
      <Link className="back" to="/settings/automation">
        <Icon name="back" />
        Automation
      </Link>
    </div>
  );

  if (!config && unit.loadError !== null && !unit.isFetching) {
    return (
      <FailedScreen
        label="Notifications"
        title="Can’t Load Notifications"
        message={unit.loadError.message}
        onRetry={() => {
          void unit.refetch();
          void refetchPush();
        }}
      />
    );
  }

  const header = (
    <>
      {backNav}
      <div className="titlebar">
        <h1 className="large" id="view-h" tabIndex={-1}>
          Notification delivery
        </h1>
      </div>
    </>
  );

  if (unit.isPending || pushQuery.isPending || !config || !msgForm) {
    return (
      <>
        {header}
        <div className="two">
          <div>
            <div className="sec">
              <h2>This Device</h2>
            </div>
            <Skeleton rows={1} />
            <div className="sec">
              <h2>Destinations</h2>
            </div>
            <Skeleton rows={2} />
          </div>
          <div>
            <div className="sec">
              <h2>Messages</h2>
            </div>
            <Skeleton rows={3} />
          </div>
        </div>
        <span className="sr" role="status">
          Loading notifications
        </span>
      </>
    );
  }

  const targets = config.notifications?.targets ?? [];
  const pushUnavailable = PUSH_SAID[push.state];

  return (
    <>
      {header}
      <div data-refused="">
        {refusal ? <Banner tone="bad" icon="x" title="Not Done" text={refusal.message} action={refusal.isConflict ? <button className="btn sm" type="button" data-reload="" onClick={() => { window.location.reload(); }}>Reload</button> : undefined} /> : null}
      </div>

      <div className="two">
        <div>
          <section aria-labelledby="nt-d">
            <div className="sec">
              <h2 id="nt-d">This Device</h2>
            </div>
            <div className="group" data-push="">
              {pushUnavailable ? (
                <div className="cell">
                  <span>Notifications</span>
                  <span className="trail">{pushUnavailable}</span>
                </div>
              ) : (
                <>
                  <label className="cell">
                    <span>Notifications</span>
                    <input
                      className="switch"
                      type="checkbox"
                      role="switch"
                      name="push"
                      checked={push.state === 'on'}
                      disabled={pushBusy}
                      onChange={(e) => {
                        void handlePushToggle(e.target.checked);
                      }}
                    />
                  </label>
                  {push.state === 'on' ? (
                    <button
                      className="cell go"
                      type="button"
                      data-push-test=""
                      aria-busy={pushTesting ? 'true' : undefined}
                      aria-label={pushTesting ? 'Sending' : undefined}
                      onClick={() => {
                        void handlePushTest();
                      }}
                    >
                      <span>{pushTesting ? <span className="spin" /> : 'Send a Test'}</span>
                    </button>
                  ) : null}
                </>
              )}
            </div>
          </section>

          <section aria-labelledby="nt-t" data-targets="">
            <div className="sec">
              <h2 id="nt-t">Destinations</h2>
              {targets.length > 0 ? (
                <button
                  className="btn sm"
                  type="button"
                  data-test=""
                  aria-busy={testingAll ? 'true' : undefined}
                  aria-label={testingAll ? 'Testing' : undefined}
                  onClick={() => {
                    void handleTestAll();
                  }}
                >
                  {testingAll ? <span className="spin" /> : 'Test'}
                </button>
              ) : null}
            </div>
            <div className="group">
              {targets.map((t, idx) => {
                const res = testResults[idx];
                return (
                  <button
                    className="cell go"
                    type="button"
                    key={`${t.url}-${String(idx)}`}
                    data-target={String(idx)}
                    onClick={() => {
                      setDestIdx(idx);
                    }}
                  >
                    <div>
                      <div className="t ell">{shownUrl(t.url)}</div>
                      <div className="s" data-result={String(idx)}>
                        {res ? (
                          res.ok ? (
                            <span className="status ok">
                              <Glyph tone="ok" icon="check" />
                              Sent
                            </span>
                          ) : (
                            <span className="status bad">{res.error ?? 'Failed'}</span>
                          )
                        ) : (
                          whichLevels(targetLevels(t))
                        )}
                      </div>
                    </div>
                    <span className="trail">
                      <Icon name="chev" className="chev" />
                    </span>
                  </button>
                );
              })}
              <button
                className="cell go"
                type="button"
                data-target="-1"
                onClick={() => {
                  setDestIdx(-1);
                }}
              >
                <span>Add Destination</span>
                <span className="trail">
                  <Icon name="plus" />
                </span>
              </button>
            </div>
          </section>
        </div>

        <div>
          <form
            data-messages=""
            noValidate
            onSubmit={(e) => {
              void handleMessagesSubmit(e);
            }}
          >
            <section aria-labelledby="nt-m">
              <div className="sec">
                <h2 id="nt-m">Messages</h2>
              </div>
              <div className="group">
                {LEVELS.map(([k, label]) => (
                  <label className="cell" key={k}>
                    <span>{label}</span>
                    <input
                      className="switch"
                      type="checkbox"
                      role="switch"
                      name={k}
                      checked={msgForm.levels[k]}
                      onChange={(e) => {
                        const checked = e.target.checked;
                        markMsgEdited((prev) => ({
                          ...prev,
                          levels: { ...prev.levels, [k]: checked },
                        }));
                      }}
                    />
                  </label>
                ))}
              </div>
            </section>

            <section aria-labelledby="nt-q">
              <div className="sec">
                <h2 id="nt-q">Quiet Hours</h2>
              </div>
              <div className="group">
                <Field
                  name="quiet_from"
                  label="From"
                  type="time"
                  value={msgForm.quietFrom}
                  onChange={(e) => {
                    const val = e.target.value;
                    markMsgEdited((prev) => ({ ...prev, quietFrom: val }));
                  }}
                />
                <Field
                  name="quiet_to"
                  label="To"
                  type="time"
                  value={msgForm.quietTo}
                  onChange={(e) => {
                    const val = e.target.value;
                    markMsgEdited((prev) => ({ ...prev, quietTo: val }));
                  }}
                />
              </div>
            </section>

            <section aria-labelledby="nt-a">
              <div className="sec">
                <h2 id="nt-a">Alerts</h2>
              </div>
              <div className="group">
                {EVENTS.map(([k, label]) => (
                  <label className="cell" key={k}>
                    <span>{label}</span>
                    <input
                      className="switch"
                      type="checkbox"
                      role="switch"
                      name={`ev_${k}`}
                      checked={msgForm.events[k]}
                      onChange={(e) => {
                        const checked = e.target.checked;
                        markMsgEdited((prev) => ({
                          ...prev,
                          events: { ...prev.events, [k]: checked },
                        }));
                      }}
                    />
                  </label>
                ))}
              </div>
            </section>

            <div className="formfoot">
              <button
                className="btn primary"
                type="submit"
                disabled={!unit.isDirty && !savingMsg}
                aria-busy={savingMsg ? 'true' : undefined}
                aria-label={savingMsg ? 'Saving' : undefined}
              >
                {savingMsg ? <span className="spin" /> : 'Save'}
              </button>
            </div>
          </form>
        </div>
      </div>

      <DestinationSheet
        open={destIdx !== null}
        index={destIdx ?? -1}
        targets={targets}
        onSaveTargets={handleSaveTargets}
        onClose={() => {
          setDestIdx(null);
        }}
      />
    </>
  );
}
