import { afterEach, describe, expect, it, vi } from 'vitest';
import { UpgradeScheduleDisplay } from './upgradeScheduleDisplay';

describe('UpgradeScheduleDisplay', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllEnvs();
  });

  it('shows the year on both checks when they fall in different calendar years', () => {
    vi.stubEnv('TZ', 'UTC');
    vi.useFakeTimers({ now: new Date('2026-12-15T12:00:00Z') });

    const schedule = {
      checked: '2026-11-30T16:10:00Z',
      next: '2027-11-30T16:10:00Z',
      due: false,
      timezone: 'Australia/Melbourne',
    };

    expect(UpgradeScheduleDisplay.lastCheck(schedule)).toBe('1 Dec 2026, 03:10');
    expect(UpgradeScheduleDisplay.nextCheck(schedule)).toBe('1 Dec 2027, 03:10');
  });

  it('omits the year when both checks are in the same year as today', () => {
    vi.stubEnv('TZ', 'UTC');
    vi.useFakeTimers({ now: new Date('2026-06-01T12:00:00Z') });

    const schedule = {
      checked: '2026-05-01T14:00:00Z',
      next: '2026-06-01T14:00:00Z',
      due: false,
      timezone: 'UTC',
    };

    expect(UpgradeScheduleDisplay.lastCheck(schedule)).toBe('1 May, 14:00');
    expect(UpgradeScheduleDisplay.nextCheck(schedule)).toBe('1 June, 14:00');
  });

  it('formats every stamp in the schedule time zone', () => {
    vi.stubEnv('TZ', 'UTC');
    vi.useFakeTimers({ now: new Date('2026-06-01T12:00:00Z') });

    const at = '2026-06-01T03:10:00Z';
    expect(
      UpgradeScheduleDisplay.stamp(at, 'Australia/Melbourne', null),
    ).toBe('1 June, 13:10');
    expect(
      UpgradeScheduleDisplay.stamp(at, 'UTC', null),
    ).toBe('1 June, 03:10');
  });
});