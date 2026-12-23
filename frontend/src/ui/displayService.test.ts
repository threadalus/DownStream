import { describe, expect, it } from 'vitest';
import {
  catalogOf,
  compareDisplayServices,
  displayServiceName,
  displayServiceTag,
  sameDisplayService,
} from './displayService';

const resolve = (tag: string) =>
  ({ ATVP: 'Apple TV+', ITUNES: 'iTunes', STAN: 'Stan', NF: 'Netflix' })[tag] ?? tag;

describe('displayService shared helpers (movies and TV)', () => {
  it('derives normalized catalogs from direct catalog, service_options, display_service, and adapter defaults', () => {
    expect(catalogOf({ service: 'ATVP' })).toBe('subscription');
    expect(catalogOf({ service: 'ATVP', catalog: 'ITUNES' })).toBe('itunes');
    expect(catalogOf({ service: 'ATVP', service_options: { '--catalog': ' itunes ' } })).toBe('itunes');
    expect(catalogOf({ service: 'ATVP', display_service: 'ITUNES' })).toBe('itunes');
    expect(catalogOf({ display_service: 'ITUNES' })).toBe('itunes');
    expect(catalogOf({ service: 'ITUNES' })).toBe('itunes');
    expect(catalogOf({ service: 'STAN' })).toBe('');
    expect(catalogOf({ service: 'STAN', catalog: 'extra' })).toBe('extra');
    expect(catalogOf(null)).toBe('');
  });

  it('resolves display service tags across movie matches, TV rows, and saved source configs', () => {
    // Movie match shapes
    expect(displayServiceTag({ service: 'ATVP', catalog: 'subscription' })).toBe('ATVP');
    expect(displayServiceTag({ service: 'ATVP', catalog: 'itunes' })).toBe('ITUNES');
    expect(displayServiceTag({ service: 'ATVP', display_service: 'ITUNES' })).toBe('ITUNES');
    // TV saved source config shapes
    expect(displayServiceTag({ service: 'ATVP', service_options: { '--catalog': 'itunes' } })).toBe('ITUNES');
    expect(displayServiceTag({ service: 'ATVP', service_options: { '--catalog': 'subscription' } })).toBe('ATVP');
    // Direct tag or missing adapter
    expect(displayServiceTag({ service: 'ITUNES' })).toBe('ITUNES');
    expect(displayServiceTag({ service: 'ATVP' })).toBe('ATVP');
    expect(displayServiceTag({ display_service: 'ITUNES' })).toBe('ITUNES');
    expect(displayServiceTag({ service: 'STAN' })).toBe('STAN');
    expect(displayServiceTag(undefined)).toBe('');
  });

  it('resolves display names with resolver fallback and iTunes default', () => {
    const adapterOnlyResolve = (tag: string) => ({ ATVP: 'Apple TV+', STAN: 'Stan' })[tag] ?? tag;
    expect(displayServiceName({ service: 'ATVP', catalog: 'itunes' }, adapterOnlyResolve)).toBe('iTunes');
    expect(displayServiceName({ service: 'ATVP', display_service: 'ITUNES' }, adapterOnlyResolve)).toBe('iTunes');
    expect(displayServiceName('ITUNES', adapterOnlyResolve)).toBe('iTunes');
    expect(displayServiceName({ service: 'ATVP', catalog: 'subscription' }, adapterOnlyResolve)).toBe('Apple TV+');
    expect(displayServiceName({ service: 'STAN' }, adapterOnlyResolve)).toBe('Stan');
    expect(displayServiceName({ service: 'ATVP', catalog: 'itunes' }, resolve)).toBe('iTunes');
    expect(displayServiceName(null, resolve)).toBe('');
  });

  it('orders Apple TV+ before iTunes while honoring adapter priority', () => {
    const items = [
      { service: 'ATVP', displayTag: 'ITUNES' },
      { service: 'STAN', displayTag: 'STAN' },
      { service: 'ATVP', displayTag: 'ATVP' },
      { service: 'NF', displayTag: 'NF' },
    ];
    const sorted = [...items].sort((a, b) => compareDisplayServices(a, b, ['STAN', 'ATVP']));
    expect(sorted.map((item) => item.displayTag)).toEqual(['STAN', 'ATVP', 'ITUNES', 'NF']);

    const defaultSorted = [...items].sort((a, b) => compareDisplayServices(a, b, []));
    expect(defaultSorted.map((item) => item.displayTag)).toEqual(['ATVP', 'ITUNES', 'NF', 'STAN']);
  });

  it('compares display-service identity cleanly across representations', () => {
    expect(
      sameDisplayService(
        { service: 'ATVP', display_service: 'ITUNES' },
        { service: 'ATVP', service_options: { '--catalog': 'itunes' } },
      ),
    ).toBe(true);
    expect(
      sameDisplayService(
        { service: 'ATVP', catalog: 'subscription' },
        { service: 'ATVP', catalog: 'itunes' },
      ),
    ).toBe(false);
    expect(sameDisplayService({ service: 'ITUNES' }, { service: 'ATVP', catalog: 'itunes' })).toBe(true);
    expect(sameDisplayService({ service: 'ATVP' }, { service: 'STAN' })).toBe(false);
    expect(sameDisplayService(null, null)).toBe(false);
  });
});
