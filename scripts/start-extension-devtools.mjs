// Only starts the pinned official daemon. All browser tools still use its CLI.
// 1.9.0's CLI serializer drops explicit false values that equal MCP defaults,
// even when --viaCli changes those defaults. Preserve those arguments here.
import {readFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import path from 'node:path';

const projectRoot = fileURLToPath(new URL('../', import.meta.url)).replace(/[\\/]$/, '');
const packageUrl = new URL('../.local/chrome-devtools-mcp-1.9.0/node_modules/chrome-devtools-mcp/', import.meta.url);
const pkg = JSON.parse(await readFile(new URL('package.json', packageUrl), 'utf8'));
if (pkg.version !== '1.9.0') throw new Error('Expected chrome-devtools-mcp 1.9.0');
const [sessionId, headless] = process.argv.slice(2);
if (!/^[a-f0-9]{24}$/.test(sessionId ?? '') || !['true', 'false'].includes(headless)) {
  throw new Error('Use scripts/extension-devtools.ps1 start [-Headless]');
}
const {startDaemon, stopDaemon} = await import(new URL('build/src/daemon/client.js', packageUrl));
const {isDaemonRunning} = await import(new URL('build/src/daemon/utils.js', packageUrl));
if (isDaemonRunning(sessionId)) await stopDaemon(sessionId);
await startDaemon([
  '--viaCli',
  '--categoryExtensions=true',
  `--headless=${headless}`,
  `--userDataDir=${path.join(projectRoot, '.local/chrome-devtools-debug/cli-profile')}`,
  `--workspace=${projectRoot}`,
  '--allowUnrestrictedPaths=false',
  '--usageStatistics=false',
  '--performanceCrux=false',
  '--categoryPerformance=false',
  '--categoryEmulation=false',
  '--categoryNetwork=false',
  '--memoryDebugging=false',
], sessionId);
console.log(`Official Chrome DevTools daemon started (headless=${headless}, session=${sessionId}).`);
