import { useMutation, useQuery, useQueryClient, type QueryObserverResult, type UseMutationOptions } from '@tanstack/react-query';
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { HttpError, type ConfigSnapshot, type HttpClient, type UiConfigPayload } from '../api/index';
import { queryKeys, uiConfigQueryOptions } from './keys';

export interface ConfigUnitRuntime {
  readonly http: HttpClient;
  saveConfig<T extends ConfigSnapshot = ConfigSnapshot>(
    config: ConfigSnapshot, unit: string | Record<string, unknown>, edits?: unknown, extra?: Record<string, unknown>,
  ): Promise<T>;
  registerResetHook?(hook: () => void): () => void;
  registerConfigRestoreHook?(hook: () => void): () => void;
}

export interface ConfigSaveExtra {
  readonly rename_ladder?: readonly [string, string];
  readonly password?: string;
  readonly [key: string]: unknown;
}

export type ConfigSaveInput = {
  readonly extra?: ConfigSaveExtra;
  readonly config?: ConfigSnapshot;
  readonly preserveDraft?: boolean;
} & ({ readonly unit: string; readonly edits: unknown } | { readonly units: Readonly<Record<string, unknown>> });

export interface UseConfigUnitOptions<TDraft = undefined> {
  readonly enabled?: boolean;
  readonly fromConfig?: (payload: UiConfigPayload) => TDraft;
}

export interface UseConfigUnitResult<TDraft = undefined> {
  readonly data: UiConfigPayload | undefined;
  readonly config: ConfigSnapshot | undefined;
  readonly draft: TDraft | undefined;
  readonly isPending: boolean;
  readonly isLoading: boolean;
  readonly isFetching: boolean;
  readonly loadError: Error | null;
  readonly refetch: () => Promise<QueryObserverResult<UiConfigPayload>>;
  readonly isDirty: boolean;
  readonly edit: (updater: TDraft | ((current: TDraft) => TDraft)) => void;
  readonly markDirty: () => void;
  readonly resetDraft: () => void;
  readonly save: (input: ConfigSaveInput) => Promise<ConfigSnapshot>;
  readonly isSaving: boolean;
  readonly saveError: Error | null;
  readonly isConflict: boolean;
  readonly clearSaveError: () => void;
}

interface SaveVars { readonly input: ConfigSaveInput; readonly sentRev: number; readonly saveId: number; readonly startEpoch: number }

export const isConfigConflictError = (error: unknown): boolean => error instanceof HttpError && error.status === 409;

export function useSensitiveMutation<TData, TVariables>(
  mutationFn: (variables: TVariables) => Promise<TData>,
  options: Pick<UseMutationOptions, 'networkMode'> = {},
): { mutateAsync: (variables: TVariables) => Promise<TData> } {
  const queryClient = useQueryClient();
  const id = useId();
  const mutationKey = useMemo(() => ['sensitive', id] as const, [id]);
  const purge = useCallback(() => {
    const cache = queryClient.getMutationCache();
    for (const entry of cache.findAll({ mutationKey })) {
      if (entry.state.status !== 'pending') cache.remove(entry);
    }
  }, [mutationKey, queryClient]);
  const { mutateAsync: run, reset } = useMutation<TData, Error, TVariables>({ ...options, mutationKey, mutationFn, gcTime: 0 });
  useEffect(() => () => { reset(); purge(); }, [purge, reset]);
  const mutateAsync = useCallback(async (variables: TVariables) => {
    try { return await run(variables); } finally { reset(); purge(); }
  }, [purge, reset, run]);
  return { mutateAsync };
}

