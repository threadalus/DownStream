import { useBlocker } from '@tanstack/react-router';
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { HttpError, UnauthorizedError } from '../../api/index';
import { isLastInputKeyboard, suppressNextViewTransition } from '../../router/router';
import { Field, Sheet } from '../../ui/index';
import type { SettingsStore } from './settingsStore';

export function SettingsLeaveSheet({ store }: { store: SettingsStore }) {
  const [password, setPassword] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [captured, setCaptured] = useState<{
    draft: NonNullable<ReturnType<SettingsStore['getPending']>>;
    era: number;
  } | null>(null);

  const savingRef = useRef(false);
  const nextHrefRef = useRef<string | null>(null);
  const blockedByKeyboardRef = useRef(false);

  const blocker = useBlocker({
    shouldBlockFn: ({ next }) => {
      if (/^\/settings(\/|$)/.test(next.pathname)) {
        return false;
      }
      if (savingRef.current) {
        return true;
      }
      const pending = store.getPending();
      if (pending) {
        nextHrefRef.current = typeof next.fullPath === 'string' ? next.fullPath : next.pathname;
        blockedByKeyboardRef.current = isLastInputKeyboard();
        setCaptured({ draft: pending, era: store.getEra() });
        setPassword('');
        setError(null);
        return true;
      }
      return false;
    },
    withResolver: true,
    enableBeforeUnload: false,
  });

  const isBlocked = blocker.status === 'blocked';
  const blockerRef = useRef(blocker);
  useEffect(() => {
    blockerRef.current = blocker;
  }, [blocker]);

  const subscribe = useCallback((notify: () => void) => store.subscribe(notify), [store]);
  const era = useSyncExternalStore(subscribe, () => store.getEra());
  const pendingDraft = isBlocked && captured?.era === era ? captured.draft : null;
  const draftError = useSyncExternalStore(subscribe, () =>
    pendingDraft ? store.getPending()?.fieldErrors[0]?.[1] ?? null : null,
  );

  useEffect(() => {
    if (blocker.status === 'blocked' && captured && captured.era !== era) {
      if (blockedByKeyboardRef.current) {
        suppressNextViewTransition();
      }
      blocker.proceed();
    }
  }, [blocker, captured, era]);

  const needsPassword = Boolean(
    pendingDraft &&
      ('proxy_auth_header' in pendingDraft.fields || 'proxy_auth_from' in pendingDraft.fields),
  );

  const handleContinueEditing = () => {
    if (savingRef.current) {
      return;
    }
    setError(null);
    setPassword('');
    if (blocker.status === 'blocked') {
      blocker.reset();
    }
  };

  const handleDiscard = () => {
    if (savingRef.current) {
      return;
    }
    setError(null);
    setPassword('');
    store.setDraft(null);
    store.getReader()?.discard();
    if (blocker.status === 'blocked') {
      if (blockedByKeyboardRef.current) {
        suppressNextViewTransition();
      }
      blocker.proceed();
    }
  };

  const handleSave = async (): Promise<boolean> => {
    if (savingRef.current) {
      return false;
    }
    if (needsPassword && !password) {
      return false;
    }
    const current = captured?.era === store.getEra() ? store.getPending() ?? pendingDraft : null;
    if (!current) {
      if (blocker.status === 'blocked') {
        blocker.proceed();
      }
      return false;
    }

    const mineEra = store.getEra();
    const extra: Record<string, unknown> = needsPassword ? { password } : {};
    savingRef.current = true;
    setSaving(true);
    setError(null);

    const work = current.save
      ? current.save(extra)
      : store.saveDraft(current, extra).then(() => undefined);

    const tracked = work.catch(() => undefined);
    store.setLeavingPromise(tracked);

    try {
      await work;
      if (store.getLeavingPromise() === tracked) {
        store.setLeavingPromise(null);
      }
      savingRef.current = false;
      setSaving(false);
      if (mineEra !== store.getEra()) {
        return false;
      }
      setPassword('');
      store.setDraft(null);
      if (blockerRef.current.status === 'blocked') {
        blockerRef.current.proceed();
      }
      return false;
    } catch (caught: unknown) {
      if (store.getLeavingPromise() === tracked) {
        store.setLeavingPromise(null);
      }
      savingRef.current = false;
      setSaving(false);
      if (caught instanceof UnauthorizedError) {
        store.setDraft(null);
        const dest = nextHrefRef.current;
        if (dest && typeof window !== 'undefined') {
          window.location.hash = `#${dest}`;
        }
        return false;
      }
      const err = caught instanceof Error ? caught : new Error(String(caught));
      const status = caught instanceof HttpError ? caught.status : 0;

      if (!current.save && !(needsPassword && status === 403) && mineEra === store.getEra()) {
        const names = Object.keys(current.fields);
        const targetField = status === 400 && names.length === 1 ? (names[0] ?? '') : '';
        const reader = store.getReader();
        const draft = store.getDraft();
        if (reader) {
          reader.refuse(err.message, targetField);
        } else if (draft) {
          store.setDraft({ ...draft, fieldErrors: [[targetField, err.message]] });
        }
      }

      setError(err.message);
      return false;
    }
  };

  if (!isBlocked || !pendingDraft) {
    return null;
  }

  return (
    <Sheet
      open
      title="Save Changes to Settings?"
      cancel=""
      busy={saving}
      error={error ?? draftError}
      onClose={handleContinueEditing}
      onSubmit={handleSave}
    >
      {needsPassword ? (
        <div className="group">
          <Field
            name="password"
            label="Password"
            type="password"
            value={password}
            autoComplete="current-password"
            onChange={(event) => {
              setPassword(event.target.value);
              if (error !== null) {
                setError(null);
              }
            }}
          />
        </div>
      ) : null}
      <div className="stack">
        <button
          className="btn primary block lg"
          type="submit"
          aria-busy={saving ? 'true' : undefined}
          aria-disabled={needsPassword && !password && !saving ? 'true' : undefined}
          aria-label={saving ? 'Saving' : undefined}
        >
          {saving ? <span className="spin" /> : 'Save Changes'}
        </button>
        <button
          className="btn danger block lg"
          type="button"
          aria-disabled={saving ? 'true' : undefined}
          onClick={handleDiscard}
        >
          Discard Changes
        </button>
        <button
          className="btn block lg"
          type="button"
          aria-disabled={saving ? 'true' : undefined}
          onClick={handleContinueEditing}
        >
          Continue Editing
        </button>
      </div>
    </Sheet>
  );
}
