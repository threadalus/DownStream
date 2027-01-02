import { parseConfigSnapshot, type ConfigSnapshot } from './schemas/config';
import { isRecord } from './schemas/primitives';

export type { ConfigSnapshot };

export const NO_ANSWER_MESSAGE =
  'DownStream stopped answering. Check that it is running, then try again.';
export const UNREADABLE_ANSWER_MESSAGE =
  'DownStream’s answer couldn’t be read. Reload the page, then try again.';

export type HttpMethod = 'GET' | 'HEAD' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

export class HttpError extends Error {
  readonly status: number;

  constructor(message: string, status: number, options?: ErrorOptions) {
    super(message, options);
    this.name = 'HttpError';
    this.status = status;
  }
}

export class UnauthorizedError extends HttpError {
  constructor(message = 'Sign in first', options?: ErrorOptions) {
    super(message, 401, options);
    this.name = 'UnauthorizedError';
  }
}

export function buildSaveConfigBody(
  config: ConfigSnapshot,
  unit: string | Record<string, unknown>,
  edits?: unknown,
  extra: Record<string, unknown> = {},
): Record<string, unknown> {
  if (!isRecord(config) || !isRecord(config.versions)) {
    throw new TypeError('Config snapshot is missing versions');
  }
  const units: Record<string, unknown> = typeof unit === 'string' ? { [unit]: edits } : unit;
  const body: Record<string, unknown> = {
    changed: Object.keys(units),
    base: config.versions,
    ...extra,
  };
  for (const [name, changes] of Object.entries(units)) {
    const colonIndex = name.indexOf(':');
    const section = colonIndex === -1 ? name : name.slice(0, colonIndex);
    const tvdb = colonIndex === -1 ? undefined : name.slice(colonIndex + 1);
    const replace = !tvdb && section === 'defaults';
    let value: unknown;
    if (Array.isArray(changes) || replace || !changes || typeof changes !== 'object') {
      value = changes;
    } else {
      const existing = tvdb ? config.series?.[tvdb] : config[section];
      value = { ...(isRecord(existing) ? existing : {}), ...changes };
    }
    if (tvdb) {
      const existingSeries = body['series'];
      const seriesMap = isRecord(existingSeries) ? existingSeries : {};
      seriesMap[tvdb] = value;
      body['series'] = seriesMap;
    } else {
      body[section] = value;
    }
  }
  return body;
}

export interface SessionScope {
  getGeneration(): number;
  getSignal(): AbortSignal;
  onUnauthorized(error: UnauthorizedError, generation: number): void;
}

export interface RequestOptions<T = unknown> {
  method?: HttpMethod;
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  abortWithSession?: boolean;
  validate?: (payload: unknown, response: Response) => T;
  /**
   * For a large answer read on every visit: while its text is the same as last time, gives back the same object and skips
   * reading it again. Never change what it returns.
   */
  reuseUnchanged?: boolean;
}

export interface HttpClientOptions {
  fetchImpl?: typeof fetch;
  session?: SessionScope;
}

export interface HttpClient {
  request<T = unknown>(path: string, options?: RequestOptions<T>): Promise<T>;
  saveConfig(
    config: ConfigSnapshot,
    unit: string | Record<string, unknown>,
    edits?: unknown,
    extra?: Record<string, unknown>,
  ): Promise<ConfigSnapshot>;
}

const SESSION_EXEMPT_PATHS = new Set<string>(['/api/login', '/api/session']);

function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === 'AbortError') ||
    (error instanceof Error && error.name === 'AbortError')
  );
}

export function createAbortError(message = 'The operation was aborted.'): Error {
  if (typeof DOMException !== 'undefined') {
    return new DOMException(message, 'AbortError');
  }
  const error = new Error(message);
  error.name = 'AbortError';
  return error;
}

interface CombinedSignal {
  signal: AbortSignal | undefined;
  cleanup: () => void;
}

function combineSignals(
  sessionSignal: AbortSignal | undefined,
  callerSignal: AbortSignal | undefined,
): CombinedSignal {
  if (!sessionSignal && !callerSignal) {
    return { signal: undefined, cleanup: () => {} };
  }
  if (sessionSignal && !callerSignal) {
    return { signal: sessionSignal, cleanup: () => {} };
  }
  if (!sessionSignal && callerSignal) {
    return { signal: callerSignal, cleanup: () => {} };
  }
  const controller = new AbortController();
  const s1 = sessionSignal as AbortSignal;
  const s2 = callerSignal as AbortSignal;
  const abortFrom = (source: AbortSignal) => {
    if (!controller.signal.aborted) {
      controller.abort(source.reason ?? createAbortError());
    }
  };
  if (s1.aborted) {
    abortFrom(s1);
    return { signal: controller.signal, cleanup: () => {} };
  }
  if (s2.aborted) {
    abortFrom(s2);
    return { signal: controller.signal, cleanup: () => {} };
  }
  const onS1 = () => {
    abortFrom(s1);
  };
  const onS2 = () => {
    abortFrom(s2);
  };
  s1.addEventListener('abort', onS1, { once: true });
  s2.addEventListener('abort', onS2, { once: true });
  return {
    signal: controller.signal,
    cleanup: () => {
      s1.removeEventListener('abort', onS1);
      s2.removeEventListener('abort', onS2);
    },
  };
}

