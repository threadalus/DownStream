import { useRef } from 'react';
import { Icon } from '../../ui/index';
import { CLEAR_META, eeLabel, type ExplicitEmptyEntry, type ExplicitEmptyMap, type ExplicitEmptyMode, type OptionSpec } from './explicitEmpty';

export interface ExplicitEmptyControlsProps {
  prefix: 'def' | 'svc' | 'ser' | 'job';
  values: ExplicitEmptyMap;
  specs: readonly OptionSpec[];
  errors?: Readonly<Record<string, string | undefined>>;
  onClearError?: (name: string) => void;
  onChangeMode: (flag: string, mode: ExplicitEmptyMode) => void;
  onChangeValue: (flag: string, value: string) => void;
}

export function ExplicitEmptyControls({
  prefix,
  values,
  specs,
  errors,
  onClearError,
  onChangeMode,
  onChangeValue,
}: ExplicitEmptyControlsProps) {
  const inputRefs = useRef<Record<string, HTMLInputElement | null>>({});
  if (specs.length === 0) {
    return null;
  }
  return (
    <>
      {specs.map((spec) => {
        const key = spec.flag.slice(2);
        const id = `ee-${prefix}-${key}`;
        const label = eeLabel(spec.flag);
        const placeholder = CLEAR_META[spec.flag]?.[1] ?? '';
        const current = values[spec.flag] ?? ({ mode: 'inherit', val: '' } satisfies ExplicitEmptyEntry);
        const custom = current.mode === 'custom';
        const valueName = `${prefix}_v_${key}`;
        const error = errors?.[valueName];
        return (
          <div className="fcell" data-ee={spec.flag} key={spec.flag}>
            <label htmlFor={`${id}-m`}>{label}</label>
            <select
              className="field"
              id={`${id}-m`}
              name={`${prefix}_m_${key}`}
              data-ee-mode={spec.flag}
              value={current.mode}
              onChange={(event) => {
                const mode = event.target.value as ExplicitEmptyMode;
                onChangeMode(spec.flag, mode);
                if (mode !== 'custom') {
                  onClearError?.(valueName);
                } else {
                  queueMicrotask(() => inputRefs.current[spec.flag]?.focus());
                }
              }}
            >
              <option value="inherit">Inherit default</option>
              <option value="clear">Clear (empty)</option>
              <option value="custom">Custom</option>
            </select>
            <input
              ref={(element) => { inputRefs.current[spec.flag] = element; }}
              className="field"
              id={`${id}-v`}
              name={valueName}
              data-ee-val={spec.flag}
              aria-label={`${label} value`}
              value={current.val}
              placeholder={placeholder}
              hidden={!custom}
              disabled={!custom}
              aria-invalid={error ? 'true' : undefined}
              aria-describedby={error ? `${id}-v-error` : undefined}
              onChange={(event) => {
                onChangeValue(spec.flag, event.target.value);
                onClearError?.(valueName);
              }}
            />
            {error ? <p className="fnote bad" id={`${id}-v-error`} role="alert"><Icon name="alert" />{error}</p> : null}
          </div>
        );
      })}
    </>
  );
}
