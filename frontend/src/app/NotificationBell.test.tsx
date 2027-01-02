import { act, useEffect } from 'react';
import { createRoot } from 'react-dom/client';
import { RouterProvider, createMemoryHistory, createRootRoute, createRouter } from '@tanstack/react-router';
import { expect, it, onTestFinished, vi } from 'vitest';
import { queryKeys, type InboxPayload } from '../query/index';
import { AppRuntimeProvider, NavigationProvider, createAppRuntime, useNavigation } from './index';
import { NotificationBell } from './NotificationBell';

const UNREADABLE = 'DownStream couldn’t read the inbox. Try again.';
const INBOX: InboxPayload = {
  lastSync: null,
  nextSync: '2026-12-25T11:00:00Z',
  read_at: '',
  unread: 1,
  items: [{ id: 'done', at: '2026-12-25T10:00:00Z', title: 'Harbor Lights', level: 'success' }],
};

function OpenBell() {
  const { openBell } = useNavigation();
  useEffect(() => {
    openBell({ tab: 'updates', subview: 'main' });
  }, [openBell]);
  return null;
}

async function flush() {
  for (let i = 0; i < 3; i += 1) {
    await act(async () => {
      await new Promise((resolve) => window.setTimeout(resolve, 0));
    });
  }
}

it.each(['[data-read]', '[data-clear]'])('keeps a failed %s message until the inbox loads again', async (button) => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('EventSource', class { onmessage: unknown = null; onerror: unknown = null; close = vi.fn(); });
  let readable = true;
  let answerAction: ((response: Response) => void) | undefined;
  const runtime = createAppRuntime({
    fetchImpl: (input, init) => {
      if (init?.method === 'POST') {
        return new Promise<Response>((resolve) => { answerAction = resolve; });
      }
      if (input !== '/api/inbox') {
        return Promise.resolve(Response.json({}));
      }
      return Promise.resolve(readable ? Response.json(INBOX) : new Response(UNREADABLE, { status: 503 }));
    },
  });
  runtime.session.enterApp();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const rootRoute = createRootRoute({
    component: () => (
      <AppRuntimeProvider runtime={runtime} autoBoot={false}>
        <NavigationProvider>
          <OpenBell />
          <NotificationBell />
        </NavigationProvider>
      </AppRuntimeProvider>
    ),
  });
  const router = createRouter({ routeTree: rootRoute, history: createMemoryHistory({ initialEntries: ['/'] }) });
  onTestFinished(() => {
    act(() => { root.unmount(); });
    runtime.dispose();
    container.remove();
    vi.unstubAllGlobals();
  });
  const alerts = () => [...container.querySelectorAll('[role="alert"]')].map((alert) => alert.textContent);
  const reload = async () => {
    await act(async () => { await runtime.queryClient.refetchQueries({ queryKey: queryKeys.inbox }); });
    await flush();
  };

  act(() => { root.render(<RouterProvider router={router} />); });
  await flush();
  act(() => { container.querySelector<HTMLButtonElement>(button)?.click(); });
  await flush();
  await reload(); // a poll that lands while the action is still running says nothing about its result
  expect(container.querySelector(button)?.getAttribute('aria-busy')).toBe('true');
  act(() => { answerAction?.(new Response(UNREADABLE, { status: 503 })); });
  await flush();
  expect(alerts()).toEqual([UNREADABLE]);

  readable = false;
  await reload();
  expect(alerts()).toEqual([UNREADABLE]);

  readable = true;
  await reload();
  expect(alerts()).toEqual([]);
});
