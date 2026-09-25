// Daily attachment_stream_v1 receiver. No DOM, network, parsing or submission.
// The caller supplies the frozen task metadata and a current-document check.
// Await each accept() before requesting the next frame (bounded backpressure).
// Run the Blob backend in the receiving page's isolated world, then use the
// returned Files there. Chrome messaging uses JSON, not transferable Files.
// A service-worker/document loss is an interruption, never a resumable upload.

import {LEGACY_CHUNK_BYTES,MAX_CHUNK_BYTES} from './daily-transfer.mjs';
export const DAILY_STREAM_FORMAT = 'attachment_stream_v1';
export const DAILY_FILE_LIMIT = 30_000_000;
export const DAILY_FILE_COUNT = 5;
export const DAILY_BATCH_LIMIT = 150_000_000;
export const DAILY_CHUNK_BYTES = LEGACY_CHUNK_BYTES;
export const DAILY_FRAME_LIMIT = 98_304;

const bindingKeys = ['app_id', 'tenant_key', 'user_id', 'chat_id',
  'conversation_id', 'conversation_kind', 'batch_id', 'task_id'];
const fileKeys = ['file_id', 'name', 'mime', 'actual_size', 'declared_size', 'complete'];
const commonKeys = ['format', 'transfer_id', 'task_id', 'seq', 'kind'];
const frameKeys = {
  begin: ['binding', 'files', 'total_bytes', 'chunk_bytes'],
  chunk: ['file_id', 'offset', 'size', 'data'],
  file_end: ['file_id', 'size', 'complete'],
  end: ['file_count', 'total_bytes', 'complete'],
  abort: ['code', 'total_bytes'],
};
const encoder = new TextEncoder();
const knownErrors = new WeakSet();
function error(code) {
  const result = Object.assign(new Error(code), {code});
  knownErrors.add(result);
  return result;
}
function require(value, code) {
  if (!value) throw error(`DAILY_FILES_${code}`);
}
function record(value, keys) {
  require(value !== null && typeof value === 'object'
    && [Object.prototype, null].includes(Object.getPrototypeOf(value)), 'FRAME_INVALID');
  const descriptors = Object.getOwnPropertyDescriptors(value);
  require(Reflect.ownKeys(descriptors).length === keys.length && keys.every(key =>
    Object.hasOwn(descriptors, key) && descriptors[key].enumerable
    && Object.hasOwn(descriptors[key], 'value')), 'FRAME_INVALID');
  return Object.fromEntries(keys.map(key => [key, descriptors[key].value]));
}
function text(value, max, empty = false) {
  require(typeof value === 'string' && (empty || value.length > 0)
    && !/[\u0000-\u001f]/u.test(value), 'METADATA_INVALID');
  // Python UTF-8 serialization rejects lone surrogates; do not replace them.
  for (const character of value) {
    const point = character.codePointAt(0);
    require(point < 0xd800 || point > 0xdfff, 'METADATA_INVALID');
  }
  require(encoder.encode(value).length <= max, 'METADATA_INVALID');
  return value;
}
const token = value => typeof value === 'string' && /^[0-9a-f]{32}$/u.test(value);
const size = value => Number.isSafeInteger(value) && value >= 0 && value <= DAILY_FILE_LIMIT;
function bindingCopy(value) {
  const result = record(value, bindingKeys);
  for (const key of bindingKeys) text(result[key], 256);
  require(['draft', 'topic'].includes(result.conversation_kind), 'BINDING_INVALID');
  return Object.freeze(result);
}
function filesCopy(value) {
  require(Array.isArray(value) && value.length >= 1 && value.length <= DAILY_FILE_COUNT,
    'COUNT_REJECTED');
  const descriptors = Object.getOwnPropertyDescriptors(value);
  require(Reflect.ownKeys(descriptors).length === value.length + 1, 'FRAME_INVALID');
  const seen = new Set();
  const result = Array.from({length: value.length}, (_, index) => {
    const descriptor = descriptors[String(index)];
    require(descriptor?.enumerable && Object.hasOwn(descriptor, 'value'), 'FRAME_INVALID');
    const item = record(descriptor.value, fileKeys);
    require(token(item.file_id) && !seen.has(item.file_id), 'FILE_ID_INVALID');
    seen.add(item.file_id);
    text(item.name, 1024);
    text(item.mime, 256, true);
    require(size(item.actual_size), 'SIZE_REJECTED');
    require(item.declared_size === null || (size(item.declared_size)
      && item.declared_size === item.actual_size), 'SIZE_MISMATCH');
    require(item.complete === true, 'NOT_COMPLETE');
    return Object.freeze(item);
  });
  require(result.reduce((total, item) => total + item.actual_size, 0) <= DAILY_BATCH_LIMIT,
    'SIZE_REJECTED');
  return Object.freeze(result);
}
function frameCopy(value) {
  const kind = Object.getOwnPropertyDescriptor(value ?? {}, 'kind')?.value;
  require(typeof kind === 'string' && Object.hasOwn(frameKeys, kind), 'FRAME_INVALID');
  const result = record(value, [...commonKeys, ...frameKeys[kind]]);
  if (kind === 'begin') {
    result.binding = bindingCopy(result.binding);
    result.files = filesCopy(result.files);
  } else if (kind === 'chunk') {
    require(typeof result.data === 'string' && result.data.length <= 4 * Math.ceil(MAX_CHUNK_BYTES / 3),
      'CHUNK_INVALID');
  }
  for (const [key, field] of Object.entries(result)) {
    if (kind === 'begin' && ['binding', 'files'].includes(key)) continue;
    require(field === null || ['string', 'number', 'boolean'].includes(typeof field), 'FRAME_INVALID');
  }
  // Only snapshotted scalar/metadata fields reach JSON; getters/toJSON cannot
  // execute here. This limit is per frame, not a smaller attachment quota.
  require(encoder.encode(JSON.stringify(result)).length <= DAILY_FRAME_LIMIT, 'FRAME_TOO_LARGE');
  return result;
}
function decodeChunk(data, count, limit) {
  require(Number.isSafeInteger(count) && count > 0 && count <= limit, 'CHUNK_INVALID');
  const padding = (3 - count % 3) % 3;
  require(data.length === 4 * Math.ceil(count / 3)
    && !/[^A-Za-z0-9+/]/u.test(data.slice(0, data.length - padding))
    && data.slice(data.length - padding) === '='.repeat(padding), 'CHUNK_INVALID');
  let decoded;
  try { decoded = atob(data); } catch { throw error('DAILY_FILES_CHUNK_INVALID'); }
  require(decoded.length === count, 'SIZE_MISMATCH');
  const bytes = new Uint8Array(count);
  for (let index = 0; index < count; index++) bytes[index] = decoded.charCodeAt(index);
  return bytes;
}

