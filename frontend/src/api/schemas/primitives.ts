export class PayloadValidationError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'PayloadValidationError';
  }
}

export type FieldKind = 'string' | 'boolean' | 'number' | 'record' | 'string[]' | 'string|boolean' | 'string|number';

export const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v);
export const isFiniteNumber = (v: unknown): v is number =>
  typeof v === 'number' && Number.isFinite(v);

export function expectRecord(raw: unknown, field: string): Record<string, unknown> {
  if (!isRecord(raw)) throw new PayloadValidationError(`${field} must be an object`);
  return raw;
}
export function expectArray(raw: unknown, field: string): unknown[] {
  if (!Array.isArray(raw)) throw new PayloadValidationError(`${field} must be an array`);
  return raw;
}
export function expectStringArray(raw: unknown, field: string): string[] {
  return expectArray(raw, field).map((item, i) => {
    if (typeof item !== 'string') throw new PayloadValidationError(`${field}[${String(i)}] must be a string`);
    return item;
  });
}
export function defineOwn<T>(target: Partial<Record<string, T>>, key: string, value: T): void {
  Object.defineProperty(target, key, { value, enumerable: true, writable: true, configurable: true });
}
export function expectStringRecord(raw: unknown, field: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(expectRecord(raw, field))) {
    if (typeof v !== 'string') throw new PayloadValidationError(`${field}["${k}"] must be a string`);
    defineOwn(out, k, v);
  }
  return out;
}
export function parseRecords<T>(raw: unknown, field: string, fn: (rec: Record<string, unknown>, prefix: string) => T): T[] {
  return expectArray(raw, field).map((item, i) => fn(expectRecord(item, `${field}[${String(i)}]`), `${field}[${String(i)}]`));
}
export function checkFields(rec: Record<string, unknown>, prefix: string, specs: Readonly<Record<string, FieldKind>>, required = false): void {
  for (const [k, kind] of Object.entries(specs)) {
    const val = rec[k], label = `${prefix}.${k}`;
    if (val === undefined) { if (required) throw new PayloadValidationError(`${label} is required`); continue; }
    if (kind === 'string' && typeof val !== 'string') throw new PayloadValidationError(`${label} must be a string`);
    else if (kind === 'boolean' && typeof val !== 'boolean') throw new PayloadValidationError(`${label} must be a boolean`);
    else if (kind === 'number' && !isFiniteNumber(val)) throw new PayloadValidationError(`${label} must be a finite number`);
    else if (kind === 'record' && !isRecord(val)) throw new PayloadValidationError(`${label} must be an object`);
    else if (kind === 'string[]') expectStringArray(val, label);
    else if (kind === 'string|boolean' && typeof val !== 'string' && typeof val !== 'boolean') throw new PayloadValidationError(`${label} must be a string or boolean`);
    else if (kind === 'string|number' && typeof val !== 'string' && !isFiniteNumber(val)) throw new PayloadValidationError(`${label} must be a string or finite number`);
  }
}