export function useConfigUnit<TDraft = undefined>(runtime: ConfigUnitRuntime, options?: UseConfigUnitOptions<TDraft>): UseConfigUnitResult<TDraft> {
  const queryClient = useQueryClient();
  const { enabled, fromConfig } = options ?? {};
  const { data, isPending, isLoading, isFetching, error: loadError, refetch } = useQuery({
    ...uiConfigQueryOptions(runtime.http), staleTime: 0, refetchOnMount: 'always', ...(enabled !== undefined ? { enabled } : {}),
  });

  const [draftBox, setDraftBox] = useState<{ readonly value: TDraft } | null>(null);
  const [isDirty, setIsDirty] = useState(false);
  const [epoch, setEpoch] = useState(0);
  const [pendingSaves, setPendingSaves] = useState(0);
  const draftBoxRef = useRef<{ readonly value: TDraft } | null>(null);
  const editRevRef = useRef(0);
  const latestSaveIdRef = useRef(0);
  const epochRef = useRef(0);
  const saveQueueRef = useRef<Promise<unknown>>(Promise.resolve());

  const serverDraft = useMemo<TDraft | undefined>(() => (data && fromConfig ? fromConfig(data) : undefined), [data, fromConfig]);
  const draft = draftBox !== null ? draftBox.value : serverDraft;

  const edit = useCallback((updater: TDraft | ((current: TDraft) => TDraft)) => {
    const currentBox = draftBoxRef.current;
    const base = currentBox !== null ? currentBox.value : serverDraft;
    let nextValue: TDraft;
    if (typeof updater === 'function') {
      if (base === undefined) throw new Error('Cannot apply draft updater before config has loaded.');
      nextValue = (updater as (current: TDraft) => TDraft)(base);
    } else {
      nextValue = updater;
    }
    const nextBox = { value: nextValue };
    draftBoxRef.current = nextBox;
    editRevRef.current += 1;
    setIsDirty(true);
    setDraftBox(nextBox);
  }, [serverDraft]);
  const markDirty = useCallback(() => { editRevRef.current += 1; setIsDirty(true); }, []);
  const resetDraft = useCallback(() => { draftBoxRef.current = null; editRevRef.current += 1; setDraftBox(null); setIsDirty(false); }, []);

  const mutation = useMutation<ConfigSnapshot, Error, SaveVars>({
    retry: false,
    mutationFn: async ({ input, startEpoch }) => {
      await queryClient.cancelQueries({ queryKey: queryKeys.config, exact: true });
      if (epochRef.current !== startEpoch) throw new Error('Save cancelled by config reset.');
      const base = input.config ?? queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config ?? data?.config;
      if (!base) throw new Error('Config has not loaded yet.');
      const saved = 'unit' in input
        ? await runtime.saveConfig(base, input.unit, input.edits, input.extra)
        : await runtime.saveConfig(base, { ...input.units }, undefined, input.extra);
      if (epochRef.current === startEpoch) await queryClient.cancelQueries({ queryKey: queryKeys.config, exact: true });
      return saved;
    },
    onSuccess: (_saved, { input, sentRev, saveId, startEpoch }) => {
      if (!input.preserveDraft && epochRef.current === startEpoch && saveId === latestSaveIdRef.current && editRevRef.current === sentRev) {
        draftBoxRef.current = null;
        setDraftBox(null);
        setIsDirty(false);
      }
    },
  });

  const { mutateAsync, reset: resetMutation } = mutation;
  useEffect(() => {
    const clearLocalState = () => {
      epochRef.current += 1;
      editRevRef.current += 1;
      latestSaveIdRef.current += 1;
      draftBoxRef.current = null;
      setEpoch(epochRef.current);
      setDraftBox(null);
      setIsDirty(false);
      resetMutation();
    };
    const unsubReset = runtime.registerResetHook?.(clearLocalState);
    const unsubRestore = runtime.registerConfigRestoreHook?.(clearLocalState);
    return () => { unsubReset?.(); unsubRestore?.(); };
  }, [resetMutation, runtime]);

  const save = useCallback((input: ConfigSaveInput): Promise<ConfigSnapshot> => {
    const sentRev = editRevRef.current;
    const saveId = ++latestSaveIdRef.current;
    const startEpoch = epochRef.current;
    setPendingSaves((n) => n + 1);
    const run = () =>
      epochRef.current !== startEpoch
        ? Promise.reject(new Error('Save cancelled by config reset.'))
        : mutateAsync({ input, sentRev, saveId, startEpoch });
    const settled = saveQueueRef.current.then(run, run).finally(() => { setPendingSaves((n) => Math.max(0, n - 1)); });
    saveQueueRef.current = settled.then(() => undefined, () => undefined);
    return settled;
  }, [mutateAsync]);
  const clearSaveError = useCallback(() => { resetMutation(); }, [resetMutation]);
  const saveError = mutation.variables?.startEpoch === epoch ? mutation.error : null;

  return {
    data, config: data?.config, draft, isPending, isLoading, isFetching, loadError, refetch,
    isDirty, edit, markDirty, resetDraft, save, isSaving: pendingSaves > 0 || mutation.isPending,
    saveError, isConflict: isConfigConflictError(saveError), clearSaveError,
  };
}