/**
 * Actual browser backend, not a mock. Each accepted byte chunk becomes a Blob;
 * file_end constructs a File from those Blobs and drops the old parts array.
 * No full-batch ArrayBuffer, file readback or content fingerprint is produced.
 * Chrome controls Blob memory/disk placement and copying; this is not a claim
 * of zero-copy, disk-only storage or a measured browser memory peak.
 *
 * A custom backend implements open({transferId, binding, files}) -> sink with
 * write(fileId, offset, Uint8Array) -> actual written count,
 * finish(fileId) -> immutable File/reference with name and size,
 * clear() -> release only this sink's resources. Writes may be async. Disk
 * backends must not delete data still used by references taken by the caller.
 */
export class BlobFileBackend {
  #Blob;
  #File;
  constructor({Blob: BlobConstructor = globalThis.Blob, File: FileConstructor = globalThis.File} = {}) {
    require(typeof BlobConstructor === 'function' && typeof FileConstructor === 'function', 'UNSUPPORTED');
    this.#Blob = BlobConstructor;
    this.#File = FileConstructor;
  }
  open({files}) {
    const entries = new Map(files.map(metadata => [metadata.file_id,
      {metadata, size: 0, parts: [], finished: false}]));
    const BlobConstructor = this.#Blob, FileConstructor = this.#File;
    let closed = false;
    function entry(fileId) {
      require(!closed && entries.has(fileId), 'BACKEND_CLOSED');
      return entries.get(fileId);
    }
    return {
      write(fileId, offset, bytes) {
        const item = entry(fileId);
        require(!item.finished && offset === item.size, 'OFFSET_INVALID');
        require(bytes instanceof Uint8Array && bytes.length > 0 && bytes.length <= MAX_CHUNK_BYTES,
          'CHUNK_INVALID');
        require(item.size + bytes.length <= item.metadata.actual_size, 'SIZE_MISMATCH');
        const part = new BlobConstructor([bytes]);
        require(part.size === bytes.length, 'SIZE_MISMATCH');
        item.parts.push(part);
        item.size += bytes.length;
        return bytes.length;
      },
      finish(fileId) {
        const item = entry(fileId);
        require(!item.finished && item.size === item.metadata.actual_size, 'NOT_COMPLETE');
        const file = new FileConstructor(item.parts, item.metadata.name,
          {type: item.metadata.mime, lastModified: 0, endings: 'transparent'});
        require(file.size === item.size && file.name === item.metadata.name, 'BACKEND_INVALID');
        // File normalizes MIME metadata per the File API (ASCII lowercase or
        // empty for non-ASCII). It does not parse or convert the file contents.
        item.parts.length = 0;
        item.finished = true;
        return file;
      },
      clear() {
        for (const item of entries.values()) item.parts.length = 0;
        entries.clear();
        closed = true;
        // Dropping owned Blob references is not secure erasure and cannot
        // revoke Files already handed to a page/DOM/upload by the caller.
      },
    };
  }
}

