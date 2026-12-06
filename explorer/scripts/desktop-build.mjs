// Build the Python runtime and native shell on the same operating system/CPU.
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { closeSync, existsSync, openSync, readFileSync, readSync, readdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const frontend = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const repository = path.dirname(frontend);
const desktop = path.join(repository, 'desktop');
const digest = (file) => createHash('sha256').update(readFileSync(file)).digest('hex');

function verifyMacOSMinimum(directory, minimum) {
  const compare = (version) => version.split('.').map(Number).reduce((value, part, index) => value + part * 100 ** (2 - index), 0);
  const limit = compare(minimum);
  const images = new Set(['feedface', 'feedfacf', 'cefaedfe', 'cffaedfe', 'cafebabe', 'bebafeca', 'cafebabf', 'bfbafeca']);
  function inspect(folder) {
    for (const entry of readdirSync(folder, { withFileTypes: true })) {
      const file = path.join(folder, entry.name);
      if (entry.isDirectory()) { inspect(file); continue; }
      if (!entry.isFile()) continue;
      const descriptor = openSync(file, 'r');
      const magic = Buffer.alloc(4);
      try { readSync(descriptor, magic, 0, 4, 0); } finally { closeSync(descriptor); }
      if (!images.has(magic.toString('hex'))) continue;
      const headers = capture('otool', ['-l', file]);
      const versions = [...headers.matchAll(/\bminos\s+(\d+(?:\.\d+){0,2})/g), ...headers.matchAll(/cmd LC_VERSION_MIN_MACOSX\s+cmdsize \d+\s+version (\d+(?:\.\d+){0,2})/g)];
      if (!versions.length || versions.some((match) => compare(match[1]) > limit)) {
        throw new Error(`The Python runtime contains an image incompatible with macOS ${minimum}: ${file}. Choose a packaging Python and dependencies built for the supported macOS version.`);
      }
    }
  }
  inspect(directory);
}

function verifyPreparedRuntime(host, executable) {
  const staged = path.dirname(executable);
  const manifest = JSON.parse(readFileSync(path.join(staged, 'backend-build.json'), 'utf8'));
  if (manifest.target !== host || manifest.protocol_version !== 1) throw new Error('The staged runtime has a different target or protocol. Run desktop:prepare.');
  const config = JSON.parse(readFileSync(path.join(desktop, 'tauri.conf.json'), 'utf8'));
  if (manifest.version !== config.version) throw new Error('The staged runtime version is stale. Run desktop:prepare.');
  for (const [name, hash] of Object.entries(manifest.source_files)) {
    if (digest(path.join(repository, name)) !== hash) throw new Error(`The prepared runtime is stale (${name}). Run desktop:prepare.`);
  }
  if (digest(executable) !== manifest.executable_sha256) throw new Error('The staged runtime executable has changed. Run desktop:prepare.');
  const assets = path.join(repository, 'src/icyseas_ias/explorer_static');
  const frontendManifest = path.join(assets, 'build-manifest.json');
  const frozenManifest = path.join(staged, '_internal/icyseas_ias/explorer_static/build-manifest.json');
  if (digest(frontendManifest) !== manifest.frontend_manifest_sha256 || digest(frozenManifest) !== manifest.frontend_manifest_sha256) {
    throw new Error('The prepared Explorer interface is stale. Run desktop:prepare.');
  }
  const frontendMetadata = JSON.parse(readFileSync(frontendManifest, 'utf8'));
  for (const [name, hash] of Object.entries(frontendMetadata.source_files)) {
    if (digest(path.join(frontend, name)) !== hash) throw new Error(`The prepared interface is stale (${name}). Run desktop:prepare.`);
  }
  for (const [name, hash] of Object.entries(frontendMetadata.assets)) {
    if (digest(path.join(assets, name)) !== hash || digest(path.join(path.dirname(frozenManifest), name)) !== hash) {
      throw new Error('The prepared interface assets have changed. Run desktop:prepare.');
    }
  }
  if (process.platform === 'darwin') verifyMacOSMinimum(staged, config.bundle.macOS.minimumSystemVersion);
}

function run(command, args, cwd = repository) {
  const result = spawnSync(command, args, { cwd, stdio: 'inherit', env: process.env });
  if (result.error) throw result.error;
  if (result.status !== 0) process.exit(result.status ?? 1);
}

function capture(command, args) {
  const result = spawnSync(command, args, { cwd: repository, encoding: 'utf8' });
  if (result.error || result.status !== 0) {
    throw new Error(`Unable to run ${command}. Install the desktop build prerequisites. ${result.stderr ?? ''}`);
  }
  return result.stdout.trim();
}

function main() {
  const arguments_ = process.argv.slice(2);
  if (arguments_.includes('--help') || arguments_.includes('-h')) {
    console.log('Usage: npm --prefix explorer run desktop:build -- [--prepare-only] [--skip-prepare] [--dev] [Tauri build options]');
    console.log('Builds the static Explorer UI, a native frozen Python runtime, then a Tauri bundle.');
    console.log('Use IAS_DESKTOP_PYTHON to select the packaging environment. Cross-platform Python freezing is not supported.');
    return;
  }
  const prepareOnly = arguments_.includes('--prepare-only');
  if (process.env.CARGO_TARGET_DIR) process.env.CARGO_TARGET_DIR = path.resolve(repository, process.env.CARGO_TARGET_DIR);
  const development = arguments_.includes('--dev');
  const skipPrepare = arguments_.includes('--skip-prepare');
  const forwarded = arguments_.filter((arg) => !['--prepare-only', '--dev', '--skip-prepare'].includes(arg));
  const rustVersion = capture('rustc', ['-vV']);
  const host = rustVersion.match(/^host:\s*(\S+)/m)?.[1];
  if (!host) throw new Error('rustc did not report its native target.');
  const pinnedRust = readFileSync(path.join(desktop, 'rust-toolchain.toml'), 'utf8').match(/channel\s*=\s*"([^"]+)"/)?.[1];
  // An existing `stable` toolchain can already be exactly the pinned release.
  // Reuse it instead of installing a second named copy into the user's rustup.
  if (!process.env.RUSTUP_TOOLCHAIN && rustVersion.match(/^release:\s*(\S+)/m)?.[1] === pinnedRust) {
    try {
      process.env.RUSTUP_TOOLCHAIN = capture('rustup', ['show', 'active-toolchain']).split(/\s+/)[0];
    } catch {
      // A directly installed compiler needs no rustup override.
    }
  }
  const targetArgument = forwarded.findIndex((arg) => arg === '--target');
  const equalsTarget = forwarded.find((arg) => arg.startsWith('--target='))?.split('=')[1];
  const target = equalsTarget ?? (targetArgument >= 0 ? forwarded[targetArgument + 1] : host);
  if (target !== host) {
    throw new Error(`Build ${target} on a native ${target} runner. This ${host} machine cannot freeze Python for another CPU or OS.`);
  }
  if (process.platform === 'darwin' && !process.env.APPLE_SIGNING_IDENTITY) process.env.APPLE_SIGNING_IDENTITY = '-';
  const configuredPython = process.env.IAS_DESKTOP_PYTHON || process.env.TAS_DESKTOP_PYTHON;
  const desktopPython = path.join(repository, '.desktop-build/venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
  const venv = path.join(repository, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
  const python = configuredPython || (existsSync(desktopPython) ? desktopPython : existsSync(venv) ? venv : process.platform === 'win32' ? 'python' : 'python3');
  const pythonPlatform = JSON.parse(capture(python, ['-c', 'import json,platform,sys; print(json.dumps({"machine":platform.machine().lower(),"platform":sys.platform}))']));
  const architecture = ['aarch64', 'arm64'].includes(pythonPlatform.machine) ? 'aarch64' : ['amd64', 'x86_64'].includes(pythonPlatform.machine) ? 'x86_64' : pythonPlatform.machine;
  if (!host.startsWith(`${architecture}-`)) {
    throw new Error(`Python runs as ${pythonPlatform.machine} but Rust targets ${host}. Use matching native Python and Rust toolchains.`);
  }
  if (!skipPrepare) {
    run(process.execPath, [path.join(frontend, 'scripts/build-local.mjs')]);
    run(python, [path.join(repository, 'scripts/build_desktop_backend.py'), '--target', host]);
  }
  const backend = path.join(desktop, 'runtime/backend', process.platform === 'win32' ? 'ias-backend.exe' : 'ias-backend');
  if (!existsSync(backend)) throw new Error('The bundled Python runtime is missing. Run desktop:prepare first.');
  verifyPreparedRuntime(host, backend);
  if (prepareOnly) return;
  const cli = path.join(frontend, 'node_modules/@tauri-apps/cli/tauri.js');
  if (!existsSync(cli)) throw new Error('Tauri CLI is missing. Run npm --prefix explorer ci first.');
  run(process.execPath, [cli, development ? 'dev' : 'build', '--config', path.join(desktop, 'tauri.conf.json'), ...forwarded], desktop);
}

try {
  main();
} catch (error) {
  console.error(`IAS desktop build: ${error.message}`);
  process.exitCode = 1;
}
