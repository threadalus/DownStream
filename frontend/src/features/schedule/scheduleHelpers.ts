import { queryOptions } from '@tanstack/react-query';
import type { HttpClient } from '../../api/index';
import { queryKeys } from '../../query/keys';

export type ScheduleViewMode = 'day' | 'week';
export type ReleaseFilter = 'all' | 'tv' | 'movies' | 'changes';

export interface CalendarEpisode {
  tvdbId: number;
  series: string;
  sxxeyy: string;
  title?: string;
  release?: string;
  airDateUtc?: string;
  hasFile?: boolean;
  waitingImport?: boolean;
  managed?: boolean;
  finale?: string;
}

export interface LateEpisode {
  tvdbId: number;
  episodeId?: number;
  series: string;
  sxxeyy: string;
  title?: string;
  release?: string;
  airDateUtc?: string;
  run?: string;
}

export interface SchedulePayload {
  nextSync: string;
  missing: LateEpisode[];
}

export interface ScheduleMovie {
  tmdbId: number;
  title: string;
  poster?: string | null;
  fanart?: string | null;
  digitalRelease?: string | null;
}

export interface ScheduleDayBucket {
  readonly key: string;
  readonly films: ScheduleMovie[];
  readonly eps: CalendarEpisode[];
}

// One of each: making a formatter costs far more than using it.
const shortDate = new Intl.DateTimeFormat('en-AU', { day: 'numeric', month: 'short' });
const shortWeekday = new Intl.DateTimeFormat('en-AU', { weekday: 'short' });
const longDate = new Intl.DateTimeFormat('en-AU', { weekday: 'long', day: 'numeric', month: 'short' });
const clockTime = new Intl.DateTimeFormat('en-AU', { hour: 'numeric', minute: '2-digit', hour12: true });

/** A day that can't be read says so, as Date's own formatting does, instead of throwing. */
const formatDay = (format: Intl.DateTimeFormat, date: Date): string =>
  Number.isFinite(date.getTime()) ? format.format(date) : 'Invalid Date';

export const DATE_CHANGE_THRESHOLD_MS = 5 * 60 * 1000;

const DAY_KEY_RE = /^(\d{4})-(\d{2})-(\d{2})/;