export class DailyFileReceiver {
  #transferId;
  #binding;
  #files;
  #backend;
  #check;
  #sink = null;
  #state = 'NEW';
  #code = 'DAILY_FILES_NOT_STARTED';
  #seq = 0;
  #index = 0;
  #offset = 0;
  #received = 0;
  #total;
  #prepared = [];
  #inFlight = null;
  #cleaning = null;
  #cleanupConfirmed = true;
  #chunkBytes = LEGACY_CHUNK_BYTES;

  constructor({transferId, binding, files, backend = new BlobFileBackend(), check}) {
    require(token(transferId), 'TRANSFER_INVALID');
    this.#transferId = transferId;
    this.#binding = bindingCopy(binding);
    this.#files = filesCopy(files);
    this.#total = this.#files.reduce((total, item) => total + item.actual_size, 0);
    require(typeof backend?.open === 'function', 'BACKEND_INVALID');
    require(typeof check === 'function', 'CHECK_REQUIRED');
    this.#backend = backend;
    this.#check = check;
  }
  status() {
    return {state: this.#state, code: this.#code, next_seq: this.#seq,
      received_bytes: this.#received, total_bytes: this.#total,
      completed_files: this.#index, ready: this.#state === 'READY',
      cleanup_confirmed: this.#cleanupConfirmed};
  }
  #live() {
    require(!['FAILED', 'CANCELLED', 'CLOSED'].includes(this.#state), 'CLOSED');
    let current;
    try { current = this.#check(); } catch { throw error('DAILY_FILES_CHECK_FAILED'); }
    require(current === true, 'CONTEXT_CHANGED');
  }
  #stop(state, code) {
    if (!['FAILED', 'CANCELLED', 'CLOSED'].includes(this.#state)) {
      this.#state = state;
      this.#code = code;
    }
    this.#prepared = [];
  }
  async #clearOnce() {
    this.#prepared = [];
    if (!this.#sink) return;
    try {
      await this.#sink.clear();
      this.#sink = null;
      this.#cleanupConfirmed = true;
    } catch {
      // Preserve the primary failure and report incomplete local cleanup.
      // No retry loop, no deletion outside this sink and no false IDLE claim.
      this.#cleanupConfirmed = false;
    }
  }
  async #clear() {
    if (this.#cleaning) return await this.#cleaning;
    this.#cleaning = this.#clearOnce();
    try { await this.#cleaning; } finally { this.#cleaning = null; }
  }
  async #handle(frame) {
    this.#live();
    require(frame.format === DAILY_STREAM_FORMAT && frame.transfer_id === this.#transferId
      && frame.task_id === this.#binding.task_id, 'BINDING_MISMATCH');
    require(Number.isSafeInteger(frame.seq) && frame.seq === this.#seq, 'SEQUENCE_INVALID');
    if (frame.kind === 'abort') {
      require(frame.code === 'ATTACHMENT_TRANSFER_CANCELLED' && frame.total_bytes === this.#received,
        'ABORT_INVALID');
      this.#seq++;
      this.#stop('CANCELLED', 'DAILY_FILES_CANCELLED');
      await this.#clear();
      return;
    }
    if (this.#state === 'NEW') {
      require(frame.kind === 'begin', 'BEGIN_REQUIRED');
      require(bindingKeys.every(key => frame.binding[key] === this.#binding[key])
        && frame.files.length === this.#files.length
        && frame.files.every((file, index) => fileKeys.every(key => file[key] === this.#files[index][key])),
      'BINDING_MISMATCH');
      require(frame.total_bytes === this.#total && [LEGACY_CHUNK_BYTES,MAX_CHUNK_BYTES].includes(frame.chunk_bytes), 'SIZE_MISMATCH');
      this.#chunkBytes = frame.chunk_bytes;
      this.#state = 'RECEIVING';
      this.#code = 'DAILY_FILES_RECEIVING';
      this.#cleanupConfirmed = false;
      this.#sink = await this.#backend.open({transferId: this.#transferId,
        binding: this.#binding, files: this.#files});
      require(this.#sink && ['write', 'finish', 'clear'].every(key => typeof this.#sink[key] === 'function'),
        'BACKEND_INVALID');
      this.#live();
    } else {
      require(this.#state === 'RECEIVING', 'UNEXPECTED_FRAME');
      const metadata = this.#files[this.#index];
      if (frame.kind === 'chunk') {
        require(metadata && frame.file_id === metadata.file_id, 'FILE_ORDER_INVALID');
        require(Number.isSafeInteger(frame.offset) && frame.offset === this.#offset, 'OFFSET_INVALID');
        const bytes = decodeChunk(frame.data, frame.size, this.#chunkBytes);
        require(this.#offset + bytes.length <= metadata.actual_size, 'SIZE_MISMATCH');
        const written = await this.#sink.write(metadata.file_id, this.#offset, bytes);
        this.#live();
        require(written === bytes.length, 'WRITE_INCOMPLETE');
        this.#offset += written;
        this.#received += written;
      } else if (frame.kind === 'file_end') {
        require(metadata && frame.file_id === metadata.file_id, 'FILE_ORDER_INVALID');
        require(frame.complete === true && frame.size === metadata.actual_size
          && this.#offset === metadata.actual_size, 'NOT_COMPLETE');
        const file = await this.#sink.finish(metadata.file_id);
        this.#live();
        require(file && file.name === metadata.name && file.size === metadata.actual_size, 'BACKEND_INVALID');
        this.#prepared.push(file);
        this.#index++;
        this.#offset = 0;
      } else if (frame.kind === 'end') {
        require(this.#index === this.#files.length && frame.file_count === this.#files.length
          && frame.total_bytes === this.#received && this.#received === this.#total
          && frame.complete === true, 'NOT_COMPLETE');
        this.#state = 'READY';
        this.#code = 'DAILY_FILES_READY';
      } else {
        throw error('DAILY_FILES_UNEXPECTED_FRAME');
      }
    }
    this.#seq++;
  }
  async accept(value) {
    require(!['TAKEN', 'CLOSED', 'FAILED', 'CANCELLED'].includes(this.#state), 'CLOSED');
    if (this.#inFlight) {
      this.#stop('FAILED', 'DAILY_FILES_BACKPRESSURE_REQUIRED');
      await this.#inFlight;
      throw error(this.#code);
    }
    let settle;
    this.#inFlight = new Promise(resolve => { settle = resolve; });
    try {
      const frame = frameCopy(value);
      await this.#handle(frame);
      if (this.#state === 'FAILED' || (this.#state === 'CANCELLED' && frame.kind !== 'abort')) {
        throw error(this.#code);
      }
      return this.status();
    } catch (failure) {
      this.#stop('FAILED', knownErrors.has(failure) ? failure.code : 'DAILY_FILES_BACKEND_FAILED');
      await this.#clear();
      throw error(this.#code);
    } finally {
      this.#inFlight = null;
      settle();
    }
  }
  async takeFiles() {
    require(!this.#inFlight && this.#state === 'READY', 'NOT_READY');
    try {
      this.#live();
      const result = Object.freeze([...this.#prepared]);
      this.#prepared = [];
      this.#state = 'TAKEN';
      this.#code = 'DAILY_FILES_TAKEN';
      return result;
    } catch (failure) {
      this.#stop('FAILED', knownErrors.has(failure) ? failure.code : 'DAILY_FILES_BACKEND_FAILED');
      await this.#clear();
      throw error(this.#code);
    }
  }
  async #stopInput(state, code) {
    require(this.#state !== 'TAKEN', 'FILES_HANDED_OFF');
    this.#stop(state, code);
    if (this.#inFlight) await this.#inFlight;
    else await this.#clear();
    return this.status();
  }
  async cancel() { return await this.#stopInput('CANCELLED', 'DAILY_FILES_CANCELLED'); }
  async interrupt() { return await this.#stopInput('FAILED', 'DAILY_FILES_INTERRUPTED'); }
  async dispose() {
    require(!this.#inFlight && this.#state !== 'RECEIVING', 'IN_USE');
    // After takeFiles(), the caller first clears its DOM/upload references.
    // These Files are not revocable and clearing this sink cannot delete Poe's
    // copy or prove that an upstream upload/question did not happen.
    this.#stop('CLOSED', 'DAILY_FILES_CLOSED');
    await this.#clear();
    return this.status();
  }
}
