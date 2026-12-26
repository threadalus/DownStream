import { useQuery } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState, type SyntheticEvent } from 'react';
import { isRecord } from '../../api/schemas/primitives';
import { useAppRuntime, useAppState } from '../../app/index';
import { inboxQueryOptions } from '../../query/index';
import { Glyph, Icon, SafeImage, say } from '../../ui/index';
import { useRemoteLoginInputMutation } from './queries';
import { asAppState } from './seriesHelpers';
import type { SeriesItem } from './types';

interface RemoteAskAction {
  id?: string;
  kind?: string;
  login?: string;
  service?: string;
  remote?: string;
  text?: string;
  done?: boolean;
}

interface RemoteAskItem {
  id: string;
  action: RemoteAskAction;
}

export interface RemoteAskBannerProps {
  active: boolean;
  series: SeriesItem;
  services: readonly string[];
  waitingLabel: string;
}

function RemoteAskBannerActive({
  series,
  services,
  waitingLabel,
}: Omit<RemoteAskBannerProps, 'active'>) {
  const runtime = useAppRuntime();
  const { state: rawState, svc } = useAppState();
  const state = asAppState(rawState);

  const inboxQuery = useQuery({ ...inboxQueryOptions(runtime.http), refetchInterval: 2_000 });
  const submitMutation = useRemoteLoginInputMutation(runtime.http);
  const { reset: resetSubmit } = submitMutation;
  const [sentId, setSentId] = useState('');
  const [answerText, setAnswerText] = useState('');
  const lastAnnouncedIdRef = useRef('');

  const servicesKey = services.join(',');
  const shown = useMemo<RemoteAskItem | null>(() => {
    const box = inboxQuery.data;
    if (!box) return null;
    const allowed = servicesKey ? servicesKey.split(',') : [];
    const knownServices = state?.services ?? [];
    const open: RemoteAskItem[] = [];
    for (const raw of box.items) {
      const action = raw['action'];
      const id = typeof raw['id'] === 'string' ? raw['id'] : '';
      if (id && isRecord(action) && action['kind'] === 'input' && !action['done']
        && typeof action['id'] === 'string' && action['id'].startsWith('rl-')) {
        open.push({ id, action });
      }
    }
    return (
      open.find((i) => i.action.service && allowed.includes(i.action.service)) ??
      open.find((i) => !i.action.service || !knownServices.includes(i.action.service)) ??
      null
    );
  }, [inboxQuery.data, servicesKey, state?.services]);

  const shownId = shown?.id ?? null;
  const [prevShownId, setPrevShownId] = useState<string | null>(shownId);
  if (prevShownId !== shownId) {
    setPrevShownId(shownId);
    setAnswerText('');
  }

  useEffect(() => {
    resetSubmit();
  }, [shownId, resetSubmit]);

  useEffect(() => {
    if (shown && shown.id !== lastAnnouncedIdRef.current) {
      lastAnnouncedIdRef.current = shown.id;
      if (shown.action.text) say(shown.action.text);
    }
  }, [shown]);

  if (!shown) {
    return null;
  }

  const action = shown.action;
  const loginId = action.login ?? '';
  const questionText = action.text ?? '';
  const headingId = `rq-${loginId}`;
  const isWaiting = sentId === shown.id;
  const sending = submitMutation.isPending;
  const error = submitMutation.error && submitMutation.variables.itemId === shown.id ? submitMutation.error.message : '';
  const ambientSrc = series.fanart || series.poster;

  const handleSubmit = (event: SyntheticEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitMutation.isPending || !loginId) return;
    submitMutation.mutate(
      { itemId: shown.id, loginId, response: answerText.trim() },
      {
        onSuccess: (_data, { itemId }) => { setSentId(itemId); say('Sent'); },
        onError: (caught) => { say(caught.message); },
      },
    );
  };

  return (
    <div data-ask="">
      <section className="stage card ask" aria-labelledby={headingId}>
        {ambientSrc ? (
          <div className="amb" aria-hidden="true">
            <SafeImage src={ambientSrc} alt="" />
          </div>
        ) : null}
        {series.fanart ? (
          <div className="band">
            <SafeImage src={series.fanart} alt="" />
          </div>
        ) : null}
        <div className="copy">
          <div className="who">
            <Glyph tone="warn" icon="ask" />
            Needs Your Answer
          </div>
          <div className="ttl">
            <b>{action.service ? svc(action.service) : ''}</b>
            {action.remote ? ` · Remote server ${action.remote}` : ''}
          </div>
          <h2
            className={Array.from(questionText).length > 90 ? 'q long' : 'q'}
            id={headingId}
          >
            {questionText}
          </h2>
          {isWaiting ? (
            <div className="wait" role="status">
              <span className="spin" aria-hidden="true" />
              {waitingLabel}
            </div>
          ) : (
            <>
              <form data-remote={loginId} noValidate onSubmit={handleSubmit}>
                <input
                  className="field"
                  name="answer"
                  aria-labelledby={headingId}
                  autoComplete="one-time-code"
                  inputMode={/\b\d+-digit\b/i.test(questionText) ? 'numeric' : undefined}
                  value={answerText}
                  onChange={(event) => {
                    setAnswerText(event.target.value);
                  }}
                />
                <button
                  className="btn primary"
                  type="submit"
                  aria-busy={sending ? 'true' : undefined}
                  aria-label={sending ? 'Sending' : undefined}
                >
                  {sending ? <span className="spin" /> : 'Send'}
                </button>
              </form>
              {error ? (
                <p className="fnote bad">
                  <Icon name="alert" />
                  {error}
                </p>
              ) : null}
            </>
          )}
        </div>
      </section>
    </div>
  );
}

export function RemoteAskBanner({ active, ...rest }: RemoteAskBannerProps) {
  if (!active) {
    return null;
  }
  return <RemoteAskBannerActive {...rest} />;
}
