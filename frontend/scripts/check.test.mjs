import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';
import test from 'node:test';
import { runChecks } from './check.mjs';

function makeSpawnStub(outcomes) {
  const launched = [];
  const spawnImpl = (command, args) => {
    const script = args[1];
    launched.push({ command, args });
    const child = new EventEmitter();
    child.stdout = new PassThrough();
    child.stderr = new PassThrough();
    queueMicrotask(() => {
      const outcome = outcomes[script] ?? { code: 0, stdout: '', stderr: '' };
      if (outcome.stdout) child.stdout.end(outcome.stdout);
      else child.stdout.end();
      if (outcome.stderr) child.stderr.end(outcome.stderr);
      else child.stderr.end();
      child.emit('close', outcome.code, outcome.signal ?? null);
    });
    return child;
  };
  return { spawnImpl, launched };
}

test('runChecks runs lint alongside sequential typecheck -> test -> build and succeeds when all pass', async () => {
  const { spawnImpl, launched } = makeSpawnStub({});
  const out = [];
  const err = [];
  const code = await runChecks(undefined, {
    spawnImpl,
    stdout: { write: (s) => out.push(s) },
    stderr: { write: (s) => err.push(s) },
  });
  assert.equal(code, 0);
  assert.deepEqual(
    launched.map((entry) => entry.args),
    [
      ['run', 'lint'],
      ['run', 'typecheck'],
      ['run', 'test'],
      ['run', 'build'],
    ],
  );
  assert.equal(err.length, 0);
  assert.equal(out.length, 4);
});

test('runChecks stops a failing lane while letting the sibling lane finish', async () => {
  const { spawnImpl, launched } = makeSpawnStub({
    typecheck: { code: 1, stderr: 'TS2322\n' },
  });
  const out = [];
  const err = [];
  const code = await runChecks(undefined, {
    spawnImpl,
    stdout: { write: (s) => out.push(s) },
    stderr: { write: (s) => err.push(s) },
  });
  assert.equal(code, 1);
  assert.deepEqual(
    launched.map((entry) => entry.args),
    [
      ['run', 'lint'],
      ['run', 'typecheck'],
    ],
  );
  assert.match(out.join(''), /typecheck: FAILED \(exit 1\)/);
  assert.match(err.join(''), /--- typecheck ---\nTS2322/);
});

test('runChecks prints output and returns 1 when lint fails', async () => {
  const { spawnImpl } = makeSpawnStub({
    lint: { code: 1, stderr: 'bad import\n' },
  });
  const out = [];
  const err = [];
  const code = await runChecks(undefined, {
    spawnImpl,
    stdout: { write: (s) => out.push(s) },
    stderr: { write: (s) => err.push(s) },
  });
  assert.equal(code, 1);
  assert.match(out.join(''), /lint: FAILED \(exit 1\)/);
  assert.match(err.join(''), /--- lint ---\nbad import/);
});
