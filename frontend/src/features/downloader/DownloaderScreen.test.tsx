import { act, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it, onTestFinished, vi } from 'vitest';
import { ConfirmProvider } from '../../ui/index';
import { DownloaderScreen } from './DownloaderScreen';

const request = vi.fn<(path: string, options?: unknown) => Promise<unknown>>();
const runtime = { http: { request } };

vi.mock('../../app/index', () => ({
  useAppRuntime: () => runtime,
  useAppState: () => ({ svc: (tag: string) => tag }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ to, className, children }: { to: string; className?: string; children: ReactNode }) => (
    <a href={`#${to}`} className={className}>
      {children}
    </a>
  ),
}));

async function mountWithPendingSettings() {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  onTestFinished(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    vi.unstubAllGlobals();
    request.mockReset();
  });

  let resolveSettings!: (payload: unknown) => void;
  const pendingSettings = new Promise((resolve) => {
    resolveSettings = resolve;
  });

  request.mockImplementation((path) => {
    if (path === '/api/status?full=1') {
      return Promise.resolve({
        downloader: {
          ok: true,
          mode: 'local',
          version: '1.0.0',
          services: 1,
          jobs: [],
          tools: [],
          caps: [],
          errors: {},
        },
      });
    }
    if (path === '/api/downloader/log') {
      return Promise.resolve({ log: 'ready' });
    }
    if (path === '/api/cookies') {
      return Promise.resolve({ used: [] });
    }
    if (path === '/api/downloader/settings') {
      return pendingSettings;
    }
    return Promise.resolve({});
  });

  await act(async () => {
    root.render(
      <ConfirmProvider routeKey="/settings/downloader">
        <DownloaderScreen />
      </ConfirmProvider>,
    );
    await Promise.resolve();
  });

  return {
    container,
    finishLoad: async () => {
      await act(async () => {
        resolveSettings({ exists: true, read_only: false, base: 'v1', settings: {}, serve: {} });
        await pendingSettings;
        await Promise.resolve();
      });
    },
  };
}

it('keeps keyboard focus on the Connections link when Downloader finishes loading', async () => {
  const { container, finishLoad } = await mountWithPendingSettings();
  const link = container.querySelector<HTMLAnchorElement>('a.back');
  expect(link?.textContent).toContain('Connections');
  link?.focus();
  expect(document.activeElement).toBe(link);

  await finishLoad();

  expect(container.querySelector('[data-restart]')).not.toBeNull();
  expect(link?.isConnected).toBe(true);
  expect(document.activeElement).toBe(link);
});

it('keeps keyboard focus on the Downloader heading when Downloader finishes loading', async () => {
  const { container, finishLoad } = await mountWithPendingSettings();
  const heading = container.querySelector<HTMLHeadingElement>('h1#view-h');
  expect(heading?.textContent).toBe('Downloader');
  heading?.focus();
  expect(document.activeElement).toBe(heading);

  await finishLoad();

  expect(container.querySelector('[data-restart]')).not.toBeNull();
  expect(heading?.isConnected).toBe(true);
  expect(document.activeElement).toBe(heading);
});
