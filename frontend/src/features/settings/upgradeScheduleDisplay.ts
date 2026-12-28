import { day } from '../../ui/index';

export interface UpgradeScheduleView {
  checked: string | null;
  next: string | null;
  due: boolean;
  timezone: string | undefined;
}

function yearInZone(at: string | number | Date, timeZone: string | undefined): string {
  return day(at, { year: 'numeric', timeZone });
}

function stamp(at: string, timeZone: string | undefined, peer: string | null): string {
  const yearsDiffer = peer !== null
    && yearInZone(at, timeZone) !== yearInZone(peer, timeZone);
  const notThisYear = yearInZone(at, timeZone) !== yearInZone(Date.now(), timeZone);
  return day(at, {
    day: 'numeric',
    month: 'short',
    ...(yearsDiffer || notThisYear ? { year: 'numeric' } : {}),
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
    timeZone,
  });
}

export const UpgradeScheduleDisplay = {
  yearInZone,
  stamp,
  lastCheck(schedule: UpgradeScheduleView): string {
    return schedule.checked
      ? stamp(schedule.checked, schedule.timezone, schedule.next)
      : 'Never';
  },
  nextCheck(schedule: UpgradeScheduleView): string {
    if (schedule.due) {
      return 'Due now';
    }
    return schedule.next
      ? stamp(schedule.next, schedule.timezone, schedule.checked)
      : 'Off';
  },
};