import { spawn } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
// Run single-worker lint (one TypeScript projectService) alongside a sequential
// lane of typecheck -> test -> build so 4-vCPU CI runners avoid CPU thrashing
// and dist/ is always written last.
const DEFAULT_LANES = [['lint'], ['typecheck', 'test', 'build']];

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

async function runLane(scripts, options) {
  const results = [];
  for (const script of scripts) {
    const result = await runScript(script, options);
    results.push(result);
    if (result.code !== 0) {
      break;
    }
  }
  return results;
}

export async function runChecks(
  lanes = DEFAULT_LANES,
  { cwd = FRONTEND_DIR, spawnImpl = spawn, stdout = process.stdout, stderr = process.stderr } = {},
) {
  const laneResults = await Promise.all(lanes.map((scripts) => runLane(scripts, { cwd, spawnImpl })));
  const results = laneResults.flat();
  const failed = results.filter((result) => result.code !== 0);
  for (const result of results) {
    const secs = (result.durationMs / 1000).toFixed(1);
    const status = result.code === 0 ? 'ok' : `FAILED (exit ${result.code})`;
    stdout.write(`[frontend:check] ${result.script}: ${status} (${secs}s)\n`);
    if (result.output.trim()) {
      const stream = result.code === 0 ? stdout : stderr;
      stream.write(`--- ${result.script} ---\n${result.output.trimEnd()}\n`);
    }
  }
  return failed.length === 0 ? 0 : 1;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const exitCode = await runChecks();
  process.exitCode = exitCode;
}
