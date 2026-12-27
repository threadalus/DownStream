import { expect, it } from 'vitest';
import { fmtOpts } from './explicitEmpty';

it('shows enabled switches and valued options without changing a disabled switch', () => {
  const options = { '--no-audio': false, '--audio-only': false, '--no-subs': true, '--quality': 1080, '--offset': 0 };
  expect(fmtOpts(options)).toBe('--no-subs\n--quality 1080\n--offset 0');
  expect(options['--no-audio']).toBe(false);
});
