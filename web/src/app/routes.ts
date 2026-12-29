export const SETTINGS_SECTIONS = [
  'compile',
  'sources',
  'tracks',
  'automation',
  'agents',
  'ledger',
  'privacy',
  'about',
] as const;

export type SettingsSection = (typeof SETTINGS_SECTIONS)[number];
export type ArchiveWeekView = 'stack' | 'week';
export type ArchiveDayTab = 'folio' | 'raw';

export type Route =
  | { name: 'root' }
  | { name: 'today'; filter?: string; event?: string }
  | {
      name: 'memory';
      status?: string;
      kind?: string;
      project?: string;
      q?: string;
      view?: string;
    }
  | { name: 'memory-detail'; id: string }
  | { name: 'archive' }
  | {
      name: 'archive-week';
      isoWeek: string;
      view?: ArchiveWeekView;
      day?: string;
    }
  | {
      name: 'archive-day';
      day: string;
      tab?: ArchiveDayTab;
      tile?: string;
      evidence?: string;
      rev?: string;
      event?: string;
    }
  | { name: 'settings'; section: SettingsSection }
  | { name: 'welcome'; step?: string }
  | { name: 'not-found'; pathname: string };

const SETTINGS_SECTION_SET: ReadonlySet<string> = new Set(SETTINGS_SECTIONS);

export function isSettingsSection(value: string): value is SettingsSection {
  return SETTINGS_SECTION_SET.has(value);
}

function decodeSegment(segment: string): string {
  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}

function normalizePathname(pathname: string): string {
  const withoutHash = pathname.split('#', 1)[0] ?? '/';
  const withoutQuery = withoutHash.split('?', 1)[0] ?? '/';
  const collapsed = withoutQuery.replace(/\/{2,}/g, '/');
  if (collapsed === '' || collapsed === '/') return '/';
  const trimmed = collapsed.replace(/\/+$/, '');
  return trimmed.startsWith('/') ? trimmed : `/${trimmed}`;
}

function getParam(params: URLSearchParams, key: string): string | undefined {
  const raw = params.get(key);
  if (raw === null || raw === '') return undefined;
  return raw;
}

function buildQuery(entries: Record<string, string | undefined>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(entries)) {
    if (value !== undefined && value !== '') {
      params.set(key, value);
    }
  }
  const serialized = params.toString();
  return serialized ? `?${serialized}` : '';
}

function compact<T extends Record<string, unknown>>(obj: T): T {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(obj)) {
    if (value !== undefined) {
      out[key] = value;
    }
  }
  return out as T;
}

export function parseRoute(pathname: string, search = ''): Route {
  const normalized = normalizePathname(pathname);
  const cleanSearch = search.split('#', 1)[0] ?? '';
  const params = new URLSearchParams(cleanSearch.startsWith('?') ? cleanSearch.slice(1) : cleanSearch);

  if (normalized === '/') {
    return { name: 'root' };
  }

  const parts = normalized.slice(1).split('/').map(decodeSegment);

  if (parts[0] === 'today' && parts.length === 1) {
    return compact({
      name: 'today' as const,
      filter: getParam(params, 'filter'),
      event: getParam(params, 'event'),
    });
  }

  if (parts[0] === 'memory') {
    if (parts.length === 1) {
      return compact({
        name: 'memory' as const,
        status: getParam(params, 'status'),
        kind: getParam(params, 'kind'),
        project: getParam(params, 'project'),
        q: getParam(params, 'q'),
        view: getParam(params, 'view'),
      });
    }
    if (parts.length === 2 && parts[1]) {
      return { name: 'memory-detail', id: parts[1] };
    }
  }

  if (parts[0] === 'archive') {
    if (parts.length === 1) {
      return { name: 'archive' };
    }
    if (parts[1] === 'week' && parts.length === 3 && parts[2]) {
      const rawView = getParam(params, 'view');
      const view: ArchiveWeekView | undefined =
        rawView === 'stack' || rawView === 'week' ? rawView : undefined;
      return compact({
        name: 'archive-week' as const,
        isoWeek: parts[2],
        view,
        day: getParam(params, 'day'),
      });
    }
    if (parts[1] === 'day' && parts.length === 3 && parts[2]) {
      const rawTab = getParam(params, 'tab');
      const tab: ArchiveDayTab | undefined =
        rawTab === 'folio' || rawTab === 'raw' ? rawTab : undefined;
      return compact({
        name: 'archive-day' as const,
        day: parts[2],
        tab,
        tile: getParam(params, 'tile'),
        evidence: getParam(params, 'evidence'),
        rev: getParam(params, 'rev'),
        event: getParam(params, 'event'),
      });
    }
  }

  if (parts[0] === 'settings' && parts.length <= 2) {
    const candidate = parts[1];
    const section: SettingsSection =
      candidate && isSettingsSection(candidate) ? candidate : 'compile';
    return { name: 'settings', section };
  }

  if (parts[0] === 'welcome' && parts.length === 1) {
    return compact({
      name: 'welcome' as const,
      step: getParam(params, 'step'),
    });
  }

  return { name: 'not-found', pathname: normalized };
}

export function buildPath(route: Route): string {
  switch (route.name) {
    case 'root':
      return '/';
    case 'today':
      return `/today${buildQuery({ filter: route.filter, event: route.event })}`;
    case 'memory':
      return `/memory${buildQuery({
        status: route.status,
        kind: route.kind,
        project: route.project,
        q: route.q,
        view: route.view,
      })}`;
    case 'memory-detail':
      return `/memory/${encodeURIComponent(route.id)}`;
    case 'archive':
      return '/archive';
    case 'archive-week':
      return `/archive/week/${encodeURIComponent(route.isoWeek)}${buildQuery({
        view: route.view,
        day: route.day,
      })}`;
    case 'archive-day':
      return `/archive/day/${encodeURIComponent(route.day)}${buildQuery({
        tab: route.tab,
        tile: route.tile,
        evidence: route.evidence,
        rev: route.rev,
        event: route.event,
      })}`;
    case 'settings':
      return `/settings/${encodeURIComponent(route.section)}`;
    case 'welcome':
      return `/welcome${buildQuery({ step: route.step })}`;
    case 'not-found':
      return normalizePathname(route.pathname);
  }
}