export function localDayKey(atMs: number): string {
  const d = new Date(atMs);
  const y = String(d.getFullYear());
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const dt = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${dt}`;
}

export function parseLocalDayKey(dayKey: string): Date {
  const match = DAY_KEY_RE.exec(dayKey);
  if (!match) {
    return new Date(Number.NaN);
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const dt = Number(match[3]);
  return new Date(year, month - 1, dt, 12, 0, 0, 0);
}

export function shiftLocalDayKey(dayKey: string, offsetDays: number): string {
  const d = parseLocalDayKey(dayKey);
  d.setDate(d.getDate() + offsetDays);
  return localDayKey(d.getTime());
}

export function weekDayKeys(startKey: string): string[] {
  return Array.from({ length: 7 }, (_, i) => shiftLocalDayKey(startKey, i));
}

export function dayDiff(dayKey: string, todayKey: string): number {
  const a = parseLocalDayKey(dayKey).getTime();
  const b = parseLocalDayKey(todayKey).getTime();
  return Math.round((a - b) / 86_400_000);
}

export function releaseCalendarPath(start: string, days: number): string {
  const earlyDays = 14;
  const lookback = 2;
  return `/api/calendar?start=${shiftLocalDayKey(start, -lookback)}&days=${String(days + lookback + earlyDays + 1)}`;
}

export function calendarWeekQueryOptions(http: HttpClient, start: string) {
  return queryOptions<CalendarEpisode[]>({
    queryKey: [...queryKeys.calendar, 'schedule', start],
    queryFn: ({ signal }) => http.request<CalendarEpisode[]>(releaseCalendarPath(start, 7), { signal }),
  });
}

export function scheduleQueryOptions(http: HttpClient) {
  return queryOptions<SchedulePayload>({
    queryKey: ['schedule'],
    queryFn: ({ signal }) => http.request<SchedulePayload>('/api/schedule', { signal }),
  });
}

export function epAtMs(ep: { release?: string | null; airDateUtc?: string | null }): number {
  return Date.parse(ep.release || ep.airDateUtc || '');
}

export function movieDayKey(digitalRelease: string | null | undefined): string | null {
  if (!digitalRelease) {
    return null;
  }
  const match = DAY_KEY_RE.exec(digitalRelease.trim());
  return match ? match[0] : null;
}

export function isDateChanged(ep: Pick<CalendarEpisode, 'release' | 'airDateUtc'>): boolean {
  if (!ep.release || !ep.airDateUtc) {
    return false;
  }
  const releaseMs = Date.parse(ep.release);
  const airMs = Date.parse(ep.airDateUtc);
  if (!Number.isFinite(releaseMs) || !Number.isFinite(airMs)) {
    return false;
  }
  return Math.abs(releaseMs - airMs) > DATE_CHANGE_THRESHOLD_MS;
}

export function shortDateLabel(dayKey: string): string {
  return formatDay(shortDate, parseLocalDayKey(dayKey));
}

export function spanLabel(startKey: string): string {
  return `${shortDateLabel(startKey)} – ${shortDateLabel(shiftLocalDayKey(startKey, 6))}`;
}

export function stripWeekday(dayKey: string): string {
  return formatDay(shortWeekday, parseLocalDayKey(dayKey));
}

export function stripDayNumber(dayKey: string): number {
  return parseLocalDayKey(dayKey).getDate();
}

export function dayHeading(dayKey: string, todayKey: string): string {
  const diff = dayDiff(dayKey, todayKey);
  if (diff === 0) {
    return `Today · ${shortDateLabel(dayKey)}`;
  }
  if (diff === 1) {
    return `Tomorrow · ${shortDateLabel(dayKey)}`;
  }
  if (diff === -1) {
    return `Yesterday · ${shortDateLabel(dayKey)}`;
  }
  return formatDay(longDate, parseLocalDayKey(dayKey));
}

export function formatReleaseTime(atMs: number): string {
  if (!Number.isFinite(atMs)) {
    return '';
  }
  return clockTime
    .format(atMs)
    .replace(/\u202f/g, ' ')
    .toLowerCase();
}

export function movedFromLabel(ep: Pick<CalendarEpisode, 'release' | 'airDateUtc'>): string | null {
  if (!isDateChanged(ep) || !ep.airDateUtc) {
    return null;
  }
  const airMs = Date.parse(ep.airDateUtc);
  return `Moved from ${shortDateLabel(localDayKey(airMs))} · ${formatReleaseTime(airMs)}`;
}

export function buildWeekBuckets(input: {
  start: string;
  cal: readonly CalendarEpisode[];
  movies: readonly ScheduleMovie[];
  hiddenSet: ReadonlySet<number>;
  filter: ReleaseFilter;
}): ScheduleDayBucket[] {
  const keys = weekDayKeys(input.start);
  const buckets = new Map<string, { key: string; films: ScheduleMovie[]; eps: CalendarEpisode[] }>();
  for (const key of keys) {
    buckets.set(key, { key, films: [], eps: [] });
  }

  if (input.filter === 'all' || input.filter === 'movies') {
    for (const movie of input.movies) {
      const key = movieDayKey(movie.digitalRelease);
      const bucket = key ? buckets.get(key) : undefined;
      if (bucket) {
        bucket.films.push(movie);
      }
    }
  }

  if (input.filter !== 'movies') {
    for (const ep of input.cal) {
      if (input.hiddenSet.has(ep.tvdbId)) {
        continue;
      }
      if (input.filter === 'changes' && !isDateChanged(ep)) {
        continue;
      }
      const ms = epAtMs(ep);
      if (!Number.isFinite(ms)) {
        continue;
      }
      const bucket = buckets.get(localDayKey(ms));
      if (bucket) {
        bucket.eps.push(ep);
      }
    }
  }

  return [...buckets.values()].map((bucket) => {
    bucket.films.sort((a, b) => a.title.localeCompare(b.title));
    bucket.eps.sort((a, b) => epAtMs(a) - epAtMs(b));
    return bucket;
  });
}

export function firstNonEmptyDayIndex(buckets: readonly ScheduleDayBucket[]): number {
  const idx = buckets.findIndex((b) => b.films.length + b.eps.length > 0);
  return idx >= 0 ? idx : 0;
}

export function formatNextSyncLabel(
  nextSync: string | null | undefined,
  nowMs: number = Date.now(),
): string | null {
  const raw = nextSync?.trim();
  if (!raw) {
    return null;
  }
  const ms = Date.parse(raw);
  if (!Number.isFinite(ms)) {
    return `Next sync · ${raw}`;
  }
  const diffMs = ms - nowMs;
  if (diffMs > 0 && diffMs <= 120 * 60 * 1000) {
    const mins = Math.max(1, Math.round(diffMs / 60_000));
    return `Next sync in ${String(mins)} min`;
  }
  if (diffMs > -60_000 && diffMs <= 0) {
    return 'Next sync soon';
  }
  return `Next sync · ${formatReleaseTime(ms)}`;
}

export function buildIssueSummary(radarrOffline: boolean, lateCount: number): string {
  const parts: string[] = [];
  if (radarrOffline) {
    parts.push('Movies unavailable');
  }
  if (lateCount > 0) {
    parts.push(`${String(lateCount)} late ${lateCount === 1 ? 'episode' : 'episodes'}`);
  }
  return parts.length > 0 ? parts.join(' · ') : 'All clear';
}

export function formatTimezoneLabel(timezone: string | null | undefined): string {
  const resolved =
    timezone?.trim() ||
    (typeof Intl !== 'undefined' ? Intl.DateTimeFormat().resolvedOptions().timeZone : '') ||
    'UTC';
  if (resolved === 'UTC' || resolved === 'Etc/UTC') {
    return 'UTC';
  }
  const city = resolved.split('/').pop()?.replace(/_/g, ' ') || resolved;
  return `${city} time`;
}
