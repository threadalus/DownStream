import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const src = join(import.meta.dirname, '..');
const sheets = readdirSync(src, { recursive: true, encoding: 'utf8' }).filter((file) => file.endsWith('.css'));

/** Every selector in a stylesheet, comments aside. */
function selectors(css: string): string[] {
  return css.replace(/\/\*[\s\S]*?\*\//g, '').match(/[^{};]+(?=\{)/g)?.map((text) => text.trim()) ?? [];
}

// For `:has(…) > *` and `* + *` the browser can't tell which elements a change affects, so adding one element to any
// screen restyles the whole app: 30 ms with 1,100 movies drawn. Name the element, or use a selector without :has().
const RESTYLES_EVERYTHING = [/:has\((?:[^()]|\([^()]*\))*\)\s*[>~+ ]\s*\*(?![\w-])/, /\*\s*\+\s*\*/];

describe('stylesheets', () => {
  it('finds the sheets', () => {
    expect(sheets.length).toBeGreaterThan(5);
    expect(RESTYLES_EVERYTHING[0]?.test('.main:has(> .eptop) > *')).toBe(true);
    expect(RESTYLES_EVERYTHING[0]?.test('.main:has(> .eptop) > .cell')).toBe(false);
  });

  it.each(sheets)('%s has no selector that restyles the whole app', (file) => {
    const slow = selectors(readFileSync(join(src, file), 'utf8'))
      .filter((selector) => RESTYLES_EVERYTHING.some((pattern) => pattern.test(selector)));
    expect(slow).toEqual([]);
  });
});
