import { useCallback } from 'react';
import { useAppRuntime, useAppState } from '../../app/index';
import {
  ProfileReviewSheet,
  plural,
  type DownloadPreviewBody,
} from '../../ui/index';
import { useProfileReview } from '../downloads/useProfileReview';
import { useSeriesDownloadMutation } from './queries';
import { asAppState } from './seriesHelpers';

export interface AskDownloadOptions {
  retry?: boolean;
  replace?: boolean;
  files?: (episodeIds: number[]) => Record<string, number>;
  service?: string;
  listingId?: string;
  options?: Record<string, unknown>;
  bypassLadder?: boolean;
  upgrade?: boolean;
}

export interface AskDownloadResult {
  queued: number[];
  job: string | undefined;
  refusal: string;
  words: string;
}

export function useDownloadAsk() {
  const runtime = useAppRuntime();
  const { reviewDownload, reviewPending, confirmReview, cancelReview } = useProfileReview(runtime);
  const { mutateAsync: download } = useSeriesDownloadMutation(runtime);
  const { state: rawState, svc } = useAppState();
  const state = asAppState(rawState);

  const ask = useCallback(
    async (
      ids: number[] | number[][],
      opts: AskDownloadOptions = {},
    ): Promise<AskDownloadResult> => {
      const {
        retry = false,
        replace = false,
        files,
        service = '',
        options,
        bypassLadder = false,
        upgrade = false,
      } = opts;
      const batches: number[][] = Array.isArray(ids[0])
        ? (ids as number[][])
        : [ids as number[]];
      const queued: number[] = [];
      let refusal = '';
      let job: string | undefined;
      const hasProfile = Boolean(state?.config.quality_ladders?.some((l) => Boolean(l.profile)));

      for (const episodeIds of batches) {
        if (!episodeIds.length) {
          continue;
        }
        const body: DownloadPreviewBody = {
          episodeIds,
          ...(retry ? { retry } : {}),
          ...(replace ? { replace } : {}),
          ...(service ? { service } : {}),
          ...(opts.listingId ? { listing_id: opts.listingId } : {}),
          ...(options ? { options } : {}),
          ...(bypassLadder ? { bypass_ladder: true } : {}),
          ...(files ? { episodeFileIds: files(episodeIds) } : {}),
          ...(upgrade ? { profile_upgrade: true } : {}),
        };
        try {
          const groups = hasProfile ? await reviewDownload(body) : [body];
          if (!groups.length) {
            break;
          }
          for (const group of groups) {
            const numericIds = group.episodeIds.map(Number);
            const finalGroup: DownloadPreviewBody = files
              ? { ...group, episodeFileIds: files(numericIds) }
              : group;
            const res = await download(finalGroup);
            if (res?.job_id) {
              job = res.job_id;
            }
            queued.push(...numericIds);
          }
        } catch (caught: unknown) {
          refusal = caught instanceof Error ? caught.message : String(caught);
          break;
        }
      }

      const words = [
        queued.length > 0 ? `${plural(queued.length, 'episode', 'episodes')} queued` : '',
        refusal,
      ]
        .filter(Boolean)
        .join('. ');

      return { queued, job, refusal, words };
    },
    [download, reviewDownload, state],
  );

  const reviewSheet = (
    <ProfileReviewSheet
      open={reviewPending !== null}
      body={reviewPending?.body ?? null}
      reports={reviewPending?.reports ?? []}
      resolveServiceName={svc}
      onConfirm={confirmReview}
      onClose={cancelReview}
    />
  );

  return { ask, reviewSheet };
}
