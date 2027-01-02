import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { EventEmitter } from 'node:events';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { PassThrough } from 'node:stream';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { runChecks } from './check.mjs';

const CHECK_SCRIPT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), 'check.mjs');

function makeControlledSpawnStub() {
  const launched = [];
  const children = new Map();

  const spawnImpl = (command, args) => {
    const script = args[1];
    launched.push({ command, args });
    const child = new EventEmitter();
    child.stdout = new PassThrough();
    child.stderr = new PassThrough();
    children.set(script, {
      finish({ code = 0, stdout = '', stderr = '', signal = null } = {}) {
        if (stdout) child.stdout.end(stdout);
        else child.stdout.end();
        if (stderr) child.stderr.end(stderr);
        else child.stderr.end();
        child.emit('close', code, signal);
      },
    });
    return child;
  };

  return { spawnImpl, launched, children };
}

const flush = () => new Promise((resolve) => setImmediate(resolve));

test('runChecks runs lint concurrently with sequential typecheck -> test -> build and prints passing output', async () => {
  const { spawnImpl, launched, children } = makeControlledSpawnStub();
  const out = [];
  const err = [];

  const pending = runChecks(undefined, {
    spawnImpl,
    stdout: { write: (s) => out.push(s) },
    stderr: { write: (s) => err.push(s) },
  });

  // Both lanes must have launched synchronously before either finishes.
  assert.deepEqual(
    launched.map((entry) => [entry.command, ...entry.args]),
    [
      ['pnpm', 'run', 'lint'],
      ['pnpm', 'run', 'typecheck'],
    ],
  );

  // Finishing typecheck unlocks test while lint is still in flight; build still waits.
  children.get('typecheck').finish({ code: 0 });
  await flush();
  assert.deepEqual(
    launched.map((entry) => [entry.command, ...entry.args]),
    [
      ['pnpm', 'run', 'lint'],
      ['pnpm', 'run', 'typecheck'],
      ['pnpm', 'run', 'test'],
    ],
  );

  children.get('test').finish({ code: 0, stdout: '12 passed\n' });
  await flush();
  assert.deepEqual(
    launched.map((entry) => [entry.command, ...entry.args]),
    [
      ['pnpm', 'run', 'lint'],
      ['pnpm', 'run', 'typecheck'],
      ['pnpm', 'run', 'test'],
      ['pnpm', 'run', 'build'],
    ],
  );

  children.get('build').finish({ code: 0 });
  children.get('lint').finish({ code: 0, stdout: '0 errors, 1 warning\n' });

  const code = await pending;
  assert.equal(code, 0);
  assert.equal(err.length, 0);
  const stdoutText = out.join('');
  assert.match(stdoutText, /lint: ok/);
  assert.match(stdoutText, /--- lint ---\n0 errors, 1 warning/);
  assert.match(stdoutText, /--- test ---\n12 passed/);
  assert.match(stdoutText, /build: ok/);
});

test('runChecks stops a failing lane while letting the sibling lane finish', async () => {
  const { spawnImpl, launched, children } = makeControlledSpawnStub();
  const out = [];
  const err = [];

  const pending = runChecks(undefined, {
    spawnImpl,
    stdout: { write: (s) => out.push(s) },
    stderr: { write: (s) => err.push(s) },
  });

  children.get('typecheck').finish({ code: 1, stderr: 'TS2322\n' });
  await flush();
  // Subsequent scripts in the failing lane must not start.
  assert.deepEqual(
    launched.map((entry) => [entry.command, ...entry.args]),
    [
      ['pnpm', 'run', 'lint'],
      ['pnpm', 'run', 'typecheck'],
    ],
  );

  children.get('lint').finish({ code: 0 });
  const code = await pending;
  assert.equal(code, 1);
  assert.match(out.join(''), /lint: ok/);
  assert.match(out.join(''), /typecheck: FAILED \(exit 1\)/);
  assert.match(err.join(''), /--- typecheck ---\nTS2322/);
});

test('runChecks prints output and returns 1 when lint fails', async () => {
  const { spawnImpl, children } = makeControlledSpawnStub();
  const out = [];
  const err = [];

  const pending = runChecks(undefined, {
    spawnImpl,
    stdout: { write: (s) => out.push(s) },
    stderr: { write: (s) => err.push(s) },
  });

  children.get('lint').finish({ code: 1, stderr: 'bad import\n' });
  children.get('typecheck').finish({ code: 0 });
  await flush();
  children.get('test').finish({ code: 0 });
  await flush();
  children.get('build').finish({ code: 0 });

  const code = await pending;
  assert.equal(code, 1);
  assert.match(out.join(''), /lint: FAILED \(exit 1\)/);
  assert.match(err.join(''), /--- lint ---\nbad import/);
});

