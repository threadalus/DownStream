import { Link } from '@tanstack/react-router';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type SyntheticEvent } from 'react';
import {
  HttpError,
  type ConfigBackupsInfo,
  type ConfigOffsiteStatus,
  type ConfigSettings,
  type HttpClient,
  type UiConfigPayload,
} from '../../api/index';
import { useAppRuntime } from '../../app/index';
import { isConfigConflictError, queryKeys, useConfigUnit, useSensitiveMutation, type StatePayload } from '../../query/index';
import {
  Banner,
  FailedScreen,
  Field,
  Glyph,
  Icon,
  PasswordSheet,
  Skeleton,
  day,
  say,
  size,
  time,
  when,
} from '../../ui/index';

const OFFSITE_FIELDS = [
  'backup_remote_url',
  'backup_remote_user',
  'backup_remote_secret',
  'backup_remote_bucket',
  'backup_remote_region',
  'backup_passphrase',
] as const;

const SECRET_FIELDS = new Set<string>(['backup_remote_secret', 'backup_passphrase']);

type DownloadBackupRequest = { password: string; name: string };
type DownloadBackupResponse = { name: string; text: string };
type SaveOffsiteBackupRequest = { password: string; settings: Record<string, string> };
type SaveOffsiteBackupResponse = { settings: ConfigSettings; sent: ConfigOffsiteStatus };

const downloadBackupFile = (http: HttpClient, body: DownloadBackupRequest) =>
  http.request<DownloadBackupResponse>('/api/backups/download', { method: 'POST', body });
const saveOffsiteBackup = (http: HttpClient, body: SaveOffsiteBackupRequest) =>
  http.request<SaveOffsiteBackupResponse>('/api/backup/offsite', { method: 'POST', body });

interface OffsiteFormValues {
  backup_remote: string;
  backup_remote_url: string;
  backup_remote_user: string;
  backup_remote_secret: string;
  backup_remote_bucket: string;
  backup_remote_region: string;
  backup_passphrase: string;
}

function toStr(value: unknown): string {
  if (typeof value === 'string') {
    return value;
  }
  if (typeof value === 'number') {
    return String(value);
  }
  return '';
}

function offsiteFormForKind(settings: ConfigSettings, kind: string): OffsiteFormValues {
  const same = kind === (settings.backup_remote ?? '');
  return {
    backup_remote: kind,
    backup_remote_url: same ? (settings.backup_remote_url ?? '') : '',
    backup_remote_user: same ? (settings.backup_remote_user ?? '') : '',
    backup_remote_secret: '',
    backup_remote_bucket: same ? (settings.backup_remote_bucket ?? '') : '',
    backup_remote_region: same ? (settings.backup_remote_region ?? '') : '',
    backup_passphrase: '',
  };
}

type BackupPasswordPrompt =
  | {
      kind: 'offsite';
      title: string;
      action: string;
      settings: Record<string, string>;
    }
  | {
      kind: 'download';
      filename: string;
    };

