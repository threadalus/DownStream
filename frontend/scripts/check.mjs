import { spawn } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const DEFAULT_TASKS = ['typecheck', 'lint', 'test', 'build'];

function runScript(script, { cwd = FRONTEND_DIR, spawnImpl = spawn } = {}) {
  const started = Date.now();
  return new Promise((resolve) => {
    const child = spawnImpl('pnpm', ['run', script], {
      cwd,
      env: process.env,
      shell: process.platform === 'win32',
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    const chunks = [];
    child.stdout?.on('data', (chunk) => chunks.push(chunk));
    child.stderr?.on('data', (chunk) => chunks.push(chunk));
    child.on('error', (error) => {
      resolve({
        script,
        code: 1,
        durationMs: Date.now() - started,
        output: `${Buffer.concat(chunks).toString('utf8')}${error.message}\n`,
      });
    });
    child.on('close', (code, signal) => {
      const output = Buffer.concat(chunks).toString('utf8');
      resolve({
        script,
        code: code ?? (signal ? 1 : 0),
        durationMs: Date.now() - started,
        output: signal ? `${output}Terminated by signal ${signal}\n` : output,
      });
    });
  });
}

export async function runChecks(
  tasks = DEFAULT_TASKS,
  { cwd = FRONTEND_DIR, spawnImpl = spawn, stdout = process.stdout, stderr = process.stderr } = {},
) {
  const results = await Promise.all(tasks.map((script) => runScript(script, { cwd, spawnImpl })));
  const failed = results.filter((result) => result.code !== 0);
  for (const result of results) {
    const secs = (result.durationMs / 1000).toFixed(1);
    const status = result.code === 0 ? 'ok' : `FAILED (exit ${result.code})`;
    stdout.write(`[frontend:check] ${result.script}: ${status} (${secs}s)\n`);
    if (result.code !== 0 && result.output.trim()) {
      stderr.write(`--- ${result.script} ---\n${result.output.trimEnd()}\n`);
    }
  }
  return failed.length === 0 ? 0 : 1;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const exitCode = await runChecks();
  process.exitCode = exitCode;
}
