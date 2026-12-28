import { describe, expect, it, vi } from 'vitest';
import { runDownloadBatches } from './downloadBatches';

describe('runDownloadBatches', () => {
  it('skips empty batches and queues the accepted episodes in request order', async () => {
    const ask = vi.fn<Parameters<typeof runDownloadBatches>[1]>()
      .mockResolvedValueOnce({ queued: [3], job: 'a', refusal: '', words: '' })
      .mockResolvedValue({ queued: [1, 2], job: 'b', refusal: '', words: '' });

    const result = await runDownloadBatches([
      [[3, 4], { service: 'ATVP' }],
      [[], { retry: true }],
      [[1, 2], { service: 'AMZN' }],
    ], ask);

    expect(ask.mock.calls).toEqual([[[3, 4], { service: 'ATVP' }], [[1, 2], { service: 'AMZN' }]]);
    expect(result).toEqual({ queued: [3, 1, 2], refusal: '' });
  });

  it('keeps episodes queued before and during the first refusal and stops there', async () => {
    const ask = vi.fn<Parameters<typeof runDownloadBatches>[1]>()
      .mockResolvedValueOnce({ queued: [1], job: 'a', refusal: '', words: '' })
      .mockResolvedValue({ queued: [2], job: 'b', refusal: 'Queue full', words: '' });

    const result = await runDownloadBatches([[[1], {}], [[2, 3], {}], [[4], {}]], ask);

    expect(ask.mock.calls).toEqual([[[1], {}], [[2, 3], {}]]);
    expect(result).toEqual({ queued: [1, 2], refusal: 'Queue full' });
  });
});
