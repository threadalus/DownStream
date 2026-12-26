import type { HttpClient } from '../../api/index';

export interface SetupConnections {
  setup_code: string;
  sonarr_url: string;
  sonarr_api_key: string;
  sonarr_downloads: string;
  downloader_mode: string;
  downloader_url: string;
  downloader_api_key: string;
  downloader_command: string;
}

type RestoreRequest = { setup_code: string; password: string; passphrase: string } &
  ({ name: string; text?: never } | { text: string; name?: never });

export interface FoundDefaults {
  sonarr_url?: string;
  sonarr_downloads?: string;
  downloader_url?: string;
  downloader_command?: string;
  sonarr_api_key_set?: boolean;
  downloader_api_key_set?: boolean;
}

export interface SavedBackup {
  name: string;
  at: string;
}

interface ConnectionOutcome {
  ok: boolean;
  error?: string;
}

export interface RestoredSummary {
  logged_in: boolean;
  series: number;
  sonarr: ConnectionOutcome;
  downloader: ConnectionOutcome;
  timezone?: string;
}

interface TestAnswer {
  version?: string | null;
  services?: number;
}

const sonarr = ({ sonarr_url, sonarr_api_key, sonarr_downloads }: SetupConnections) =>
  ({ sonarr_url, sonarr_api_key, sonarr_downloads });

const downloader = ({ downloader_mode, downloader_url, downloader_api_key, downloader_command }: SetupConnections) =>
  ({ downloader_mode, downloader_url, downloader_api_key, downloader_command });

export const setupApi = {
  found(http: HttpClient, setup_code: string) {
    return http.request<FoundDefaults>('/api/setup/found', { method: 'POST', body: { setup_code } });
  },

  test(http: HttpClient, target: 'sonarr' | 'downloader', values: SetupConnections) {
    return http.request<TestAnswer>(`/api/${target}/test`, {
      method: 'POST',
      body: { setup_code: values.setup_code, ...(target === 'sonarr' ? sonarr(values) : downloader(values)) },
    });
  },

  finish(http: HttpClient, values: SetupConnections & { password: string }, zone: { timezone: string; country: string }) {
    return http.request<{ logged_in: boolean }>('/api/setup', {
      method: 'POST',
      body: {
        setup_code: values.setup_code, password: values.password,
        ...sonarr(values), ...downloader(values), timezone: zone.timezone, country: zone.country,
      },
    });
  },

  backups(http: HttpClient, setup_code: string) {
    return http.request<{ saved: SavedBackup[] }>('/api/setup/backups', { method: 'POST', body: { setup_code } });
  },

  restore(http: HttpClient, body: RestoreRequest) {
    return http.request<RestoredSummary>('/api/setup/restore', { method: 'POST', body });
  },
};
