'use strict';

// Only the hash-pinned security module is evaluated. Account cookies belong to
// the HTTP client and must never be passed to this process.
const fs = require('node:fs');
const vm = require('node:vm');
const { createHash, webcrypto } = require('node:crypto');
const { TextEncoder, TextDecoder } = require('node:util');

const MAX_STDIN_BYTES = 2 * 1024 * 1024;
const MAX_PLAINTEXT_BYTES = 512 * 1024;
const MAX_RESULT_BYTES = 1024 * 1024;
const VM_TIMEOUT_MS = 1000;
const PUBLIC_ASSET_SHA256 = 'bc3bc1d4d9edd9dc78ee40177f9b6b05881572630e9f9a66a51b7ae958d22228';
const SECURITY_MODULE_SHA256 = 'bf70479b7b0524cbf28647eea6b0f14d1177f2621b5895ba668ec4974199970c';
const MODULE_PREFIX = '(function(){var e=[];function t(e,t,n)';
const MODULE_SUFFIX = 'void 0)()';
const MODULE_START = 17050;
const MODULE_END = 104001;

function requireValid(condition) {
  if (!condition) throw new Error('crypto_failed');
}

function sha256(value) {
  return createHash('sha256').update(value).digest('hex');
}

async function readInput() {
  const chunks = [];
  let size = 0;
  for await (const chunk of process.stdin) {
    size += chunk.length;
    requireValid(size <= MAX_STDIN_BYTES);
    chunks.push(chunk);
  }
  const input = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks)));
  requireValid(input !== null && typeof input === 'object' && !Array.isArray(input));
  return input;
}

function loadSecurityModule(assetPath) {
  const descriptor = fs.openSync(assetPath, 'r');
  let sourceBytes;
  try {
    const metadata = fs.fstatSync(descriptor);
    requireValid(metadata.isFile() && metadata.size <= MAX_STDIN_BYTES);
    sourceBytes = fs.readFileSync(descriptor);
  } finally {
    fs.closeSync(descriptor);
  }
  requireValid(sourceBytes.length <= MAX_STDIN_BYTES && sha256(sourceBytes) === PUBLIC_ASSET_SHA256);
  const source = new TextDecoder('utf-8', { fatal: true }).decode(sourceBytes);
  const start = source.indexOf(MODULE_PREFIX);
  requireValid(start === MODULE_START && source.indexOf(MODULE_PREFIX, start + 1) === -1);
  const suffixStart = source.indexOf(MODULE_SUFFIX + ',(', start);
  requireValid(suffixStart >= start && suffixStart + MODULE_SUFFIX.length === MODULE_END);
  const isolatedModule = source.slice(start, MODULE_END);
  requireValid(sha256(isolatedModule) === SECURITY_MODULE_SHA256);

  const subtle = Object.freeze({
    digest(algorithm, data) {
      requireValid(algorithm === 'SHA-1' && ArrayBuffer.isView(data) && data.byteLength <= MAX_PLAINTEXT_BYTES);
      return webcrypto.subtle.digest('SHA-1', data);
    },
    importKey(format, data, algorithm, extractable, usages) {
      requireValid(format === 'raw' && algorithm === 'AES-GCM' && ArrayBuffer.isView(data)
        && data.byteLength === 16 && typeof extractable === 'boolean'
        && Array.isArray(usages) && usages.length === 1 && usages[0] === 'encrypt');
      return webcrypto.subtle.importKey('raw', data, 'AES-GCM', false, ['encrypt']);
    },
    encrypt(algorithm, key, data) {
      requireValid(algorithm !== null && typeof algorithm === 'object' && algorithm.name === 'AES-GCM'
        && Object.keys(algorithm).length === 2 && ArrayBuffer.isView(algorithm.iv)
        && algorithm.iv.byteLength === 12 && ArrayBuffer.isView(data)
        && data.byteLength <= MAX_PLAINTEXT_BYTES);
      return webcrypto.subtle.encrypt({ name: 'AES-GCM', iv: algorithm.iv }, key, data);
    },
  });
  const sandbox = {
    TextEncoder,
    TextDecoder,
    btoa(value) {
      requireValid(typeof value === 'string' && value.length <= MAX_RESULT_BYTES && !/[^\x00-\xff]/.test(value));
      return Buffer.from(value, 'latin1').toString('base64');
    },
    crypto: Object.freeze({
      subtle,
      getRandomValues(array) {
        requireValid(ArrayBuffer.isView(array) && array.byteLength === 12);
        return webcrypto.getRandomValues(array);
      },
    }),
  };
  const context = vm.createContext(sandbox, { codeGeneration: { strings: false, wasm: false } });
  new vm.Script(isolatedModule).runInContext(context, { timeout: VM_TIMEOUT_MS });
  return {
    sandbox,
    run(expression) {
      return new vm.Script(expression).runInContext(context, { timeout: VM_TIMEOUT_MS });
    },
  };
}

function decodeBase64(value) {
  requireValid(typeof value === 'string' && value.length % 4 === 0
    && value.length <= Math.ceil(MAX_RESULT_BYTES / 3) * 4
    && /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(value));
  const bytes = Buffer.from(value, 'base64');
  requireValid(bytes.toString('base64') === value);
  return bytes;
}

async function main() {
  requireValid(process.argv.length === 3);
  const input = await readInput();
  requireValid(input.op === 'encode' || input.op === 'decode');
  let plaintext;
  let responseBytes;
  if (input.op === 'encode') {
    requireValid(input.payload !== null && typeof input.payload === 'object' && !Array.isArray(input.payload));
    plaintext = JSON.stringify(input.payload);
    requireValid(Buffer.byteLength(plaintext, 'utf8') <= MAX_PLAINTEXT_BYTES);
  } else {
    responseBytes = decodeBase64(input.body_b64);
  }
  const { sandbox, run } = loadSecurityModule(process.argv[2]);
  if (input.op === 'encode') {
    sandbox.plaintext = plaintext;
    const sign = await run('__TmeWebSec_sign.getSecuritySign(plaintext)');
    const body = await run('__TmeWebSec_seccgi.encrypt(plaintext)');
    requireValid(typeof sign === 'string' && /^zzc[A-Za-z0-9]+$/.test(sign)
      && typeof body === 'string' && body.length <= MAX_RESULT_BYTES);
    return { ok: true, sign, body };
  }
  // A Buffer may share a larger allocation; the decoder must see exactly the
  // response bytes, without its slab prefix or suffix.
  sandbox.responseBytes = Uint8Array.from(responseBytes).buffer;
  const text = run('__TmeWebSec_seccgi.decrypt(responseBytes)');
  requireValid(typeof text === 'string' && Buffer.byteLength(text, 'utf8') <= MAX_RESULT_BYTES);
  return { ok: true, text };
}

main().then(result => {
  process.stdout.write(JSON.stringify(result) + '\n');
}).catch(() => {
  process.stdout.write('{"ok":false,"error":"crypto_failed"}\n');
  process.exitCode = 1;
});
