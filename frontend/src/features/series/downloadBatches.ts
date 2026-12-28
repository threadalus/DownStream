import type { AskDownloadOptions, AskDownloadResult } from './useDownloadAsk';

export async function runDownloadBatches(
  asks: ReadonlyArray<readonly [number[], AskDownloadOptions]>,
  ask: (ids: number[], options: AskDownloadOptions) => Promise<AskDownloadResult>,
): Promise<{ queued: number[]; refusal: string }> {
  const queued: number[] = [];
  let refusal = '';
  for (const [ids, options] of asks) {
    if (!ids.length) {
      continue;
    }
    const result = await ask(ids, options);
    queued.push(...result.queued);
    refusal = result.refusal;
    if (refusal) {
      break;
    }
  }
  return { queued, refusal };
}
