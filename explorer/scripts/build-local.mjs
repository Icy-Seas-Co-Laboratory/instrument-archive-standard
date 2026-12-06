// Produce a client that runs inside TAS's Python server, with no Node runtime.
import { createHash } from 'node:crypto';
import { cp, mkdir, readFile, readdir, rename, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const explorer = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const repository = path.dirname(explorer);
const output = path.join(explorer, 'site');
const packaged = path.join(repository, 'src', 'icyseas_telemetry', 'explorer_static');
const staged = `${packaged}.pending`;
const sha256 = (bytes) => createHash('sha256').update(bytes).digest('hex');

async function filesUnder(directory, relative = '') {
  const files = [];
  for (const entry of await readdir(path.join(directory, relative), { withFileTypes: true })) {
    const name = relative ? `${relative}/${entry.name}` : entry.name;
    if (entry.isSymbolicLink()) throw new Error(`Build inputs cannot contain symlinks: ${name}`);
    if (entry.isDirectory()) files.push(...(await filesUnder(directory, name)));
    else if (entry.isFile()) files.push(name);
    else throw new Error(`Unsupported build input: ${name}`);
  }
  return files.sort();
}

async function sourceFiles() {
  const names = [
    'package.json',
    'package-lock.json',
    'svelte.config.js',
    'vite.config.ts',
    'scripts/build-local.mjs'
  ];
  for (const directory of ['src', 'static']) {
    try {
      names.push(...(await filesUnder(path.join(explorer, directory))).map((name) => `${directory}/${name}`));
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
    }
  }
  return Object.fromEntries(
    await Promise.all(names.sort().map(async (name) => [name, sha256(await readFile(path.join(explorer, name)))]))
  );
}

const before = await sourceFiles();
await rm(output, { recursive: true, force: true });
const built = spawnSync(process.execPath, [path.join(explorer, 'node_modules', 'vite', 'bin', 'vite.js'), 'build'], {
  cwd: explorer,
  stdio: 'inherit',
  env: { ...process.env, TAS_LOCAL_BUILD: '1', VITE_TAS_LOCAL_BUILD: '1' }
});
if (built.error) throw built.error;
if (built.status !== 0) process.exit(built.status ?? 1);

const after = await sourceFiles();
if (JSON.stringify(before) !== JSON.stringify(after)) {
  throw new Error('Explorer sources changed during the build. Run build:local again.');
}
const files = await filesUnder(output);
if (!files.includes('index.html') || !files.some((name) => name.endsWith('.js'))) {
  throw new Error('Local Explorer build is missing its entry point or JavaScript assets.');
}
const assets = Object.fromEntries(
  await Promise.all(files.map(async (name) => [name, sha256(await readFile(path.join(output, name)))]))
);
const frontend = JSON.parse(await readFile(path.join(explorer, 'package.json'), 'utf8'));
const manifest = {
  schema_version: 1,
  application: 'tas-explorer',
  frontend_version: frontend.version,
  built_at: new Date().toISOString(),
  source_files: after,
  source_fingerprint: sha256(Object.entries(after).map(([name, hash]) => `${name}\0${hash}\n`).join('')),
  assets
};
await writeFile(path.join(output, 'build-manifest.json'), `${JSON.stringify(manifest, null, 2)}\n`);

// Stage a complete copy before replacing the previously packaged client.
await rm(staged, { recursive: true, force: true });
await mkdir(path.dirname(packaged), { recursive: true });
await cp(output, staged, { recursive: true });
for (const [name, hash] of Object.entries(assets)) {
  if (sha256(await readFile(path.join(staged, name))) !== hash) {
    throw new Error(`Packaged Explorer asset does not match its build: ${name}`);
  }
}
await rm(packaged, { recursive: true, force: true });
await rename(staged, packaged);
console.log(`Local Explorer client packaged at ${path.relative(repository, packaged)}`);
