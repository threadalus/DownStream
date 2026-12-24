import { useMutation, useQuery, useQueryClient, type QueryObserverResult } from '@tanstack/react-query';
import { useCallback, useMemo, useRef, useState } from 'react';
import { HttpError, type ConfigSnapshot, type HttpClient, type UiConfigPayload } from '../api/index';
import { queryKeys, uiConfigQueryOptions } from './keys';

export interface ConfigUnitRuntime {
  readonly http: HttpClient;
  saveConfig<T extends ConfigSnapshot = ConfigSnapshot>(
    config: ConfigSnapshot,
    unit: string | Record<string, unknown>,
    edits?: unknown,
    extra?: Record<string, unknown>,
  ): Promise<T>;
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

interface SaveVars { readonly input: ConfigSaveInput; readonly sentRev: number; readonly saveId: number }

export const isConfigConflictError = (error: unknown): boolean => error instanceof HttpError && error.status === 409;

export function useConfigUnit<TDraft = undefined>(
  runtime: ConfigUnitRuntime,
  options?: UseConfigUnitOptions<TDraft>,
): UseConfigUnitResult<TDraft> {
  const queryClient = useQueryClient();
  const enabled = options?.enabled;
  const fromConfig = options?.fromConfig;
  const query = useQuery({
    ...uiConfigQueryOptions(runtime.http),
    staleTime: 0,
    refetchOnMount: 'always',
    ...(enabled !== undefined ? { enabled } : {}),
  });

  const [draftBox, setDraftBox] = useState<{ readonly value: TDraft } | null>(null);
  const [isDirty, setIsDirty] = useState(false);
  const editRevRef = useRef(0);
  const latestSaveIdRef = useRef(0);

  const serverDraft = useMemo<TDraft | undefined>(
    () => (query.data && fromConfig ? fromConfig(query.data) : undefined),
    [fromConfig, query.data],
  );
  const draft = draftBox !== null ? draftBox.value : serverDraft;

  const edit = useCallback(
    (updater: TDraft | ((current: TDraft) => TDraft)) => {
      editRevRef.current += 1;
      setIsDirty(true);
      setDraftBox((prev) => {
        const base = prev !== null ? prev.value : serverDraft;
        if (typeof updater === 'function') {
          if (base === undefined) throw new Error('Cannot apply draft updater before config has loaded.');
          return { value: (updater as (current: TDraft) => TDraft)(base) };
        }
        return { value: updater };
      });
    },
    [serverDraft],
  );
  const markDirty = useCallback(() => { editRevRef.current += 1; setIsDirty(true); }, []);
  const resetDraft = useCallback(() => { editRevRef.current += 1; setDraftBox(null); setIsDirty(false); }, []);

  const mutation = useMutation<ConfigSnapshot, Error, SaveVars>({
    retry: false,
    mutationFn: async ({ input }) => {
      const base =
        input.config ?? queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config ?? query.data?.config;
      if (!base) throw new Error('Config has not loaded yet.');
      return 'unit' in input
        ? runtime.saveConfig(base, input.unit, input.edits, input.extra)
        : runtime.saveConfig(base, { ...input.units }, undefined, input.extra);
    },
    onSuccess: (_saved, { input, sentRev, saveId }) => {
      if (!input.preserveDraft && saveId === latestSaveIdRef.current && editRevRef.current === sentRev) {
        setDraftBox(null);
        setIsDirty(false);
      }
    },
  });

  const { mutateAsync, reset: resetMutation } = mutation;
  const save = useCallback(
    (input: ConfigSaveInput): Promise<ConfigSnapshot> => {
      const sentRev = editRevRef.current;
      const saveId = ++latestSaveIdRef.current;
      return mutateAsync({ input, sentRev, saveId });
    },
    [mutateAsync],
  );
  const clearSaveError = useCallback(() => { resetMutation(); }, [resetMutation]);

  return {
    data: query.data,
    config: query.data?.config,
    draft,
    isPending: query.isPending,
    isLoading: query.isLoading,
    isFetching: query.isFetching,
    loadError: query.error,
    refetch: query.refetch,
    isDirty,
    edit,
    markDirty,
    resetDraft,
    save,
    isSaving: mutation.isPending,
    saveError: mutation.error,
    isConflict: isConfigConflictError(mutation.error),
    clearSaveError,
  };
}
