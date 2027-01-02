import { useCallback, useRef, useState } from 'react';
import type { AppRuntime } from '../../app/index';
import type { DownloadPreviewBody, ProfileReport } from '../../ui/index';
import { useProfilePreviewMutation } from './downloadMutations';

export interface ProfileReviewPending {
  body: DownloadPreviewBody;
  reports: ProfileReport[];
  resolve: (groups: DownloadPreviewBody[]) => void;
}

export function useProfileReview(runtime: AppRuntime) {
  const [pending, setPending] = useState<ProfileReviewPending | null>(null);
  const pendingRef = useRef<ProfileReviewPending | null>(null);
  const { mutateAsync: preview } = useProfilePreviewMutation(runtime);

  const reviewDownload = useCallback(
    async (body: DownloadPreviewBody): Promise<DownloadPreviewBody[]> => {
      const reports = await preview(body);
      if (!Array.isArray(reports) || reports.length === 0) {
        return [body];
      }
      return new Promise<DownloadPreviewBody[]>((resolve) => {
        const next = { body, reports, resolve };
        pendingRef.current = next;
        setPending(next);
      });
    },
    [preview],
  );

  const resolveReview = useCallback((groups: DownloadPreviewBody[]) => {
    const current = pendingRef.current;
    pendingRef.current = null;
    setPending(null);
    current?.resolve(groups);
  }, []);

  return {
    reviewDownload,
    reviewPending: pending,
    confirmReview: resolveReview,
    cancelReview: () => {
      resolveReview([]);
    },
  };
}
