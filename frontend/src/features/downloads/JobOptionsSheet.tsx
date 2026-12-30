import { useState } from 'react';
import { Field, Sheet } from '../../ui/index';
import { ExplicitEmptyControls } from '../options/ExplicitEmptyControls';
import {
  eeStateFromOptions,
  fmtOpts,
  mergeOpts,
  parseOpts,
  type OptionSpec,
  type ExplicitEmptyEntry,
  splitDisabled,
} from '../options/explicitEmpty';

export interface RetryPayload {
  episodeIds: number[];
  batch?: string;
}

export interface JobOptionsSheetProps {
  open: boolean;
  batch: string;
  service: string;
  retry: RetryPayload | null;
  initialOptions: Record<string, unknown>;
  initialServiceOptions: Record<string, unknown>;
  eeSpecs: readonly OptionSpec[];
  onClose: () => void;
  onSave: (payload: {
    service: string;
    options: Record<string, unknown>;
    service_options: Record<string, unknown>;
  }) => Promise<void>;
}

function JobOptionsSheetContent({
  service,
  retry,
  initialOptions,
  initialServiceOptions,
  eeSpecs,
  onClose,
  onSave,
}: Omit<JobOptionsSheetProps, 'open' | 'batch'>) {
  const eeSkip = new Set(eeSpecs.map((o) => o.flag));
  const [shown, disabled] = splitDisabled(initialOptions);
  const [shownService, disabledService] = splitDisabled(initialServiceOptions);
  const [optionsText, setOptionsText] = useState(() => fmtOpts(shown, eeSkip));
  const [serviceOptionsText, setServiceOptionsText] = useState(() => fmtOpts(shownService));
  const [eeMap, setEeMap] = useState<Record<string, ExplicitEmptyEntry>>(() =>
    eeStateFromOptions(initialOptions, eeSpecs),
  );

  return (
    <Sheet
      open
      title={retry ? 'Retry With Options' : 'Job Options'}
      action={retry ? 'Retry' : 'Save'}
      onClose={onClose}
      onSubmit={async () => {
        const merged = mergeOpts(optionsText, eeMap, eeSpecs);
        const svcOpts = parseOpts(serviceOptionsText);
        await onSave({
          service,
          options: { ...disabled, ...merged },
          service_options: { ...disabledService, ...svcOpts },
        });
      }}
    >
      <div className="group">
        <Field
          name="options"
          label="Download Options (--flag value)"
          type="textarea"
          value={optionsText}
          onChange={(e) => {
            setOptionsText(e.target.value);
          }}
        />
        <ExplicitEmptyControls
          prefix="job"
          values={eeMap}
          specs={eeSpecs}
          onChangeMode={(flag, mode) => {
            setEeMap((prev) => ({
              ...prev,
              [flag]: { mode, val: prev[flag]?.val ?? '' },
            }));
          }}
          onChangeValue={(flag, val) => {
            setEeMap((prev) => ({
              ...prev,
              [flag]: { mode: prev[flag]?.mode ?? 'custom', val },
            }));
          }}
        />
        <Field
          name="service_options"
          label="Service Options (--flag value)"
          type="textarea"
          value={serviceOptionsText}
          onChange={(e) => {
            setServiceOptionsText(e.target.value);
          }}
        />
      </div>
    </Sheet>
  );
}

export function JobOptionsSheet({ open, batch, ...rest }: JobOptionsSheetProps) {
  if (!open) {
    return null;
  }
  return <JobOptionsSheetContent key={batch} {...rest} />;
}