export function BackupsScreen() {
  const runtime = useAppRuntime();
  const unit = useConfigUnit(runtime);

  const [refusal, setRefusal] = useState<{ message: string; isConflict: boolean } | null>(null);

  // Automatic form uses uncontrolled inputs with saved-baseline sync so browser
  // :invalid / badInput (e.g. typing "-" or "3.5") works identically to native HTML.
  const [autoDirty, setAutoDirty] = useState(false);
  const [autoFormKey, setAutoFormKey] = useState(0);
  const [offDraft, setOffDraft] = useState<OffsiteFormValues | null>(null);
  const [pwPrompt, setPwPrompt] = useState<BackupPasswordPrompt | null>(null);

  const mountedRef = useRef(true);
  const autoFormRef = useRef<HTMLFormElement | null>(null);
  const everyInputRef = useRef<HTMLInputElement | null>(null);
  const keepInputRef = useRef<HTMLInputElement | null>(null);
  const refusedRef = useRef<HTMLDivElement | null>(null);
  const focusedRefusal = useRef<typeof refusal>(null);

  const downloadMutation = useSensitiveMutation((body: DownloadBackupRequest) => downloadBackupFile(runtime.http, body));
  const offsiteMutation = useSensitiveMutation((body: SaveOffsiteBackupRequest) => saveOffsiteBackup(runtime.http, body));

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    const clearLocalState = () => {
      setOffDraft(null);
      setAutoDirty(false);
      setRefusal(null);
      setAutoFormKey((n) => n + 1);
    };
    const unsubReset = runtime.registerResetHook(clearLocalState);
    const unsubRestore = runtime.registerConfigRestoreHook(clearLocalState);
    return () => {
      unsubReset();
      unsubRestore();
    };
  }, [runtime]);

  const showRefusal = (msg: string | null, isConflict = false) => {
    setRefusal(msg ? { message: msg, isConflict } : null);
    if (msg) say(msg);
  };

  useLayoutEffect(() => {
    if (!refusal || pwPrompt || focusedRefusal.current === refusal) return;
    focusedRefusal.current = refusal;
    refusedRef.current?.querySelector<HTMLElement>('.callout')?.focus();
  }, [refusal, pwPrompt]);

  const config = unit.config;
  const settings: ConfigSettings = useMemo(() => config?.settings ?? {}, [config]);
  const backupsData = unit.data?.backups;
  const backupsError = backupsData && 'error' in backupsData ? backupsData.error : null;
  const backups: ConfigBackupsInfo | null =
    backupsData && !('error' in backupsData) ? backupsData : null;

  const autoBaseline = useMemo(
    () => ({
      every: settings.backup_every_days ? String(settings.backup_every_days) : '',
      keep: settings.backup_keep != null ? String(settings.backup_keep) : '',
    }),
    [settings.backup_every_days, settings.backup_keep],
  );

  useEffect(() => {
    if (autoDirty) {
      return;
    }
    if (everyInputRef.current && everyInputRef.current.value !== autoBaseline.every) {
      everyInputRef.current.value = autoBaseline.every;
    }
    if (keepInputRef.current && keepInputRef.current.value !== autoBaseline.keep) {
      keepInputRef.current.value = autoBaseline.keep;
    }
  }, [autoBaseline.every, autoBaseline.keep, autoDirty]);

  const serverOffForm = useMemo(
    () => offsiteFormForKind(settings, settings.backup_remote ?? ''),
    [settings],
  );
  const offForm = offDraft ?? serverOffForm;
  const setOffForm = (next: OffsiteFormValues | ((prev: OffsiteFormValues) => OffsiteFormValues)) => {
    setOffDraft((prev) => (typeof next === 'function' ? next(prev ?? serverOffForm) : next));
  };

  const checkAutoDirty = useCallback(
    (baseline = autoBaseline) => {
      const everyEl = everyInputRef.current;
      const keepEl = keepInputRef.current;
      if (!everyEl || !keepEl) {
        return false;
      }
      const everyChanged =
        everyEl.value !== baseline.every || everyEl.validity.badInput;
      const keepChanged =
        keepEl.value !== baseline.keep || keepEl.validity.badInput;
      return everyChanged || keepChanged;
    },
    [autoBaseline],
  );

  const isOffDirty = Boolean(
    config &&
      (offForm.backup_remote !== (settings.backup_remote ?? '') ||
        OFFSITE_FIELDS.some((k) => {
          const baseVal = SECRET_FIELDS.has(k) ? '' : toStr(settings[k]);
          return offForm[k] !== baseVal;
        })),
  );

  const handleAutoSubmit = async (event: SyntheticEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!config || unit.isSaving) {
      return;
    }
    const form = autoFormRef.current;
    const wrong = form?.querySelector<HTMLInputElement>(':invalid') ?? null;
    if (wrong) {
      const labelText = wrong.labels?.[0]?.textContent ?? wrong.name;
      showRefusal(`${labelText} takes a whole number from ${wrong.min} to ${wrong.max}.`, false);
      return;
    }
    const everyStr = everyInputRef.current?.value ?? '';
    const keepStr = keepInputRef.current?.value ?? '';
    try {
      await unit.save({
        unit: 'settings',
        edits: {
          backup_every_days: Number(everyStr),
          backup_keep: Number(keepStr),
        },
      });
      if (!mountedRef.current) {
        return;
      }
      const nextBaseline = { every: everyStr, keep: keepStr };
      showRefusal(null);
      say('Saved');
      setAutoDirty(checkAutoDirty(nextBaseline));
    } catch (caught: unknown) {
      if (!mountedRef.current) {
        return;
      }
      const msg = caught instanceof Error ? caught.message : String(caught);
      showRefusal(msg, isConfigConflictError(caught));
    }
  };

  const handleOffsiteSubmit = (event: SyntheticEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!isOffDirty) {
      return;
    }
    const payload: Record<string, string> = {
      backup_remote: offForm.backup_remote,
      backup_remote_url: offForm.backup_remote_url,
      backup_remote_user: offForm.backup_remote_user,
      backup_remote_secret: offForm.backup_remote_secret,
      backup_remote_bucket: offForm.backup_remote_bucket,
      backup_remote_region: offForm.backup_remote_region,
      backup_passphrase: offForm.backup_passphrase,
    };
    setPwPrompt({
      kind: 'offsite',
      title: offForm.backup_remote ? 'Save and Send a Backup' : 'Save Offsite',
      action: offForm.backup_remote ? 'Save and Send' : 'Save',
      settings: payload,
    });
  };

  const handleSendNow = () => {
    if (!config) {
      return;
    }
    const payload: Record<string, string> = {
      backup_remote: settings.backup_remote ?? '',
    };
    for (const k of OFFSITE_FIELDS) {
      payload[k] = SECRET_FIELDS.has(k) ? '' : toStr(settings[k]);
    }
    setPwPrompt({
      kind: 'offsite',
      title: 'Send a Backup',
      action: 'Send',
      settings: payload,
    });
  };

  const handlePasswordConfirm = async (password: string) => {
    if (!pwPrompt) {
      return;
    }
    if (pwPrompt.kind === 'download') {
      const { name, text } = await downloadMutation.mutateAsync({
        password,
        name: pwPrompt.filename,
      });
      const url = URL.createObjectURL(new Blob([text], { type: 'application/yaml' }));
      const link = document.createElement('a');
      link.href = url;
      link.download = name;
      link.click();
      globalThis.setTimeout(() => {
        URL.revokeObjectURL(url);
      }, 1000);
      return;
    }

    // Offsite save / send
    try {
      const answer = await offsiteMutation.mutateAsync({ password, settings: pwPrompt.settings });
      runtime.queryClient.setQueryData<UiConfigPayload | undefined>(queryKeys.config, (prev) =>
        prev
          ? {
              ...prev,
              config: { ...prev.config, settings: answer.settings },
              backups: 'error' in prev.backups ? prev.backups : { ...prev.backups, offsite: answer.sent },
            }
          : prev,
      );
      runtime.queryClient.setQueryData<StatePayload | undefined>(queryKeys.state, (prev) =>
        prev?.config ? { ...prev, config: { ...prev.config, settings: answer.settings } } : prev,
      );
      if (mountedRef.current) {
        setOffDraft(null);
        showRefusal(null);
        say(!pwPrompt.settings['backup_remote'] ? 'Saved' : answer.sent.ok ? 'Saved and sent' : (answer.sent.error ?? 'Failed'));
      }
      await Promise.all([
        runtime.invalidateQueries({ queryKey: queryKeys.config, exact: true }),
        runtime.invalidateQueries({ queryKey: queryKeys.state, exact: true }),
      ]);
    } catch (caught: unknown) {
      if (caught instanceof HttpError && caught.status === 400 && mountedRef.current) {
        showRefusal(caught.message, false);
        return;
      }
      throw caught;
    }
  };

  const backNav = (
    <div className="navrow">
      <Link className="back" to="/settings/maintenance">
        <Icon name="back" />
        Maintenance
      </Link>
    </div>
  );

  const fatalError = backupsError ?? (!config ? (unit.loadError?.message ?? null) : null);

  if (fatalError !== null && !unit.isFetching) {
    return (
      <FailedScreen
        label="Backups"
        title="Can’t Load Backups"
        message={fatalError}
        onRetry={() => {
          void unit.refetch();
        }}
      />
    );
  }

  const header = (
    <>
      {backNav}
      <div className="titlebar">
        <h1 className="large" id="view-h" tabIndex={-1}>
          Backups
        </h1>
      </div>
    </>
  );

  if (unit.isPending || !config || !backups) {
    return (
      <>
        {header}
        <div className="two">
          <div>
            <div className="sec">
              <h2>Automatic</h2>
            </div>
            <Skeleton rows={2} />
            <div className="sec">
              <h2>Offsite</h2>
            </div>
            <Skeleton rows={3} />
          </div>
          <div>
            <div className="sec">
              <h2>Saved</h2>
            </div>
            <Skeleton rows={3} />
          </div>
        </div>
        <span className="sr" role="status">
          Loading backups
        </span>
      </>
    );
  }

  const s = settings;
  const savedKind = s.backup_remote ?? '';
  const off = backups.offsite ?? {};
  const sameKind = offForm.backup_remote === savedKind;
  const savedList = backups.saved;

  return (
    <>
      {header}
      <div data-refused="" ref={refusedRef}>
        {refusal ? (
          <Banner
            tone="bad"
            icon="x"
            title="Not Saved"
            text={refusal.message}
            action={
              refusal.isConflict ? (
                <button
                  type="button"
                  className="btn sm"
                  data-reload=""
                  onClick={() => {
                    window.location.reload();
                  }}
                >
                  Reload
                </button>
              ) : undefined
            }
          />
        ) : null}
      </div>

      <div className="two">
        <div>
          <form
            key={autoFormKey}
            ref={autoFormRef}
            data-auto=""
            aria-labelledby="bk-a"
            noValidate
            onSubmit={(e) => {
              void handleAutoSubmit(e);
            }}
          >
            <div className="sec">
              <h2 id="bk-a">Automatic</h2>
            </div>
            <div className="group">
              <div className="cell">
                <label htmlFor="bk-backup_every_days">Every</label>
                <span className="numin">
                  <input
                    ref={everyInputRef}
                    className="field"
                    id="bk-backup_every_days"
                    name="backup_every_days"
                    type="number"
                    inputMode="numeric"
                    min={0}
                    max={30}
                    defaultValue={autoBaseline.every}
                    placeholder="Never"
                    onInput={() => {
                      setAutoDirty(checkAutoDirty());
                    }}
                  />
                  <span className="unit">days</span>
                </span>
              </div>
              <div className="cell">
                <label htmlFor="bk-backup_keep">Keep</label>
                <span className="numin">
                  <input
                    ref={keepInputRef}
                    className="field"
                    id="bk-backup_keep"
                    name="backup_keep"
                    type="number"
                    inputMode="numeric"
                    min={1}
                    max={365}
                    defaultValue={autoBaseline.keep}
                    onInput={() => {
                      setAutoDirty(checkAutoDirty());
                    }}
                  />
                  <span className="unit">backups</span>
                </span>
              </div>
            </div>
            <div className="formfoot">
              <button
                className="btn primary"
                type="submit"
                disabled={!autoDirty || unit.isSaving}
                aria-busy={unit.isSaving ? 'true' : undefined}
                aria-label={unit.isSaving ? 'Saving' : undefined}
              >
                {unit.isSaving ? <span className="spin" /> : 'Save'}
              </button>
            </div>
          </form>

          <form
            data-offsite=""
            aria-labelledby="bk-o"
            noValidate
            onSubmit={handleOffsiteSubmit}
          >
            <div className="sec">
              <h2 id="bk-o">Offsite</h2>
              {savedKind ? (
                !off.at ? (
                  <span className="status">Nothing Sent Yet</span>
                ) : off.ok ? (
                  <span className="status ok">
                    <Glyph tone="ok" icon="check" />
                    Sent {when(off.at)}
                  </span>
                ) : (
                  <span className="status bad">
                    <Glyph tone="bad" icon="x" />
                    Failed {when(off.at)}
                  </span>
                )
              ) : null}
            </div>

            {savedKind && off.at && !off.ok ? (
              <div className="group callout">
                <div className="inline-err">
                  <Icon name="alert" />
                  <span>{off.error ?? ''}</span>
                </div>
                <button
                  type="button"
                  className="cell go"
                  data-send=""
                  onClick={handleSendNow}
                >
                  <span>Send a Backup Now</span>
                  <span className="trail">
                    <Icon name="chev" className="chev" />
                  </span>
                </button>
              </div>
            ) : null}

            <div className="group">
              <fieldset className="fcell">
                <legend>Send To</legend>
                <div className="seg three">
                  {(
                    [
                      ['', 'Off'],
                      ['webdav', 'WebDAV'],
                      ['s3', 'S3'],
                    ] as const
                  ).map(([val, label]) => (
                    <label key={val || 'off'}>
                      <input
                        type="radio"
                        name="backup_remote"
                        value={val}
                        checked={offForm.backup_remote === val}
                        onChange={() => {
                          setOffForm(offsiteFormForKind(s, val));
                        }}
                      />
                      {label}
                    </label>
                  ))}
                </div>
              </fieldset>

              {offForm.backup_remote === 's3' ? (
                <>
                  <Field
                    name="backup_remote_url"
                    label="Endpoint"
                    type="url"
                    value={offForm.backup_remote_url}
                    placeholder="https://"
                    autoComplete="off"
                    spellCheck={false}
                    inputProps={{ autoCapitalize: 'off' }}
                    onChange={(e) => {
                      setOffForm((prev) => ({ ...prev, backup_remote_url: e.target.value }));
                    }}
                  />
                  <Field
                    name="backup_remote_bucket"
                    label="Bucket"
                    value={offForm.backup_remote_bucket}
                    autoComplete="off"
                    spellCheck={false}
                    inputProps={{ autoCapitalize: 'off' }}
                    onChange={(e) => {
                      setOffForm((prev) => ({ ...prev, backup_remote_bucket: e.target.value }));
                    }}
                  />
                  <Field
                    name="backup_remote_region"
                    label="Region"
                    value={offForm.backup_remote_region}
                    placeholder="us-east-1"
                    autoComplete="off"
                    spellCheck={false}
                    inputProps={{ autoCapitalize: 'off' }}
                    onChange={(e) => {
                      setOffForm((prev) => ({ ...prev, backup_remote_region: e.target.value }));
                    }}
                  />
                  <Field
                    name="backup_remote_user"
                    label="Access Key"
                    value={offForm.backup_remote_user}
                    autoComplete="off"
                    spellCheck={false}
                    inputProps={{ autoCapitalize: 'off' }}
                    onChange={(e) => {
                      setOffForm((prev) => ({ ...prev, backup_remote_user: e.target.value }));
                    }}
                  />
                  <Field
                    name="backup_remote_secret"
                    label="Secret Key"
                    type="password"
                    value={offForm.backup_remote_secret}
                    {...(sameKind && s.backup_remote_secret_set ? { placeholder: '••••••••••' } : {})}
                    autoComplete="off"
                    spellCheck={false}
                    inputProps={{ autoCapitalize: 'off' }}
                    onChange={(e) => {
                      setOffForm((prev) => ({ ...prev, backup_remote_secret: e.target.value }));
                    }}
                  />
                </>
              ) : offForm.backup_remote ? (
                <>
                  <Field
                    name="backup_remote_url"
                    label="Folder URL"
                    type="url"
                    value={offForm.backup_remote_url}
                    placeholder="https://"
                    autoComplete="off"
                    spellCheck={false}
                    inputProps={{ autoCapitalize: 'off' }}
                    onChange={(e) => {
                      setOffForm((prev) => ({ ...prev, backup_remote_url: e.target.value }));
                    }}
                  />
                  <Field
                    name="backup_remote_user"
                    label="User"
                    value={offForm.backup_remote_user}
                    autoComplete="off"
                    spellCheck={false}
                    inputProps={{ autoCapitalize: 'off' }}
                    onChange={(e) => {
                      setOffForm((prev) => ({ ...prev, backup_remote_user: e.target.value }));
                    }}
                  />
                  <Field
                    name="backup_remote_secret"
                    label="Password"
                    type="password"
                    value={offForm.backup_remote_secret}
                    {...(sameKind && s.backup_remote_secret_set ? { placeholder: '••••••••••' } : {})}
                    autoComplete="off"
                    spellCheck={false}
                    inputProps={{ autoCapitalize: 'off' }}
                    onChange={(e) => {
                      setOffForm((prev) => ({ ...prev, backup_remote_secret: e.target.value }));
                    }}
                  />
                </>
              ) : null}

              {offForm.backup_remote ? (
                <Field
                  name="backup_passphrase"
                  label="Passphrase"
                  type="password"
                  value={offForm.backup_passphrase}
                  {...(s.backup_passphrase_set ? { placeholder: '••••••••••' } : {})}
                  autoComplete="off"
                  onChange={(e) => {
                    setOffForm((prev) => ({ ...prev, backup_passphrase: e.target.value }));
                  }}
                />
              ) : null}
            </div>
            <div className="formfoot">
              <button className="btn primary" type="submit" disabled={!isOffDirty}>
                {offForm.backup_remote ? 'Save and Send' : 'Save'}
              </button>
            </div>
          </form>
        </div>

        <div>
          <section aria-labelledby="bk-s">
            <div className="sec">
              <h2 id="bk-s">
                Saved <span className="n num">{savedList.length}</span>
              </h2>
            </div>
            <div className="group">
              {savedList.length > 0 ? (
                savedList.map((b) => (
                  <div className="cell" key={b.name}>
                    <div>
                      <div className="t num">
                        {day(b.at)} · {time(b.at)}
                      </div>
                      <div className="s mt bkname">{b.name}</div>
                    </div>
                    <span className="trail">
                      <span className="num quiet">{size(b.size)}</span>
                      <button
                        type="button"
                        className="btn sm"
                        data-download={b.name}
                        aria-label={`Download the backup of ${day(b.at)} ${time(b.at)}`}
                        onClick={() => {
                          setPwPrompt({ kind: 'download', filename: b.name });
                        }}
                      >
                        Download
                      </button>
                    </span>
                  </div>
                ))
              ) : (
                <div className="cell">
                  <span className="quiet">No Backups Yet</span>
                </div>
              )}
            </div>
          </section>
        </div>
      </div>

      <PasswordSheet
        open={pwPrompt !== null}
        title={pwPrompt?.kind === 'download' ? 'Download Backup' : (pwPrompt?.title ?? '')}
        action={pwPrompt?.kind === 'download' ? 'Download' : (pwPrompt?.action ?? 'Save')}
        onConfirm={handlePasswordConfirm}
        onClose={() => { setPwPrompt(null); }}
      />
    </>
  );
}
