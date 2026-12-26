import { RiEyeLine, RiEyeOffLine } from '@remixicon/react';
import { useMutation } from '@tanstack/react-query';
import { useId, useState } from 'react';
import { useAppRuntime } from '../../app/index';
import { HttpError } from '../../api/index';
import { say } from '../announcer';
import './board.css';

interface EyeToggleProps {
  active: boolean;
  label: string;
  pending: boolean;
  error: string;
  onToggle: () => void;
}

export function EyeToggle({ active, label, pending, error, onToggle }: EyeToggleProps) {
  const tooltip = useId();
  const Eye = active ? RiEyeLine : RiEyeOffLine;
  return (
    <div className="board-eye">
      <button
        type="button"
        aria-label={label}
        aria-describedby={tooltip}
        aria-pressed={active}
        aria-busy={pending}
        disabled={pending}
        onClick={onToggle}
      >
        <Eye size={21} aria-hidden />
      </button>
      <span id={tooltip} role="tooltip">
        {label}
      </span>
      {error && <span role="alert">{error}</span>}
    </div>
  );
}

interface MonitorProps {
  url: string;
  id: number | undefined;
  monitored: boolean | undefined;
  refresh: () => void;
}

export function MonitorButton({ url, id, monitored, refresh }: MonitorProps) {
  const runtime = useAppRuntime();
  const [error, setError] = useState('');
  const mutation = useMutation<
    { monitored: boolean },
    Error,
    { id: number; expected: boolean; monitored: boolean }
  >({
    mutationFn: (body) =>
      runtime.http.request<{ monitored: boolean }>(url, { method: 'PUT', body }),
    onSuccess: (saved, vars) => {
      if (saved.monitored !== vars.monitored) {
        setError('Monitoring change was not confirmed.');
        return;
      }
      say(saved.monitored ? 'Monitored' : 'Unmonitored');
      refresh();
    },
    onError: (cause) => {
      setError(cause.message || 'Could not change monitoring.');
      if (cause instanceof HttpError && cause.status === 409) refresh();
    },
  });
  if (!id || typeof monitored !== 'boolean') return null;
  const label = monitored ? 'Monitored' : 'Unmonitored';
  return (
    <EyeToggle
      active={monitored}
      label={label}
      pending={mutation.isPending}
      error={error}
      onToggle={() => {
        if (mutation.isPending) return;
        setError('');
        mutation.mutate({ id, expected: monitored, monitored: !monitored });
      }}
    />
  );
}