test('CLI entrypoint executes all four scripts and propagates failure exit code', () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'downstream-check-test-'));
  const logFile = path.join(tmpDir, 'pnpm.log');
  const fakePnpm = path.join(tmpDir, 'pnpm');

  fs.writeFileSync(
    fakePnpm,
    [
      `#!${process.execPath}`,
      "const fs = require('node:fs');",
      "const args = process.argv.slice(2);",
      "fs.appendFileSync(process.env.FAKE_PNPM_LOG, `${args.join(' ')}\\n`);",
      "if (process.env.FAKE_PNPM_FAIL && args[1] === process.env.FAKE_PNPM_FAIL) {",
      "  process.stderr.write(`failed ${args[1]}\\n`);",
      '  process.exit(1);',
      '}',
    ].join('\n') + '\n',
    { mode: 0o755 },
  );

  try {
    const baseEnv = {
      ...process.env,
      PATH: `${tmpDir}${path.delimiter}${process.env.PATH ?? ''}`,
      FAKE_PNPM_LOG: logFile,
    };

    const ok = spawnSync(process.execPath, [CHECK_SCRIPT], { env: baseEnv, encoding: 'utf8' });
    assert.equal(ok.status, 0, ok.stderr);
    const invocations = fs.readFileSync(logFile, 'utf8').trim().split('\n');
    assert.equal(invocations.length, 4);
    assert.deepEqual(new Set(invocations), new Set(['run lint', 'run typecheck', 'run test', 'run build']));
    assert.ok(invocations.indexOf('run typecheck') < invocations.indexOf('run test'));
    assert.ok(invocations.indexOf('run test') < invocations.indexOf('run build'));

    fs.writeFileSync(logFile, '');
    const failed = spawnSync(process.execPath, [CHECK_SCRIPT], {
      env: { ...baseEnv, FAKE_PNPM_FAIL: 'lint' },
      encoding: 'utf8',
    });
    assert.equal(failed.status, 1);
    assert.match(failed.stdout, /lint: FAILED \(exit 1\)/);
    assert.match(failed.stderr, /failed lint/);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

const FRONTEND_SRC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'src');
const BLOCK_ESLINT_DISABLE_RE = /(?:\/\*\s*|\/\/[ \t]*)eslint-disable(?![-\w])/;

function collectSourceFiles(dir) {
  const files = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      files.push(...collectSourceFiles(full));
    } else if (/\.(?:ts|tsx|js|jsx|mjs|cjs)$/.test(entry.name)) {
      files.push(full);
    }
  }
  return files;
}

function findBroadEslintDisableHits(dir) {
  const hits = [];
  for (const file of collectSourceFiles(dir)) {
    const content = fs.readFileSync(file, 'utf8');
    for (const match of content.matchAll(new RegExp(BLOCK_ESLINT_DISABLE_RE, 'g'))) {
      const line = content.slice(0, match.index).split('\n').length;
      hits.push(`${path.relative(dir, file)}:${line}`);
    }
  }
  return hits;
}

test('frontend/src forbids broad eslint-disable directives', () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'broad-eslint-disable-test-'));
  try {
    fs.writeFileSync(
      path.join(tmpDir, 'fixture.ts'),
      [
        '/* eslint-disable @typescript-eslint/require-await */',
        '/*',
        '  eslint-disable foo */',
        '// eslint-disable bar',
        '// eslint-disable-next-line no-control-regex',
        '/* eslint-disable-next-line no-control-regex */',
        '/* normal comment */',
        '// eslint-disable-next-line no-control-regex',
      ].join('\n') + '\n',
    );
    assert.deepEqual(findBroadEslintDisableHits(tmpDir), ['fixture.ts:1', 'fixture.ts:2', 'fixture.ts:4']);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }

  const hits = findBroadEslintDisableHits(FRONTEND_SRC);
  assert.deepEqual(
    hits,
    [],
    `Remove broad eslint-disable directives (fix the code or use targeted eslint-disable-next-line): ${hits.join(', ')}`,
  );
});
