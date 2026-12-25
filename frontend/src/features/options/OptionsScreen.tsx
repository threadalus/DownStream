import { useQuery } from '@tanstack/react-query';
import { Link } from '@tanstack/react-router';
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type SyntheticEvent,
} from 'react';
import type { ConfigServiceDefaultEntry, HttpClient } from '../../api/index';
import { useAppRuntime, useAppState } from '../../app/index';
import { useConfigUnit } from '../../query/index';
import {
  Banner,
  FailedScreen,
  Field,
  Icon,
  Skeleton,
  say,
} from '../../ui/index';
import {
  CLEAR_META,
  eeLabel,
  eeStateFromOptions,
  explicitEmptySpecs,
  fmtOpts,
  mergeOpts,
  parseOpts,
  type ExplicitEmptyMap,
  type ExplicitEmptyMode,
  type OptionSpec,
} from './explicitEmpty';

interface GlobalDraft {
  text: string;
  ee: ExplicitEmptyMap;
}

interface ServiceDraft {
  opt: string;
  ee: ExplicitEmptyMap;
  own: string;
}

interface OptionsDraft { def: GlobalDraft | null; svc: Record<string, ServiceDraft> }
const EMPTY_OPTIONS_DRAFT: OptionsDraft = { def: null, svc: {} };
const initialOptionsDraft = (): OptionsDraft => EMPTY_OPTIONS_DRAFT;
const fetchServiceOptions = (http: HttpClient, tag: string, signal?: AbortSignal) =>
  http.request<Array<{ flag: string; [key: string]: unknown }>>(`/api/services/${encodeURIComponent(tag)}`, signal ? { signal } : undefined);
const fetchServiceProfiles = (http: HttpClient, tag: string, signal?: AbortSignal) =>
  http.request<{ profiles?: string[] }>(`/api/profiles/${encodeURIComponent(tag)}`, signal ? { signal } : undefined);

interface ExplicitEmptyFieldsProps {
  prefix: 'def' | 'svc';
  values: ExplicitEmptyMap;
  specs: readonly OptionSpec[];
  onChangeMode: (flag: string, mode: ExplicitEmptyMode) => void;
  onChangeValue: (flag: string, val: string) => void;
}

function ExplicitEmptyControls({
  prefix,
  values,
  specs,
  onChangeMode,
  onChangeValue,
}: ExplicitEmptyFieldsProps) {
  const inputRefs = useRef<Record<string, HTMLInputElement | null>>({});

  if (specs.length === 0) {
    return null;
  }

  return (
    <>
      {specs.map((spec) => {
        const key = spec.flag.slice(2);
        const id = `ee-${prefix}-${key}`;
        const label = eeLabel(spec.flag);
        const placeholder = CLEAR_META[spec.flag]?.[1] ?? '';
        const cur = values[spec.flag] ?? { mode: 'inherit', val: '' };
        const isCustom = cur.mode === 'custom';

        return (
          <div className="fcell" data-ee={spec.flag} key={spec.flag}>
            <label htmlFor={`${id}-m`}>{label}</label>
            <select
              className="field"
              id={`${id}-m`}
              name={`${prefix}_m_${key}`}
              data-ee-mode={spec.flag}
              value={cur.mode}
              onChange={(e) => {
                const nextMode = e.target.value as ExplicitEmptyMode;
                onChangeMode(spec.flag, nextMode);
                if (nextMode === 'custom') {
                  queueMicrotask(() => {
                    inputRefs.current[spec.flag]?.focus();
                  });
                }
              }}
            >
              <option value="inherit">Inherit default</option>
              <option value="clear">Clear (empty)</option>
              <option value="custom">Custom</option>
            </select>
            <input
              ref={(el) => {
                inputRefs.current[spec.flag] = el;
              }}
              className="field"
              id={`${id}-v`}
              name={`${prefix}_v_${key}`}
              data-ee-val={spec.flag}
              aria-label={`${label} value`}
              value={cur.val}
              placeholder={placeholder}
              hidden={!isCustom}
              disabled={!isCustom}
              onChange={(e) => {
                onChangeValue(spec.flag, e.target.value);
              }}
            />
          </div>
        );
      })}
    </>
  );
}