function extractTextError(response: Response, text: string): string {
  const contentType = response.headers.get('Content-Type');
  const own = contentType?.startsWith('text/plain') ? text.trim() : '';
  return own || `${String(response.status)} ${response.statusText}`.trim();
}

export function createHttpClient(options: HttpClientOptions = {}): HttpClient {
  const getFetch = (): typeof fetch => options.fetchImpl ?? globalThis.fetch.bind(globalThis);
  const lastAnswers = new Map<string, { readonly text: string; readonly value: unknown }>();

  async function execute<T>(
    path: string,
    requestOptions: RequestOptions<T> | undefined,
  ): Promise<T> {
    const body = requestOptions?.body;
    const method: HttpMethod = requestOptions?.method ?? (body === undefined ? 'GET' : 'POST');
    const session = options.session;
    const shouldScopeToSession =
      session !== undefined &&
      (requestOptions?.abortWithSession ?? !SESSION_EXEMPT_PATHS.has(path));

    const generation = session?.getGeneration() ?? 0;
    const sessionSignal = shouldScopeToSession ? session.getSignal() : undefined;
    const callerSignal = requestOptions?.signal;

    if (sessionSignal?.aborted) {
      const reason: unknown = sessionSignal.reason;
      throw reason instanceof Error ? reason : createAbortError();
    }

    const headers: Record<string, string> = {
      'X-DownStream': '1',
      ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
      ...requestOptions?.headers,
    };

    const { signal, cleanup } = combineSignals(sessionSignal, callerSignal);
    const fetchInit: RequestInit = {
      method,
      headers,
      credentials: 'same-origin',
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      ...(signal === undefined ? {} : { signal }),
    };

    let response: Response;
    let text: string;
    try {
      // Single fetch attempt with zero automatic retries (critical for mutations).
      response = await getFetch()(path, fetchInit);
      text = await response.text();
    } catch (error: unknown) {
      if (sessionSignal?.aborted) {
        const reason: unknown = sessionSignal.reason;
        throw reason instanceof Error ? reason : createAbortError();
      }
      if (callerSignal?.aborted || isAbortError(error)) {
        const reason: unknown = callerSignal?.reason;
        if (reason instanceof Error) {
          throw reason;
        }
        throw error instanceof Error ? error : createAbortError();
      }
      throw new HttpError(NO_ANSWER_MESSAGE, 0, { cause: error });
    } finally {
      cleanup();
    }

    if (sessionSignal?.aborted) {
      const reason: unknown = sessionSignal.reason;
      throw reason instanceof Error ? reason : createAbortError();
    }

    if (response.status === 401 && path !== '/api/login') {
      const error = new UnauthorizedError(extractTextError(response, text));
      session?.onUnauthorized(error, generation);
      throw error;
    }

    if (!response.ok) {
      throw new HttpError(extractTextError(response, text), response.status);
    }

    const reuse = requestOptions?.reuseUnchanged === true && sessionSignal !== undefined;
    const last = reuse ? lastAnswers.get(path) : undefined;
    if (last?.text === text) {
      return last.value as T;
    }

    let parsed: unknown;
    try {
      parsed = text ? (JSON.parse(text) as unknown) : null;
    } catch (error: unknown) {
      throw new HttpError(UNREADABLE_ANSWER_MESSAGE, response.status, { cause: error });
    }

    const value = requestOptions?.validate ? requestOptions.validate(parsed, response) : (parsed as T);
    if (reuse) {
      // What one session read is dropped with it.
      if (lastAnswers.size === 0) {
        sessionSignal.addEventListener('abort', () => { lastAnswers.clear(); }, { once: true });
      }
      lastAnswers.set(path, { text, value });
    }
    return value;
  }

  return {
    request<T = unknown>(path: string, requestOptions?: RequestOptions<T>): Promise<T> {
      return execute(path, requestOptions);
    },

    saveConfig(
      config: ConfigSnapshot,
      unit: string | Record<string, unknown>,
      edits?: unknown,
      extra: Record<string, unknown> = {},
    ): Promise<ConfigSnapshot> {
      const body = buildSaveConfigBody(config, unit, edits, extra);
      return execute('/api/ui/config', {
        method: 'PUT',
        body,
        validate: parseConfigSnapshot,
      });
    },
  };
}
