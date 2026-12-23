export interface DisplayServiceRef {
  service?: string | null;
  display_service?: string | null;
  catalog?: string | null;
  service_options?: Record<string, unknown> | null;
}

const DEFAULT_CATALOGS: Readonly<Record<string, string>> = {
  ATVP: 'subscription',
};

const CATALOG_DISPLAY_SERVICES: Readonly<Record<string, Readonly<Record<string, string>>>> = {
  ATVP: { itunes: 'ITUNES' },
};

const DISPLAY_SERVICE_CATALOGS: Readonly<Record<string, { adapter: string; catalog: string }>> = {
  ITUNES: { adapter: 'ATVP', catalog: 'itunes' },
};

const DISPLAY_SERVICE_FALLBACK_NAMES: Readonly<Record<string, string>> = {
  ITUNES: 'iTunes',
};

export function catalogOf(item: DisplayServiceRef | null | undefined): string {
  if (!item) {
    return '';
  }
  const service = typeof item.service === 'string' ? item.service.trim() : '';
  if (typeof item.catalog === 'string' && item.catalog.trim()) {
    return item.catalog.trim().toLowerCase();
  }
  const optCatalog = item.service_options?.['--catalog'];
  if (typeof optCatalog === 'string' && optCatalog.trim()) {
    return optCatalog.trim().toLowerCase();
  }
  const rawDisplay = typeof item.display_service === 'string' ? item.display_service.trim() : '';
  const mapped = rawDisplay ? DISPLAY_SERVICE_CATALOGS[rawDisplay] : undefined;
  if (mapped && (!service || mapped.adapter === service)) {
    return mapped.catalog;
  }
  const direct = service ? DISPLAY_SERVICE_CATALOGS[service] : undefined;
  if (direct) {
    return direct.catalog;
  }
  return DEFAULT_CATALOGS[service] ?? '';
}

export function displayServiceTag(item: DisplayServiceRef | null | undefined): string {
  if (!item) {
    return '';
  }
  const service = typeof item.service === 'string' ? item.service.trim() : '';
  const rawDisplay = typeof item.display_service === 'string' ? item.display_service.trim() : '';
  if (rawDisplay) {
    return rawDisplay;
  }
  const catalog = catalogOf(item);
  const override = service && catalog ? CATALOG_DISPLAY_SERVICES[service]?.[catalog] : undefined;
  if (override) {
    return override;
  }
  return service;
}

export function displayServiceName(
  item: DisplayServiceRef | string | null | undefined,
  svc: (tag: string) => string = (tag) => tag,
): string {
  const tag = typeof item === 'string' ? item.trim() : displayServiceTag(item);
  if (!tag) {
    return '';
  }
  const resolved = svc(tag);
  if (resolved && resolved !== tag) {
    return resolved;
  }
  return DISPLAY_SERVICE_FALLBACK_NAMES[tag] ?? (resolved || tag);
}

export function compareDisplayServices(
  a: { service: string; displayTag: string },
  b: { service: string; displayTag: string },
  priority: readonly string[],
): number {
  const rank = (service: string) => {
    const idx = priority.indexOf(service);
    return idx >= 0 ? idx : priority.length;
  };
  const byRank = rank(a.service) - rank(b.service);
  if (byRank !== 0) {
    return byRank;
  }
  const byAdapter = a.service.localeCompare(b.service);
  if (byAdapter !== 0) {
    return byAdapter;
  }
  const aOverride = a.displayTag !== a.service ? 1 : 0;
  const bOverride = b.displayTag !== b.service ? 1 : 0;
  if (aOverride !== bOverride) {
    return aOverride - bOverride;
  }
  return a.displayTag.localeCompare(b.displayTag);
}

export function sameDisplayService(
  a: DisplayServiceRef | null | undefined,
  b: DisplayServiceRef | null | undefined,
): boolean {
  const tagA = displayServiceTag(a);
  const tagB = displayServiceTag(b);
  return Boolean(tagA && tagA === tagB);
}
