import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  LIVE_BACKOFF_MAX_MS,
  LIVE_STREAM_URL,
  createLiveController,
  type EventSourceLike,
  type EventSourceMessageLike,
  type LiveConnectionState,
  type OnlineWindowLike,
} from './live';
import { createSessionController } from './session';
import { FakeVisibilityDocument } from './testHelpers';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

class FakeEventSource implements EventSourceLike {
  readonly url: string;
  onmessage: ((event: EventSourceMessageLike) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
  }

  close(): void {
    this.closed = true;
  }

  emit(data: string, lastEventId = ''): void {
    this.onmessage?.({ data, lastEventId });
  }

  fail(): void {
    this.onerror?.(new Event('error'));
  }
}


class FakeOnlineWindow implements OnlineWindowLike {
  online = true;
  private readonly onlineListeners = new Set<() => void>();
  private readonly offlineListeners = new Set<() => void>();

  addEventListener(type: 'online' | 'offline', listener: () => void): void {
    (type === 'online' ? this.onlineListeners : this.offlineListeners).add(listener);
  }

  removeEventListener(type: 'online' | 'offline', listener: () => void): void {
    (type === 'online' ? this.onlineListeners : this.offlineListeners).delete(listener);
  }

  setOnline(next: boolean): void {
    this.online = next;
    const set = next ? this.onlineListeners : this.offlineListeners;
    for (const listener of [...set]) {
      listener();
    }
  }
}

function holdResponse() {
  let finish!: (response: Response) => void;
  const delayed = new Promise<Response>((resolve) => { finish = resolve; });
  return { delayed, finish };
}

function activitySession(fetchImpl: typeof fetch) {
  const session = createSessionController({ fetchImpl });
  const live = createLiveController({ session, createEventSource: (url) => new FakeEventSource(url) });
  session.enterApp();
  return { session, live };
}