export function OptionsScreen() {
  const runtime = useAppRuntime();
  const { state: appState } = useAppState();
  const unit = useConfigUnit<OptionsDraft>(runtime, { fromConfig: initialOptionsDraft });

  const [tag, setTag] = useState('');
  const [validationError, setValidationError] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const screenRevRef = useRef(0);
  const defRevRef = useRef(0);
  const svcRevRef = useRef<Record<string, number>>({});

  useEffect(() => {
    mountedRef.current = true;
    const clear = () => { screenRevRef.current += 1; defRevRef.current += 1; svcRevRef.current = {}; setValidationError(null); };
    const unsubReset = runtime.registerResetHook(clear);
    const unsubRestore = runtime.registerConfigRestoreHook(clear);
    return () => {
      mountedRef.current = false;
      unsubReset();
      unsubRestore();
    };
  }, [runtime]);

  const { data, config, draft } = unit;

  const svc = useCallback(
    (t: string) => data?.service_names[t] ?? appState?.service_names?.[t] ?? t,
    [appState?.service_names, data?.service_names],
  );

  const eeSpecs = useMemo(() => {
    const raw =
      data && data.dl_options.length > 0
        ? data.dl_options
        : (appState as { dl_options?: unknown[] } | undefined)?.dl_options;
    return explicitEmptySpecs(raw);
  }, [appState, data]);

  const skipFlags = useMemo(() => new Set(eeSpecs.map((s) => s.flag)), [eeSpecs]);

  const serviceOptionsQuery = useQuery({ queryKey: ['options', 'service-options', tag] as const, queryFn: ({ signal }) => fetchServiceOptions(runtime.http, tag, signal), enabled: Boolean(tag), retry: false, refetchOnWindowFocus: false });
  const serviceProfilesQuery = useQuery({ queryKey: ['options', 'service-profiles', tag] as const, queryFn: ({ signal }) => fetchServiceProfiles(runtime.http, tag, signal), enabled: Boolean(tag), retry: false, refetchOnWindowFocus: false });
  const hints = useMemo(() => ({
    flags: tag && Array.isArray(serviceOptionsQuery.data) ? serviceOptionsQuery.data.slice(0, 10).map((o) => o.flag) : [],
    profiles: tag ? (serviceProfilesQuery.data?.profiles ?? []) : [],
  }), [serviceOptionsQuery.data, serviceProfilesQuery.data, tag]);

  const services = useMemo(() => {
    const fromState = (appState as { services?: string[] } | undefined)?.services ?? [];
    const fromConfig = Object.keys(config?.service_defaults ?? {});
    return [...new Set([...fromState, ...(data?.services ?? []), ...fromConfig])].sort((a, b) =>
      svc(a).localeCompare(svc(b)),
    );
  }, [appState, config?.service_defaults, data?.services, svc]);

  // Derived current displayed values (reading from draft if edited, otherwise from saved config)
  const draftDef = draft?.def ?? null;
  const currentDefText = draftDef ? draftDef.text : fmtOpts(config?.defaults, skipFlags);
  const currentDefEe = useMemo(
    () => (draftDef ? draftDef.ee : eeStateFromOptions(config?.defaults, eeSpecs)),
    [config?.defaults, draftDef, eeSpecs],
  );

  const curSvcConfig: ConfigServiceDefaultEntry = (tag && config?.service_defaults?.[tag]) || {
    options: {},
    service_options: {},
  };
  const activeSvcDraft = tag ? draft?.svc[tag] : undefined;
  const currentSvcOpt = activeSvcDraft
    ? activeSvcDraft.opt
    : fmtOpts(curSvcConfig.options, skipFlags);
  const currentSvcEe = useMemo(
    () =>
      activeSvcDraft
        ? activeSvcDraft.ee
        : eeStateFromOptions(curSvcConfig.options, eeSpecs),
    [activeSvcDraft, curSvcConfig.options, eeSpecs],
  );
  const currentSvcOwn = activeSvcDraft
    ? activeSvcDraft.own
    : fmtOpts(curSvcConfig.service_options);

  const updateDef = (updater: (prev: GlobalDraft) => GlobalDraft) => {
    screenRevRef.current += 1; defRevRef.current += 1; setValidationError(null); unit.clearSaveError();
    unit.edit((prev) => ({ ...prev, def: updater(prev.def ?? { text: fmtOpts(config?.defaults, skipFlags), ee: eeStateFromOptions(config?.defaults, eeSpecs) }) }));
  };
  const updateSvc = (targetTag: string, updater: (prev: ServiceDraft) => ServiceDraft) => {
    screenRevRef.current += 1; svcRevRef.current[targetTag] = (svcRevRef.current[targetTag] ?? 0) + 1; setValidationError(null); unit.clearSaveError();
    unit.edit((prev) => {
      const savedEntry = config?.service_defaults?.[targetTag];
      const base = prev.svc[targetTag] ?? { opt: fmtOpts(savedEntry?.options, skipFlags), ee: eeStateFromOptions(savedEntry?.options, eeSpecs), own: fmtOpts(savedEntry?.service_options) };
      return { ...prev, svc: { ...prev.svc, [targetTag]: updater(base) } };
    });
  };

  const handleSubmit = async (event: SyntheticEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!config || !draft || !unit.isDirty || unit.isSaving) {
      return;
    }
    const screenSent = screenRevRef.current;
    const defSent = defRevRef.current;
    const svcSent = { ...svcRevRef.current };
    const snapDef = draft.def;
    const snapSvcEntries = Object.entries(draft.svc);
    setValidationError(null);
    unit.clearSaveError();
    const units: Record<string, unknown> = {};
    try {
      if (snapDef !== null) units['defaults'] = mergeOpts(snapDef.text, snapDef.ee, eeSpecs);
      if (snapSvcEntries.length > 0) {
        const nextMap: Record<string, ConfigServiceDefaultEntry> = {};
        for (const [t, d] of snapSvcEntries) {
          const prev = config.service_defaults?.[t] ?? {};
          nextMap[t] = {
            ...prev,
            options: mergeOpts(d.opt, d.ee, eeSpecs),
            service_options: parseOpts(d.own),
          };
        }
        units['service_defaults'] = nextMap;
      }
    } catch (caught: unknown) {
      const msg = caught instanceof Error ? caught.message : String(caught);
      setValidationError(msg);
      say(msg);
      return;
    }
    if (Object.keys(units).length === 0) return;
    try {
      await unit.save({ units });
      if (!mountedRef.current) {
        return;
      }
      if (screenRevRef.current !== screenSent) {
        const pruneDef = snapDef !== null && defRevRef.current === defSent;
        const pruneSet = new Set(snapSvcEntries.map(([t]) => t).filter((t) => (svcRevRef.current[t] ?? 0) === (svcSent[t] ?? 0)));
        if (pruneDef || pruneSet.size > 0) {
          unit.edit((prev) => ({ def: pruneDef ? null : prev.def, svc: Object.fromEntries(Object.entries(prev.svc).filter(([k]) => !pruneSet.has(k))) }));
        }
      }
      say('Saved');
    } catch (caught: unknown) {
      if (!mountedRef.current) {
        return;
      }
      const msg = caught instanceof Error ? caught.message : String(caught);
      say(msg);
    }
  };

  const backNav = (
    <div className="navrow">
      <Link className="back" to="/settings/downloads">
        <Icon name="back" />
        Downloads
      </Link>
    </div>
  );

  if (!config && unit.loadError !== null && !unit.isFetching) {
    return (
      <>
        {backNav}
        <FailedScreen
          label="Download Options"
          title="Can’t Load Options"
          message={unit.loadError.message}
          onRetry={() => {
            void unit.refetch();
          }}
        />
      </>
    );
  }

  const header = (
    <>
      {backNav}
      <div className="titlebar pg">
        <h1 className="large" id="view-h" tabIndex={-1}>
          Download Options
        </h1>
        <button
          className="btn primary"
          type="submit"
          form="f-opts"
          disabled={!unit.isDirty || unit.isSaving}
          aria-busy={unit.isSaving ? 'true' : undefined}
          aria-label={unit.isSaving ? 'Saving' : undefined}
        >
          {unit.isSaving ? <span className="spin" /> : 'Save'}
        </button>
      </div>
    </>
  );

  if (unit.isPending || !config || !draft) {
    return (
      <>
        {header}
        <Skeleton rows={3} />
        <span className="sr" role="status">
          Loading download options
        </span>
      </>
    );
  }

  const hasHints = hints.flags.length > 0 || hints.profiles.length > 0;
  const errorText = validationError ?? unit.saveError?.message ?? null;
  const showReload = validationError === null && unit.isConflict;

  return (
    <>
      {header}
      <div data-refused="">
        {errorText ? <Banner tone="bad" icon="x" title="Not Saved" text={errorText} action={showReload ? <button className="btn sm" type="button" data-reload="" onClick={() => { window.location.reload(); }}>Reload</button> : undefined} /> : null}
      </div>
      <form
        id="f-opts"
        className="two"
        noValidate
        onSubmit={(e) => {
          void handleSubmit(e);
        }}
      >
        <div>
          <section aria-labelledby="opt-g">
            <div className="sec">
              <h2 id="opt-g">Global Defaults</h2>
            </div>
            <div className="group">
              <Field
                name="defaults"
                label="Download Options (--flag value, one per line)"
                type="textarea"
                value={currentDefText}
                placeholder={'--quality 1080\n--best-available'}
                onChange={(e) => {
                  const val = e.target.value;
                  updateDef((prev) => ({ ...prev, text: val }));
                }}
              />
              <ExplicitEmptyControls
                prefix="def"
                values={currentDefEe}
                specs={eeSpecs}
                onChangeMode={(flag, mode) => {
                  updateDef((prev) => ({
                    ...prev,
                    ee: {
                      ...prev.ee,
                      [flag]: { mode, val: prev.ee[flag]?.val ?? '' },
                    },
                  }));
                }}
                onChangeValue={(flag, val) => {
                  updateDef((prev) => ({
                    ...prev,
                    ee: {
                      ...prev.ee,
                      [flag]: { mode: prev.ee[flag]?.mode ?? 'custom', val },
                    },
                  }));
                }}
              />
            </div>
          </section>
        </div>

        <div>
          <section aria-labelledby="opt-s">
            <div className="sec">
              <h2 id="opt-s">Per-Service Options</h2>
            </div>
            <div className="group">
              <div className="fcell">
                <label htmlFor="opt-svc">Service</label>
                <select
                  className="field"
                  id="opt-svc"
                  name="service"
                  value={tag}
                  onChange={(e) => {
                    setTag(e.target.value);
                  }}
                >
                  <option value="">Choose a service</option>
                  {services.map((t) => (
                    <option key={t} value={t}>
                      {svc(t)}
                    </option>
                  ))}
                </select>
              </div>
              {tag ? (
                <>
                  <Field
                    name="svc_options"
                    label={`${svc(tag)} Download Options`}
                    type="textarea"
                    value={currentSvcOpt}
                    onChange={(e) => {
                      const val = e.target.value;
                      updateSvc(tag, (prev) => ({ ...prev, opt: val }));
                    }}
                  />
                  <ExplicitEmptyControls
                    prefix="svc"
                    values={currentSvcEe}
                    specs={eeSpecs}
                    onChangeMode={(flag, mode) => {
                      updateSvc(tag, (prev) => ({
                        ...prev,
                        ee: {
                          ...prev.ee,
                          [flag]: { mode, val: prev.ee[flag]?.val ?? '' },
                        },
                      }));
                    }}
                    onChangeValue={(flag, val) => {
                      updateSvc(tag, (prev) => ({
                        ...prev,
                        ee: {
                          ...prev.ee,
                          [flag]: { mode: prev.ee[flag]?.mode ?? 'custom', val },
                        },
                      }));
                    }}
                  />
                  <Field
                    name="svc_own"
                    label={`${svc(tag)} Service Options`}
                    type="textarea"
                    value={currentSvcOwn}
                    onChange={(e) => {
                      const val = e.target.value;
                      updateSvc(tag, (prev) => ({ ...prev, own: val }));
                    }}
                  />
                  <div className="opt-hints" hidden={!hasHints}>
                    {hints.flags.length > 0 ? (
                      <>
                        Service flags:{' '}
                        {hints.flags.map((f, idx) => (
                          <span key={f}>
                            {idx > 0 ? ', ' : null}
                            <code>{f}</code>
                          </span>
                        ))}
                      </>
                    ) : null}
                    {hints.flags.length > 0 && hints.profiles.length > 0 ? <br /> : null}
                    {hints.profiles.length > 0 ? (
                      <>
                        Profiles:{' '}
                        {hints.profiles.map((p, idx) => (
                          <span key={p}>
                            {idx > 0 ? ', ' : null}
                            <code>{p}</code>
                          </span>
                        ))}
                      </>
                    ) : null}
                  </div>
                </>
              ) : (
                <div className="cell">
                  <span className="quiet">Pick a service to override its flags</span>
                </div>
              )}
            </div>
          </section>
        </div>
      </form>
    </>
  );
}
