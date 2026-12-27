import { expect, it } from 'vitest';
import { fmtOpts, splitDisabled } from './explicitEmpty';

it('separates disabled switches from the options shown', () => {
  const options = { '--no-audio': false, '--audio-only': false, '--no-subs': true, '--quality': 1080, '--offset': 0 };
  const [shown, disabled] = splitDisabled(options);
  expect(fmtOpts(shown)).toBe('--no-subs\n--quality 1080\n--offset 0');
  expect(disabled).toEqual({ '--no-audio': false, '--audio-only': false });
});
