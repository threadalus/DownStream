import { expect, it } from 'vitest';
import { createHttpClient } from '../../api/index';
import { setupApi } from './setupApi';

it('sends the setup code and only the credentials needed by each pre-auth endpoint', async () => {
  const sent: unknown[] = [];
  const http = createHttpClient({
    fetchImpl: (url, init) => {
      sent.push([init?.method, url, JSON.parse(typeof init?.body === 'string' ? init.body : '{}') as unknown]);
      return Promise.resolve(Response.json({}));
    },
  });
  const code = { setup_code: 'fixture-code' };
  const sonarr = { sonarr_url: 'http://sonarr.test', sonarr_api_key: 'fixture-sonarr', sonarr_downloads: '/downloads' };
  const downloader = {
    downloader_mode: 'remote', downloader_url: 'http://downloader.test', downloader_api_key: 'fixture-dl', downloader_command: '',
  };
  const password = 'fixture-password';
  const form = { ...code, ...sonarr, ...downloader, password, confirm: password, backup: 'unused', passphrase: 'unused' };
  const zone = { timezone: 'Australia/Melbourne', country: 'AU' };
  await setupApi.found(http, form.setup_code);
  await setupApi.test(http, 'sonarr', form);
  await setupApi.test(http, 'downloader', form);
  await setupApi.finish(http, form, zone);
  await setupApi.backups(http, form.setup_code);
  await setupApi.restore(http, { ...code, password, name: 'saved.yaml', passphrase: '' });
  expect(sent).toEqual([
    ['POST', '/api/setup/found', code],
    ['POST', '/api/sonarr/test', { ...code, ...sonarr }],
    ['POST', '/api/downloader/test', { ...code, ...downloader }],
    ['POST', '/api/setup', { ...code, ...sonarr, ...downloader, password, ...zone }],
    ['POST', '/api/setup/backups', code],
    ['POST', '/api/setup/restore', { ...code, password, name: 'saved.yaml', passphrase: '' }],
  ]);
});
