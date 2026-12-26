import { useMutation } from '@tanstack/react-query';
import type { AppRuntime } from '../../app/index';
import { queryKeys } from '../../query/index';
import type { DownloadPreviewBody, ProfileReport } from '../../ui/index';
import { seriesQueryKeys } from '../series/queries';

type DownloadRequest =
  | { tmdbId?: never; body: DownloadPreviewBody & { catchup?: boolean } }
  | { tmdbId: number; body: {
      service: string; title: string; catalog?: string; replace: true; movieFileId: number;
      profile_stamp?: unknown; profile_upgrade?: boolean;
    } };

export function invalidateUpgrades(runtime: AppRuntime) {
  // The screen refreshes after the whole action, not between files in a selection.
  void runtime.invalidateQueries({ queryKey: queryKeys.upgrades, refetchType: 'none' });
  void runtime.invalidateQueries({ queryKey: ['home', 'upgrades'] });
  void runtime.invalidateQueries({
    queryKey: seriesQueryKeys.all,
    predicate: ({ queryKey }) => queryKey[1] === 'upgrades' || queryKey[2] === 'upgrades',
    refetchType: 'none',
  });
}

export function invalidateMissing(runtime: AppRuntime) {
  void runtime.invalidateQueries({ queryKey: queryKeys.missing, refetchType: 'none' });
  void runtime.invalidateQueries({ queryKey: ['home', 'missing'] });
  void runtime.invalidateQueries({ queryKey: ['search', 'missing'] });
}

export function useProfilePreviewMutation(runtime: AppRuntime) {
  return useMutation({
    mutationFn: (body: DownloadPreviewBody) => runtime.http.request<ProfileReport[]>('/api/profiles/preview', { method: 'POST', body }),
  });
}

export function useDownloadMutation(runtime: AppRuntime) {
  return useMutation({
    mutationFn: ({ tmdbId, body }: DownloadRequest) => runtime.http.request<{ job_id?: string } | null>(
      tmdbId === undefined ? '/api/ui/download' : `/api/movies/${String(tmdbId)}/download`, { method: 'POST', body },
    ),
    onSuccess: () => {
      invalidateUpgrades(runtime);
      invalidateMissing(runtime);
      void runtime.invalidateQueries({ queryKey: queryKeys.runs.all });
      void runtime.invalidateQueries({ queryKey: queryKeys.counts });
      void runtime.invalidateQueries({ queryKey: queryKeys.movies });
    },
  });
}
