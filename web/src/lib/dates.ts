const WEEKDAYS_ZH = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"] as const;
const MS_PER_DAY = 86_400_000;

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

function parseDayParts(dayStr: string): [number, number, number] {
  const match = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec((dayStr || "").trim());
  if (!match) {
    const now = new Date();
    return [now.getFullYear(), now.getMonth() + 1, now.getDate()];
  }
  return [Number(match[1]), Number(match[2]), Number(match[3])];
}

function formatUtcDay(dt: Date): string {
  return `${dt.getUTCFullYear()}-${pad2(dt.getUTCMonth() + 1)}-${pad2(dt.getUTCDate())}`;
}

function isoWeekMondayUtc(isoWeek: string): Date {
  const match = /^(\d{4})-W(\d{1,2})$/i.exec((isoWeek || "").trim());
  if (!match) {
    const [y, m, d] = parseDayParts(isoWeek);
    const dt = new Date(Date.UTC(y, m - 1, d));
    const dow = dt.getUTCDay() || 7;
    dt.setUTCDate(dt.getUTCDate() - (dow - 1));
    return dt;
  }
  const year = Number(match[1]);
  const week = Number(match[2]);
  const jan4 = new Date(Date.UTC(year, 0, 4));
  const jan4Dow = jan4.getUTCDay() || 7;
  const week1Monday = new Date(Date.UTC(year, 0, 4 - (jan4Dow - 1)));
  week1Monday.setUTCDate(week1Monday.getUTCDate() + (week - 1) * 7);
  return week1Monday;
}

/** Local calendar date as `YYYY-MM-DD`. */
export function todayStr(): string {
  const now = new Date();
  return `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`;
}

/** Format `YYYY-MM-DD` as `12月29日 周二`. */
export function formatDayZh(dayStr: string): string {
  const [y, m, d] = parseDayParts(dayStr);
  const dt = new Date(Date.UTC(y, m - 1, d));
  const weekday = WEEKDAYS_ZH[dt.getUTCDay()];
  return `${m}月${d}日 ${weekday}`;
}

/** Format `YYYY-MM-DD` as `12-29`. */
export function formatShortDay(dayStr: string): string {
  const [, m, d] = parseDayParts(dayStr);
  return `${pad2(m)}-${pad2(d)}`;
}

/** Return ISO-8601 week key such as `2026-W52` for the given `YYYY-MM-DD`. */
export function getIsoWeek(dayStr?: string): string {
  const [y, m, d] = parseDayParts(dayStr ?? todayStr());
  const dt = new Date(Date.UTC(y, m - 1, d));
  const dow = dt.getUTCDay() || 7;
  dt.setUTCDate(dt.getUTCDate() + 4 - dow);
  const isoYear = dt.getUTCFullYear();
  const yearStart = new Date(Date.UTC(isoYear, 0, 1));
  const weekNo = Math.ceil(((dt.getTime() - yearStart.getTime()) / MS_PER_DAY + 1) / 7);
  return `${isoYear}-W${pad2(weekNo)}`;
}

/** Return the 7 `YYYY-MM-DD` strings from Monday through Sunday for an ISO week. */
export function getWeekDays(isoWeek: string): string[] {
  const mon = isoWeekMondayUtc(isoWeek);
  const days: string[] = [];
  for (let i = 0; i < 7; i += 1) {
    const cur = new Date(mon.getTime() + i * MS_PER_DAY);
    days.push(formatUtcDay(cur));
  }
  return days;
}

/** Shift an ISO week key (`YYYY-Www`) by `delta` weeks. */
export function shiftIsoWeek(isoWeek: string, delta: number): string {
  const mon = isoWeekMondayUtc(isoWeek);
  mon.setUTCDate(mon.getUTCDate() + delta * 7);
  return getIsoWeek(formatUtcDay(mon));
}

/** Shift a `YYYY-MM-DD` date string by `deltaDays` calendar days (DST-safe). */
export function shiftDay(dayStr: string, deltaDays: number): string {
  const [y, m, d] = parseDayParts(dayStr);
  const dt = new Date(Date.UTC(y, m - 1, d));
  dt.setUTCDate(dt.getUTCDate() + deltaDays);
  return formatUtcDay(dt);
}

/** Format an ISO timestamp, epoch ms, `Date`, or `HH:MM` string as `HH:MM`. */
export function formatClockTime(value: string | number | Date | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "string") {
    const hhmm = /^\s*(\d{1,2}):(\d{2})(?::\d{2})?\s*$/.exec(value);
    if (hhmm) {
      const h = Number(hhmm[1]);
      const min = Number(hhmm[2]);
      if (h >= 0 && h < 24 && min >= 0 && min < 60) {
        return `${pad2(h)}:${pad2(min)}`;
      }
    }
  }
  const dt = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(dt.getTime())) return "—";
  return `${pad2(dt.getHours())}:${pad2(dt.getMinutes())}`;
}

/** Format a duration in minutes into concise Chinese (e.g. `1 小时 25 分钟`). */
export function formatDurationMinutes(minutes: number): string {
  if (!Number.isFinite(minutes) || minutes <= 0) return "0 分钟";
  const rounded = Math.round(minutes);
  const hours = Math.floor(rounded / 60);
  const mins = rounded % 60;
  if (hours === 0) return `${mins} 分钟`;
  if (mins === 0) return `${hours} 小时`;
  return `${hours} 小时 ${mins} 分钟`;
}