describe('session-scoped live SSE and counts controller', () => {
  it('tells listeners about counts only when one changes', async () => {
    const base = { running: 1, queued: 2, approvals: [], audio_questions: 0, unread: 3 };
    const answers = [base, { ...base, approvals: [] }, { ...base, unread: 4 }];
    const { session, live } = activitySession(vi.fn<typeof fetch>().mockImplementation(() =>
      Promise.resolve(jsonResponse(answers.shift()))));
    const heard = vi.fn();
    live.subscribeCounts(heard);

    await live.askCounts();
    const held = live.getCounts();
    await live.askCounts();
    expect(heard).toHaveBeenCalledTimes(1);
    expect(live.getCounts()).toBe(held);
    await live.askCounts();
    expect(heard).toHaveBeenCalledTimes(2);
    expect(live.getCounts()?.unread).toBe(4);
    live.dispose();
    session.dispose();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('updates paused downloads with the latest queue even during an inbox failure', async () => {
    const base = { running: 0, queued: 2, approvals: [], inbox_error: 'Inbox unavailable' };
    const { live } = activitySession(vi.fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ ...base, paused: 1 }))
      .mockResolvedValueOnce(jsonResponse({ ...base, paused: 2 }))
      .mockResolvedValueOnce(jsonResponse(base)));
    expect(await live.askCounts()).toEqual({ ...base, paused: 1 });
    await live.askBusy();
    expect(live.getCounts()).toEqual({ ...base, paused: 2 });
    await live.askBusy();
    expect(live.getCounts()).toEqual(base);
  });

  it('keeps unavailable inbox activity until counts recover', async () => {
    const remote = { service: 'STAN', message: 'Approve on TV' };
    const progress = { service: 'HMAX', observation: { state: 'renewing' } };
    const setup = { service: 'ATVP', message: 'New local approval', setup: true };
    const fresh = { service: 'NF', run: 'r2', message: 'New approval' };
    const idle = { running: 0, queued: 0, approvals: [], authentication: [], audio_questions: 0 };
    const partial = {
      running: 1, queued: 2, approvals: [fresh, setup], authentication: [],
      inbox_error: 'Inbox unavailable', remote_sign_in_error: 'Server unavailable',
    };
    const fetchMock = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({
        ...idle,
        audio_questions: 3,
        approvals: [remote, { ...fresh, run: 'r1' }, { service: 'ATVP', message: 'Local', setup: true }],
        authentication: [progress, { ...progress, run: 'r1' }],
      }))
      .mockResolvedValueOnce(jsonResponse(partial))
      .mockResolvedValueOnce(jsonResponse(partial))
      .mockResolvedValueOnce(jsonResponse(idle))
      .mockResolvedValueOnce(jsonResponse({ ...idle, unread: 0 }))
      .mockResolvedValueOnce(jsonResponse(partial));
    const { session, live } = activitySession(fetchMock);
    await live.askBusy();
    expect(await live.askBusy()).toEqual({
      ...partial, approvals: [fresh, setup, remote], authentication: [progress], audio_questions: 3,
    });
    session.enterSignIn();
    session.enterApp();
    expect(await live.askBusy()).toEqual(partial);
    expect(await live.askBusy()).toEqual({ ...idle, inbox_error: 'Inbox unavailable' });
    expect(await live.askBusy()).toEqual({ ...partial, audio_questions: 0 });
    live.dispose();
  });

  it('ignores a busy reply from the previous session after signing in again', async () => {
    const unavailable = {
      running: 0, queued: 0, approvals: [], authentication: [],
      remote_sign_in_error: 'Offline', inbox_error: 'Unavailable',
    };
    const session = createSessionController({ fetchImpl: () => Promise.resolve(jsonResponse(unavailable)) });
    let finish!: (response: unknown) => void;
    const delayed = new Promise((resolve) => { finish = resolve; });
    vi.spyOn(session.http, 'request').mockReturnValueOnce(delayed);
    const live = createLiveController({ session, createEventSource: (url) => new FakeEventSource(url) });
    session.enterApp();
    const old = live.askBusy();
    session.enterSignIn();
    session.enterApp();
    finish({
      running: 0, queued: 0, audio_questions: 2, approvals: [{ service: 'STAN', message: 'Old' }],
      authentication: [{ service: 'STAN', observation: { state: 'renewing' } }],
    });
    await old;
    expect(await live.askBusy()).toEqual(unavailable);
    live.dispose();
  });

  it('keeps the newest remote activity when an older busy request finishes last', async () => {
    const { delayed, finish } = holdResponse();
    const idle = { running: 0, queued: 0, approvals: [], authentication: [], audio_questions: 0 };
    const fetchMock = vi.fn<typeof fetch>()
      .mockReturnValueOnce(delayed)
      .mockResolvedValueOnce(jsonResponse(idle))
      .mockResolvedValueOnce(jsonResponse({
        running: 1, queued: 0, approvals: [], remote_sign_in_error: 'Offline', inbox_error: 'Unavailable',
      }));
    const { live } = activitySession(fetchMock);
    const first = live.askBusy();
    await live.askBusy();
    finish(jsonResponse({
      ...idle, audio_questions: 4, approvals: [{ service: 'STAN', message: 'Old' }],
      authentication: [{ service: 'STAN', observation: { state: 'renewing' } }],
    }));
    expect(await first).toMatchObject(idle);
    expect(await live.askBusy()).toMatchObject({ ...idle, running: 1 });
    live.dispose();
  });

  it('shares the last successful question count across counts and busy, including zero', async () => {
    const base = { running: 1, queued: 0, approvals: [] };
    const unavailable = { ...base, inbox_error: 'Unavailable' };
    const fetchMock = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ ...base, audio_questions: 3, unread: 4 }))
      .mockResolvedValueOnce(jsonResponse(unavailable))
      .mockResolvedValueOnce(jsonResponse({ ...base, audio_questions: 0 }))
      .mockResolvedValueOnce(jsonResponse(unavailable))
      .mockResolvedValueOnce(jsonResponse({ ...base, audio_questions: 1 }));
    const { live } = activitySession(fetchMock);
    await live.askCounts();
    expect(await live.askBusy()).toEqual({ ...unavailable, audio_questions: 3 });
    await live.askBusy();
    await vi.waitFor(() => {
      expect(live.getCounts()).toEqual({ ...unavailable, audio_questions: 0, unread: 4 });
    });
    await live.askBusy();
    expect(live.getCounts()).toEqual({ ...unavailable, audio_questions: 1, unread: 4 });
    expect(fetchMock).toHaveBeenCalledTimes(5);
    live.dispose();
  });

  it('keeps a failed counts read until unread recovers and ignores a late busy error', async () => {
    const { delayed, finish } = holdResponse();
    const base = { running: 1, queued: 2, approvals: [] };
    const failure = { ...base, inbox_error: 'Unavailable' };
    const fetchMock = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse(failure))
      .mockReturnValueOnce(delayed)
      .mockResolvedValueOnce(jsonResponse({ ...base, audio_questions: 2 }))
      .mockResolvedValueOnce(jsonResponse({ ...base, audio_questions: 0, unread: 3 }));
    const { live } = activitySession(fetchMock);
    await live.askCounts();
    expect(live.getCounts()).toEqual(failure);
    const old = live.askBusy();
    await live.askBusy();
    await vi.waitFor(() => {
      expect(live.getCounts()).toEqual({ ...base, audio_questions: 0, unread: 3 });
    });
    finish(jsonResponse({ ...failure, running: 9, queued: 5 }));
    expect(await old).toEqual({ ...base, audio_questions: 0, authentication: [] });
    live.dispose();
  });

  it('clears five cached unread notices when busy recovery triggers counts', async () => {
    const base = { running: 0, queued: 0, approvals: [] };
    const fetchMock = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ ...base, audio_questions: 1, unread: 5 }))
      .mockResolvedValueOnce(jsonResponse({ ...base, inbox_error: 'Unavailable' }))
      .mockResolvedValueOnce(jsonResponse({ ...base, audio_questions: 0 }))
      .mockResolvedValueOnce(jsonResponse({ ...base, audio_questions: 0, unread: 0 }));
    const { live } = activitySession(fetchMock);
    await live.askCounts();
    await live.askCounts();
    expect(live.getCounts()).toEqual({ ...base, audio_questions: 1, unread: 5, inbox_error: 'Unavailable' });
    await live.askBusy();
    await vi.waitFor(() => {
      expect(live.getCounts()).toEqual({ ...base, audio_questions: 0, unread: 0 });
    });
    expect(fetchMock).toHaveBeenCalledTimes(4);
    live.dispose();
  });

  it('asks for unread once and accepts it even if another sign-in poll completed first', async () => {
    const { delayed, finish } = holdResponse();
    const base = { running: 0, queued: 0, approvals: [] };
    const failure = { ...base, inbox_error: 'Unavailable' };
    const fetchMock = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse(failure))
      .mockResolvedValueOnce(jsonResponse({ ...base, audio_questions: 2 }))
      .mockReturnValueOnce(delayed)
      .mockResolvedValueOnce(jsonResponse({ ...base, audio_questions: 1 }));
    const { live } = activitySession(fetchMock);
    await live.askCounts();
    await live.askBusy();
    expect(fetchMock).toHaveBeenCalledTimes(3);
    await live.askBusy();
    expect(live.getCounts()).toEqual({ ...failure, audio_questions: 1 });
    finish(jsonResponse({ ...base, audio_questions: 2, unread: 5 }));
    await vi.waitFor(() => {
      expect(live.getCounts()).toEqual({ ...base, audio_questions: 1, unread: 5 });
    });
    expect(fetchMock).toHaveBeenCalledTimes(4);
    live.dispose();
  });

  it('reports a failed first unread count even if a newer busy poll already returned questions', async () => {
    const { delayed, finish } = holdResponse();
    const base = { running: 1, queued: 0, approvals: [], audio_questions: 2 };
    const fetchMock = vi.fn<typeof fetch>()
      .mockReturnValueOnce(delayed)
      .mockResolvedValueOnce(jsonResponse(base))
      .mockResolvedValueOnce(jsonResponse(base))
      .mockResolvedValueOnce(jsonResponse({ ...base, unread: 5 }));
    const { live } = activitySession(fetchMock);
    const first = live.askCounts();
    await live.askBusy();
    finish(jsonResponse({ running: 0, queued: 0, approvals: [], inbox_error: 'Unavailable' }));
    await first;
    expect(live.getCounts()).toEqual({ ...base, inbox_error: 'Unavailable' });
    await live.askBusy();
    await vi.waitFor(() => {
      expect(live.getCounts()).toEqual({ ...base, unread: 5 });
    });
    live.dispose();
  });

  it('ignores a late inbox success after a newer failure', async () => {
    const { delayed, finish } = holdResponse();
    const base = { running: 0, queued: 0, approvals: [] };
    const fetchMock = vi.fn<typeof fetch>()
      .mockReturnValueOnce(delayed)
      .mockResolvedValueOnce(jsonResponse({ ...base, inbox_error: 'Unavailable' }));
    const { live } = activitySession(fetchMock);
    const old = live.askCounts();
    await live.askBusy();
    finish(jsonResponse({ ...base, audio_questions: 3, unread: 4 }));
    await old;
    expect(live.getCounts()).toEqual({ ...base, inbox_error: 'Unavailable' });
    live.dispose();
  });

  it.each([{}, { audio_questions: 1 }])('updates unread independently of a newer busy reply %o', async (inbox) => {
    const { delayed, finish } = holdResponse();
    const base = { running: 1, queued: 0, approvals: [] };
    const fetchMock = vi.fn<typeof fetch>()
      .mockReturnValueOnce(delayed)
      .mockResolvedValueOnce(jsonResponse({ ...base, ...inbox }));
    const { live } = activitySession(fetchMock);
    const old = live.askCounts();
    await live.askBusy();
    const snapshot = live.getCounts();
    finish(jsonResponse({ ...base, running: 0, audio_questions: 2, unread: 4 }));
    await old;
    expect(snapshot).toEqual({ ...base, ...inbox });
    expect(live.getCounts()).toEqual({ ...base, audio_questions: 2, unread: 4, ...inbox });
    live.dispose();
  });

  it('does not show a late sign-in failure after a newer successful read', async () => {
    const { delayed, finish } = holdResponse();
    const idle = { running: 0, queued: 0, approvals: [], authentication: [] };
    const fetchMock = vi.fn<typeof fetch>()
      .mockReturnValueOnce(delayed)
      .mockResolvedValueOnce(jsonResponse(idle));
    const { live } = activitySession(fetchMock);
    const old = live.askBusy();
    await live.askBusy();
    finish(jsonResponse({ ...idle, remote_sign_in_error: 'Offline' }));
    expect(await old).toEqual(idle);
    live.dispose();
  });

  it('does not let a late empty reply clear a sign-in during a newer failure', async () => {
    const { delayed, finish } = holdResponse();
    const idle = { running: 0, queued: 0, approvals: [], authentication: [] };
    const waiting = { ...idle, approvals: [{ service: 'STAN', message: 'Approve' }] };
    const failure = { ...idle, remote_sign_in_error: 'Offline' };
    const fetchMock = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse(waiting))
      .mockReturnValueOnce(delayed)
      .mockResolvedValueOnce(jsonResponse(failure));
    const { live } = activitySession(fetchMock);
    await live.askBusy();
    const old = live.askBusy();
    await live.askBusy();
    finish(jsonResponse(idle));
    expect(await old).toEqual({ ...waiting, remote_sign_in_error: 'Offline' });
    live.dispose();
  });

  describe('inbox recovery during sign-in polls', () => {
    const base = { running: 0, queued: 0, approvals: [] };
    const outage = { ...base, inbox_error: 'Unavailable' };
    const questions = { ...base, audio_questions: 2 };

    it.each([
      { late: 'failure', older: outage, newer: questions },
      { late: 'success', older: questions, newer: outage },
    ])('ignores a stale busy $late without asking for unread', async ({ older, newer }) => {
      const { delayed, finish } = holdResponse();
      const fetchMock = vi.fn<typeof fetch>()
        .mockReturnValueOnce(delayed)
        .mockResolvedValueOnce(jsonResponse(newer));
      const { live } = activitySession(fetchMock);
      const stale = live.askBusy();
      await live.askBusy();
      finish(jsonResponse(older));
      expect(await stale).toEqual({ ...newer, authentication: [] });
      expect(live.getCounts()).toEqual(newer);
      expect(fetchMock).toHaveBeenCalledTimes(2);
      live.dispose();
    });

    it('refreshes unread again after a second counts outage', async () => {
      const fetchMock = vi.fn<typeof fetch>()
        .mockResolvedValueOnce(jsonResponse(outage))
        .mockResolvedValueOnce(jsonResponse(questions))
        .mockResolvedValueOnce(jsonResponse({ ...questions, unread: 4 }))
        .mockResolvedValueOnce(jsonResponse(outage))
        .mockResolvedValueOnce(jsonResponse(questions))
        .mockResolvedValueOnce(jsonResponse({ ...questions, unread: 0 }));
      const { live } = activitySession(fetchMock);
      await live.askCounts();
      await live.askBusy();
      await vi.waitFor(() => {
        expect(live.getCounts()).toEqual({ ...questions, unread: 4 });
      });
      await live.askCounts();
      expect(live.getCounts()).toEqual({ ...outage, audio_questions: 2, unread: 4 });
      await live.askBusy();
      await vi.waitFor(() => {
        expect(live.getCounts()).toEqual({ ...questions, unread: 0 });
      });
      live.dispose();
    });

    it('retries a failed unread refresh after another busy outage ends', async () => {
      const fetchMock = vi.fn<typeof fetch>()
        .mockResolvedValueOnce(jsonResponse(outage))
        .mockResolvedValueOnce(jsonResponse(questions))
        .mockResolvedValueOnce(jsonResponse({ ...base, inbox_error: 'Refresh failed' }))
        .mockResolvedValueOnce(jsonResponse(outage))
        .mockResolvedValueOnce(jsonResponse(questions))
        .mockResolvedValueOnce(jsonResponse({ ...questions, unread: 3 }));
      const { live } = activitySession(fetchMock);
      await live.askCounts();
      await live.askBusy();
      await vi.waitFor(() => {
        expect(live.getCounts()).toEqual({ ...questions, inbox_error: 'Refresh failed' });
      });
      await live.askBusy();
      await live.askBusy();
      await vi.waitFor(() => {
        expect(live.getCounts()).toEqual({ ...questions, unread: 3 });
      });
      live.dispose();
    });

    it('refreshes unread in a new session while the previous refresh is outstanding', async () => {
      const { delayed, finish } = holdResponse();
      const fetchMock = vi.fn<typeof fetch>()
        .mockResolvedValueOnce(jsonResponse(outage))
        .mockResolvedValueOnce(jsonResponse(questions))
        .mockReturnValueOnce(delayed)
        .mockResolvedValueOnce(jsonResponse(outage))
        .mockResolvedValueOnce(jsonResponse(questions))
        .mockResolvedValueOnce(jsonResponse({ ...questions, unread: 1 }));
      const { session, live } = activitySession(fetchMock);
      await live.askCounts();
      await live.askBusy();
      expect(fetchMock).toHaveBeenLastCalledWith('/api/counts', expect.anything());
      session.enterSignIn();
      session.enterApp();
      expect(await live.askCounts()).toEqual(outage);
      finish(jsonResponse({ ...questions, unread: 9 }));
      await live.askBusy();
      await vi.waitFor(() => {
        expect(live.getCounts()).toEqual({ ...questions, unread: 1 });
      });
      live.dispose();
    });
  });

  it('maintains one active stream per visible authenticated tab and feeds all subscribers', async () => {
    const streams: FakeEventSource[] = [];
    const doc = new FakeVisibilityDocument();
    const countsAnswer = { running: 1, queued: 0, approvals: [], audio_questions: 0, unread: 2 };
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(countsAnswer));
    const session = createSessionController({ fetchImpl: fetchMock });

    const live = createLiveController({
      session,
      createEventSource: (url) => {
        const es = new FakeEventSource(url);
        streams.push(es);
        return es;
      },
      getDocument: () => doc,
    });

    // Not authenticated yet: zero streams
    expect(streams).toHaveLength(0);
    expect(live.isConnected()).toBe(false);

    session.enterApp();
    expect(streams).toHaveLength(1);
    expect(streams[0]?.url).toBe(LIVE_STREAM_URL);
    expect(live.isConnected()).toBe(true);

    const firstEvents: Array<{ ids: string[]; queue: string }> = [];
    const secondEvents: Array<{ ids: string[]; queue: string }> = [];
    const stopFirst = live.subscribe((cards, queue) =>
      firstEvents.push({ ids: cards.map((c) => c.id), queue }),
    );
    const stopSecond = live.subscribe((cards, queue) =>
      secondEvents.push({ ids: cards.map((c) => c.id), queue }),
    );

    streams[0]?.emit(JSON.stringify([{ id: 'run-1' }]), 'q1');
    expect(firstEvents).toEqual([{ ids: ['run-1'], queue: 'q1' }]);
    expect(secondEvents).toEqual([{ ids: ['run-1'], queue: 'q1' }]);

    // Late subscriber immediately receives latest frame
    const lateEvents: Array<{ ids: string[]; queue: string }> = [];
    live.subscribe((cards, queue) => lateEvents.push({ ids: cards.map((c) => c.id), queue }));
    expect(lateEvents).toEqual([{ ids: ['run-1'], queue: 'q1' }]);

    // Unsubscribing listeners keeps the single stream open for navigation badges
    stopFirst();
    stopSecond();
    expect(streams).toHaveLength(1);
    expect(streams[0]?.closed).toBe(false);

    await vi.waitFor(() => {
      expect(live.getCounts()).toEqual(countsAnswer);
    });

    live.dispose();
  });

  it('pauses on hidden tabs, resumes on visible, and ignores malformed SSE JSON', async () => {
    vi.useFakeTimers();
    const streams: FakeEventSource[] = [];
    const doc = new FakeVisibilityDocument();
    const fetchMock = vi.fn<typeof fetch>().mockImplementation((input) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      if (url === '/api/counts') {
        return Promise.resolve(
          jsonResponse({ running: 0, queued: 0, approvals: [], audio_questions: 0 }),
        );
      }
      return Promise.resolve(jsonResponse({ running: 0, queued: 0, approvals: [] }));
    });
    const session = createSessionController({ fetchImpl: fetchMock });
    const received = vi.fn();

    const live = createLiveController({
      session,
      createEventSource: (url) => {
        const es = new FakeEventSource(url);
        streams.push(es);
        return es;
      },
      getDocument: () => doc,
    });

    // Hidden while entering app -> does not connect yet
    doc.setHidden(true);
    session.enterApp();
    expect(streams).toHaveLength(0);

    // Becoming visible opens one stream and asks counts
    doc.setHidden(false);
    expect(streams).toHaveLength(1);
    await vi.waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith('/api/counts', expect.anything());
    });

    live.subscribe(received);
    streams[0]?.emit('{not-json', '1');
    streams[0]?.emit('{"not":"array"}', '2');
    expect(received).not.toHaveBeenCalled();

    // Error schedules backoff; going hidden closes stream and clears pending retry timer
    streams[0]?.fail();
    expect(streams[0]?.closed).toBe(true);
    doc.setHidden(true);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(streams).toHaveLength(1);

    // Returning visible resets retries and opens a fresh stream
    doc.setHidden(false);
    expect(streams).toHaveLength(2);
    expect(streams[1]?.closed).toBe(false);

    live.dispose();
  });

  it('uses capped exponential backoff and probes /api/busy before reconnecting (401 goes to signin)', async () => {
    vi.useFakeTimers();
    const streams: FakeEventSource[] = [];
    const doc = new FakeVisibilityDocument();
    let busyStatus = 200;
    const fetchMock = vi.fn<typeof fetch>().mockImplementation((input) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      if (url === '/api/busy') {
        if (busyStatus === 401) {
          return Promise.resolve(
            new Response('Sign in first', { status: 401, headers: { 'Content-Type': 'text/plain' } }),
          );
        }
        return Promise.resolve(jsonResponse({ running: 0, queued: 0, approvals: [] }));
      }
      return Promise.resolve(
        jsonResponse({ running: 0, queued: 0, approvals: [], audio_questions: 0 }),
      );
    });
    const session = createSessionController({ fetchImpl: fetchMock });
    const live = createLiveController({
      session,
      createEventSource: (url) => {
        const es = new FakeEventSource(url);
        streams.push(es);
        return es;
      },
      getDocument: () => doc,
    });
    session.enterApp();

    const expectedDelays = [1000, 2000, 4000, 8000, 16000, LIVE_BACKOFF_MAX_MS, LIVE_BACKOFF_MAX_MS];
    for (const delay of expectedDelays) {
      const before = streams.length;
      streams.at(-1)?.fail();
      await vi.advanceTimersByTimeAsync(delay - 1);
      expect(streams).toHaveLength(before);
      await vi.advanceTimersByTimeAsync(1);
      expect(streams).toHaveLength(before + 1);
    }

    // Now /api/busy returns 401 -> expires session and does NOT reopen stream
    const countBeforeExpiry = streams.length;
    busyStatus = 401;
    streams.at(-1)?.fail();
    await vi.advanceTimersByTimeAsync(LIVE_BACKOFF_MAX_MS);
    expect(session.getSnapshot().status).toBe('signin');
    expect(session.getSnapshot().expired).toBe(true);
    expect(streams).toHaveLength(countBeforeExpiry);
    expect(live.isConnected()).toBe(false);

    live.dispose();
  });

  it('refreshes counts on queue-only and movie-only marker changes, skips progress-only ticks within 5s, and refreshes after 5s', async () => {
    let clock = 10_000;
    const streams: FakeEventSource[] = [];
    const doc = new FakeVisibilityDocument();
    const countsCalls: string[] = [];
    const fetchMock = vi.fn<typeof fetch>().mockImplementation((input) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      countsCalls.push(url);
      return Promise.resolve(
        jsonResponse({ running: 0, queued: 1, approvals: [], audio_questions: 0 }),
      );
    });
    const session = createSessionController({ fetchImpl: fetchMock });
    const live = createLiveController({
      session,
      createEventSource: (url) => {
        const es = new FakeEventSource(url);
        streams.push(es);
        return es;
      },
      getDocument: () => doc,
      now: () => clock,
    });
    session.enterApp();

    const markers: string[] = [];
    live.subscribe((_cards, marker) => markers.push(marker));

    // Initial empty frame triggers first counts fetch
    streams[0]?.emit('[]', '0~0');
    await vi.waitFor(() => {
      expect(countsCalls).toHaveLength(1);
    });

    // Same empty frame within 5s does not re-ask counts
    clock += 1000;
    streams[0]?.emit('[]', '0~0');
    await Promise.resolve();
    expect(countsCalls).toHaveLength(1);

    // Queue-only marker change refreshes counts immediately
    clock += 500;
    streams[0]?.emit('[]', 'abc123~0');
    await vi.waitFor(() => {
      expect(countsCalls).toHaveLength(2);
    });

    // Movie-only marker change refreshes counts immediately and propagates marker
    clock += 500;
    streams[0]?.emit('[]', 'abc123~1');
    await vi.waitFor(() => {
      expect(countsCalls).toHaveLength(3);
    });

    // Progress-only update for same run id within 5s skips counts
    streams[0]?.emit(JSON.stringify([{ id: 'r1', live: { progress: 10 } }]), 'abc123~1');
    await vi.waitFor(() => {
      expect(countsCalls).toHaveLength(4);
    });
    clock += 1000;
    streams[0]?.emit(JSON.stringify([{ id: 'r1', live: { progress: 50 } }]), 'abc123~1');
    await Promise.resolve();
    expect(countsCalls).toHaveLength(4);

    // >5s since last counts ask triggers refresh even with same run id & marker
    clock += 5001;
    streams[0]?.emit(JSON.stringify([{ id: 'r1', live: { progress: 75 } }]), 'abc123~1');
    await vi.waitFor(() => {
      expect(countsCalls).toHaveLength(5);
    });

    expect(markers).toEqual(['0~0', '0~0', 'abc123~0', 'abc123~1', 'abc123~1', 'abc123~1', 'abc123~1']);
    live.dispose();
  });

  it('closes cleanly on sign-out and rapid session changes with zero stale callbacks', async () => {
    const streams: FakeEventSource[] = [];
    const doc = new FakeVisibilityDocument();
    const countsResolvers: Array<(res: Response) => void> = [];
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(
      () =>
        new Promise<Response>((resolve) => {
          countsResolvers.push(resolve);
        }),
    );
    const session = createSessionController({ fetchImpl: fetchMock });
    const onCounts = vi.fn();
    const live = createLiveController({
      session,
      createEventSource: (url) => {
        const es = new FakeEventSource(url);
        streams.push(es);
        return es;
      },
      getDocument: () => doc,
      onCounts,
    });

    session.enterApp();
    const oldWatcher = vi.fn();
    live.subscribe(oldWatcher);
    void live.askCounts();
    void live.askCounts(); // queued follow-up

    const firstStream = streams[0];
    expect(firstStream).toBeDefined();

    // Sign out -> closes stream, clears watchers, resets state
    session.enterSignIn();
    expect(firstStream?.closed).toBe(true);
    expect(live.isConnected()).toBe(false);
    expect(live.getRuns()).toBeNull();
    expect(live.getCounts()).toBeNull();

    // Late frame on closed/old EventSource & late counts response produce zero callbacks
    firstStream?.emit(JSON.stringify([{ id: 'stale' }]), 'stale');
    countsResolvers[0]?.(
      jsonResponse({ running: 9, queued: 9, approvals: [], audio_questions: 9 }),
    );
    await Promise.resolve();
    await Promise.resolve();
    expect(oldWatcher).not.toHaveBeenCalled();
    expect(onCounts).not.toHaveBeenCalled();

    // Re-enter app opens one brand-new stream; oldWatcher is not called
    session.enterApp();
    expect(streams).toHaveLength(2);
    streams[1]?.emit(JSON.stringify([{ id: 'fresh' }]), 'fresh');
    expect(oldWatcher).not.toHaveBeenCalled();

    live.dispose();
  });

  it('tracks connected, reconnecting, and offline states and supports reconnectNow()', async () => {
    vi.useFakeTimers();
    const streams: FakeEventSource[] = [];
    const doc = new FakeVisibilityDocument();
    const win = new FakeOnlineWindow();
    const fetchCalls: string[] = [];
    const fetchMock = vi.fn<typeof fetch>().mockImplementation((input) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      fetchCalls.push(url);
      if (url === '/api/busy') {
        return Promise.resolve(jsonResponse({ running: 0, queued: 0, approvals: [] }));
      }
      return Promise.resolve(
        jsonResponse({ running: 0, queued: 0, approvals: [], audio_questions: 0 }),
      );
    });
    const session = createSessionController({ fetchImpl: fetchMock });
    const seenStates: LiveConnectionState[] = [];

    const live = createLiveController({
      session,
      createEventSource: (url) => {
        const es = new FakeEventSource(url);
        streams.push(es);
        return es;
      },
      getDocument: () => doc,
      getWindow: () => win,
      isOnline: () => win.online,
    });

    const unsub = live.subscribeConnection((state) => {
      seenStates.push(state);
    });

    expect(live.getConnectionState()).toBe('connected');
    session.enterApp();
    expect(live.getConnectionState()).toBe('connected');

    // First error -> reconnecting
    streams[0]?.fail();
    expect(live.getConnectionState()).toBe('reconnecting');

    // Advance backoff so stream #2 opens, then second consecutive error -> offline
    await vi.advanceTimersByTimeAsync(1000);
    expect(streams).toHaveLength(2);
    streams[1]?.fail();
    expect(live.getConnectionState()).toBe('offline');

    // reconnectNow() clears backoff, sets reconnecting, probes /api/busy, reconnects SSE, and calls askCounts()
    const callsBefore = fetchCalls.length;
    live.reconnectNow();
    expect(live.getConnectionState()).toBe('reconnecting');
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchCalls.slice(callsBefore)).toContain('/api/busy');
    expect(fetchCalls.slice(callsBefore)).toContain('/api/counts');
    expect(streams).toHaveLength(3);

    // Valid message restores connected state
    streams[2]?.emit('[]', 'ok-1');
    expect(live.getConnectionState()).toBe('connected');

    // Browser offline/online events transition to offline and auto-reconnect
    win.setOnline(false);
    expect(live.getConnectionState()).toBe('offline');
    win.setOnline(true);
    expect(live.getConnectionState()).toBe('reconnecting');
    await vi.advanceTimersByTimeAsync(0);
    expect(streams).toHaveLength(4);
    streams[3]?.emit('[]', 'ok-2');
    expect(live.getConnectionState()).toBe('connected');

    expect(seenStates).toEqual([
      'reconnecting',
      'offline',
      'reconnecting',
      'connected',
      'offline',
      'reconnecting',
      'connected',
    ]);

    unsub();
    live.dispose();
  });

  it('publishes parsed busy payloads to onBusy while ignoring stale out-of-order or previous-session replies', async () => {
    const first = holdResponse(), staleSession = holdResponse(), seen: unknown[] = [];
    const fetchMock = vi.fn<typeof fetch>().mockReturnValueOnce(first.delayed)
      .mockResolvedValueOnce(jsonResponse({ running: 2, queued: 1, approvals: [], audio_questions: 0 })).mockReturnValueOnce(staleSession.delayed);
    const session = createSessionController({ fetchImpl: fetchMock });
    const live = createLiveController({ session, createEventSource: (url) => new FakeEventSource(url), onBusy: (b) => { seen.push(b); } });
    session.enterApp();
    const older = live.askBusy();
    await live.askBusy();
    expect(seen).toEqual([expect.objectContaining({ running: 2, queued: 1 })]);
    first.finish(jsonResponse({ running: 9, queued: 9, approvals: [], audio_questions: 0 }));
    await older;
    const oldSessionCall = live.askBusy();
    session.enterSignIn(); session.enterApp();
    staleSession.finish(jsonResponse({ running: 5, queued: 0, approvals: [], audio_questions: 0 }));
    await expect(oldSessionCall).rejects.toMatchObject({ name: 'AbortError' });
    expect(seen).toHaveLength(1);
    live.dispose();
  });
});
