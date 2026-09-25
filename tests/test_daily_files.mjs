import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp, open, stat, unlink, rmdir} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {spawnSync} from 'node:child_process';
import {MAX_CHUNK_BYTES} from '../extension/daily-transfer.mjs';
import {
  BlobFileBackend, DailyFileReceiver, DAILY_STREAM_FORMAT, DAILY_FILE_LIMIT,
  DAILY_FILE_COUNT, DAILY_BATCH_LIMIT, DAILY_CHUNK_BYTES, DAILY_FRAME_LIMIT,
} from '../extension/daily-files.mjs';

const code = suffix => ({code: `DAILY_FILES_${suffix}`});
const id = value => value.toString(16).padStart(32, '0');
function fixture(sizes = [3], options = {}) {
  const binding = {app_id: 'synthetic-app', tenant_key: 'synthetic-tenant', user_id: 'synthetic-user',
    chat_id: 'synthetic-chat', conversation_id: 'synthetic-topic', conversation_kind: 'topic',
    batch_id: 'synthetic-batch', task_id: 'synthetic-task', ...options.binding};
  const files = sizes.map((size, index) => ({file_id: id(index + 1),
    name: options.names?.[index] ?? 'same-name.unknown', mime: options.mimes?.[index] ?? '',
    actual_size: size, declared_size: options.declared === false ? null : size, complete: true}));
  return {transferId: options.transferId ?? id(999), binding, files};
}
function base(f, seq, kind) {
  return {format: DAILY_STREAM_FORMAT, transfer_id: f.transferId, task_id: f.binding.task_id, seq, kind};
}
function* frames(f, {contents, chunkBytes = DAILY_CHUNK_BYTES} = {}) {
  let seq = 0, total = 0;
  yield {...base(f, seq++, 'begin'), binding: structuredClone(f.binding), files: structuredClone(f.files),
    total_bytes: f.files.reduce((sum, item) => sum + item.actual_size, 0), chunk_bytes: chunkBytes===MAX_CHUNK_BYTES?MAX_CHUNK_BYTES:DAILY_CHUNK_BYTES};
  for (let index = 0; index < f.files.length; index++) {
    const file = f.files[index];
    for (let offset = 0; offset < file.actual_size;) {
      const count = Math.min(chunkBytes, file.actual_size - offset);
      const bytes = contents ? contents[index].subarray(offset, offset + count) : Buffer.alloc(count, index + 1);
      assert.equal(bytes.length, count);
      yield {...base(f, seq++, 'chunk'), file_id: file.file_id, offset, size: count,
        data: Buffer.from(bytes).toString('base64')};
      offset += count;
      total += count;
    }
    yield {...base(f, seq++, 'file_end'), file_id: file.file_id, size: file.actual_size, complete: true};
  }
  yield {...base(f, seq, 'end'), file_count: f.files.length, total_bytes: total, complete: true};
}
function receiver(f, options = {}) {
  return new DailyFileReceiver({...f, check: () => true, ...options});
}
async function receive(r, input) {
  for (const frame of input) await r.accept(frame);
  assert.equal(r.status().state, 'READY');
}
function observedBackend(hooks = {}) {
  const real = new BlobFileBackend(), sinks = [];
  return {sinks,
    async open(context) {
      const sink = real.open(context);
      const observation = {context, writes: 0, finishes: 0, clears: 0, received: 0, max_write: 0};
      sinks.push(observation);
      return {
        async write(fileId, offset, bytes) {
          observation.writes++;
          observation.received += bytes.length;
          observation.max_write = Math.max(observation.max_write, bytes.length);
          if (hooks.write) return await hooks.write(sink, fileId, offset, bytes);
          return sink.write(fileId, offset, bytes);
        },
        async finish(fileId) {
          observation.finishes++;
          if (hooks.finish) return await hooks.finish(sink, fileId);
          return sink.finish(fileId);
        },
        async clear() {
          observation.clears++;
          if (hooks.clear) return await hooks.clear(sink);
          sink.clear();
        },
      };
    },
  };
}

test('arbitrary file types, duplicate/path-looking names and zero-byte files produce page Files', async () => {
  const content = [Buffer.from('two\r\nlines\0\u00e9'), Buffer.from([255, 0, 1, 2, 13, 10]), Buffer.alloc(0)];
  const f = fixture(content.map(item => item.length), {names: ['../same.zip', '../same.zip', 'NUL.mp4'],
    mimes: ['APPLICATION/X-UNLISTED', '未知格式', 'video/mp4'], declared: false});
  const r = receiver(f);
  await receive(r, frames(f, {contents: content, chunkBytes: 2}));
  const files = await r.takeFiles();
  assert.ok(Object.isFrozen(files));
  assert.equal(files.length, 3);
  assert.ok(files.every(file => file instanceof File));
  assert.deepEqual(files.map(file => [file.name, file.size]), f.files.map(file => [file.name, file.actual_size]));
  assert.equal(await files[0].text(), 'two\r\nlines\0\u00e9');
  assert.equal(files[1].size, 6);
  assert.equal(files[2].size, 0);
  assert.equal(files[0].type, 'application/x-unlisted');
  assert.equal(files[1].type, ''); // File API metadata normalization, not a type whitelist.
  await assert.rejects(r.takeFiles(), code('NOT_READY'));
  await assert.rejects(r.cancel(), code('FILES_HANDED_OFF'));
  await r.dispose();
  assert.equal(r.status().cleanup_confirmed, true);
  assert.equal(await files[0].text(), 'two\r\nlines\0\u00e9'); // Handed-off references are not revocable.
});

test('no File is released before every file_end and the final end, including all-empty batches', async () => {
  for (const sizes of [[4, 0, 8], [0, 0, 0, 0, 0]]) {
    const f = fixture(sizes), r = receiver(f), input = [...frames(f)];
    await assert.rejects(r.takeFiles(), code('NOT_READY'));
    for (const frame of input.slice(0, -1)) {
      await r.accept(frame);
      await assert.rejects(r.takeFiles(), code('NOT_READY'));
    }
    await r.accept(input.at(-1));
    assert.equal((await r.takeFiles()).length, sizes.length);
    await r.dispose();
  }
});

test('30MB plus one and a sixth file are rejected without opening a backend or affecting another receiver', async () => {
  const backend = observedBackend(), good = fixture([2]), r = receiver(good, {backend});
  await r.accept([...frames(good)][0]);
  assert.throws(() => receiver(fixture([DAILY_FILE_LIMIT + 1]), {backend}), code('SIZE_REJECTED'));
  assert.throws(() => receiver(fixture([0, 0, 0, 0, 0, 0]), {backend}), code('COUNT_REJECTED'));
  assert.equal(backend.sinks.length, 1);
  await receive(r, [...frames(good)].slice(1));
  assert.equal((await r.takeFiles())[0].size, 2);
  await r.dispose();
});

for(const chunkBytes of [DAILY_CHUNK_BYTES,MAX_CHUNK_BYTES])test(`five actual 30,000,000-byte files stream to disk with ${chunkBytes} byte writes`, async () => {
  const root = await mkdtemp(join(tmpdir(), 'poe-daily-files-'));
  const handles = new Map(), paths = [], refs = [];
  let maxWrite = 0, actualWritten = 0, writes = 0;
  const backend = {
    async open({files}) {
      for (let index = 0; index < files.length; index++) {
        const path = join(root, `${index}.bin`); // Service-generated test path; never the display name.
        paths.push(path);
        handles.set(files[index].file_id, {handle: await open(path, 'wx'), metadata: files[index], path});
      }
      return {
        async write(fileId, offset, bytes) {
          const item = handles.get(fileId);
          maxWrite = Math.max(maxWrite, bytes.length);
          let completed = 0;
          while (completed < bytes.length) {
            const {bytesWritten} = await item.handle.write(bytes, completed, bytes.length - completed, offset + completed);
            assert.ok(bytesWritten > 0);
            completed += bytesWritten;
          }
          actualWritten += completed;
          writes++;
          return completed;
        },
        async finish(fileId) {
          const item = handles.get(fileId);
          await item.handle.close();
          item.handle = null;
          const reference = Object.freeze({name: item.metadata.name, size: (await stat(item.path)).size, path: item.path});
          refs.push(reference);
          return reference;
        },
        async clear() {
          for (const item of handles.values()) {
            if (item.handle) { await item.handle.close(); item.handle = null; }
          }
          for (const path of paths) await unlink(path);
          paths.length = 0;
          await rmdir(root); // Only this generated directory; no recursive deletion.
        },
      };
    },
  };
  const f = fixture(Array(DAILY_FILE_COUNT).fill(DAILY_FILE_LIMIT));
  const r = receiver(f, {backend});
  try {
    let maxFrame = 0;
    for (const frame of frames(f,{chunkBytes})) {
      maxFrame = Math.max(maxFrame, Buffer.byteLength(JSON.stringify(frame)));
      await r.accept(frame);
    }
    assert.equal(r.status().ready, true);
    assert.equal(r.status().received_bytes, DAILY_BATCH_LIMIT);
    assert.equal(actualWritten, 150_000_000);
    assert.equal(maxWrite, chunkBytes);
    assert.equal(writes,5*Math.ceil(30_000_000/chunkBytes));
    assert.ok(maxFrame < DAILY_FRAME_LIMIT);
    assert.deepEqual((await r.takeFiles()).map(file => file.size), Array(5).fill(30_000_000));
    for (const reference of refs) assert.equal((await stat(reference.path)).size, 30_000_000);
  } finally {
    if (r.status().state === 'RECEIVING') await r.cancel();
    await r.dispose();
    assert.equal(r.status().cleanup_confirmed, true);
  }
});

test('a Blob backend sees one bounded chunk at a time and passes only Blob references into File', async () => {
  const observed = {max: 0, fileParts: []};
  class CheckedBlob extends Blob {
    constructor(parts) {
      assert.equal(parts.length, 1);
      assert.ok(parts[0] instanceof Uint8Array);
      assert.ok(parts[0].length <= DAILY_CHUNK_BYTES);
      observed.max = Math.max(observed.max, parts[0].length);
      super(parts);
    }
  }
  class CheckedFile extends File {
    constructor(parts, name, options) {
      assert.ok(parts.every(part => part instanceof Blob));
      observed.fileParts.push(parts);
      super(parts, name, options);
    }
  }
  const f = fixture([DAILY_CHUNK_BYTES * 2 + 7, 0]);
  const r = receiver(f, {backend: new BlobFileBackend({Blob: CheckedBlob, File: CheckedFile})});
  await receive(r, frames(f));
  assert.equal(observed.max, DAILY_CHUNK_BYTES);
  assert.ok(observed.fileParts.every(parts => parts.length === 0)); // Dropped at each file_end.
  assert.deepEqual((await r.takeFiles()).map(file => file.size), f.files.map(file => file.actual_size));
  await r.dispose();
});

test('begin must match the trusted task, user, topic, batch and frozen manifest', async () => {
  const changes = [
    frame => { frame.transfer_id = id(888); }, frame => { frame.task_id = 'other'; },
    ...['app_id', 'tenant_key', 'user_id', 'chat_id', 'conversation_id', 'batch_id', 'task_id']
      .map(key => frame => { frame.binding[key] = 'other'; }),
    frame => { frame.binding.conversation_kind = 'draft'; },
    frame => { frame.files[0].file_id = id(2); }, frame => { frame.files[0].name = 'changed'; },
    frame => { frame.files[0].mime = 'other/type'; },
    frame => { frame.files[0].actual_size = frame.files[0].declared_size = 2; frame.total_bytes = 2; },
    frame => { frame.files[0].declared_size = null; },
  ];
  for (const change of changes) {
    const f = fixture(), backend = observedBackend(), r = receiver(f, {backend});
    const frame = [...frames(f)][0];
    change(frame);
    await assert.rejects(r.accept(frame), code('BINDING_MISMATCH'));
    assert.equal(backend.sinks.length, 0);
    await assert.rejects(r.takeFiles(), code('NOT_READY'));
  }
});

test('sequence gaps, repeats, wrong file order/offset/task and malformed byte counts fail the entire transfer', async () => {
  const changes = [
    [frame => { frame.seq++; }, 'SEQUENCE_INVALID'],
    [frame => { frame.seq--; }, 'SEQUENCE_INVALID'],
    [frame => { frame.file_id = id(2); }, 'FILE_ORDER_INVALID'],
    [frame => { frame.offset = 1; }, 'OFFSET_INVALID'],
    [frame => { frame.task_id = 'next-task'; }, 'BINDING_MISMATCH'],
    [frame => { frame.transfer_id = id(1); }, 'BINDING_MISMATCH'],
    [frame => { frame.size = 0; frame.data = ''; }, 'CHUNK_INVALID'],
    [frame => { frame.size = 1; }, 'CHUNK_INVALID'],
    [frame => { frame.data = 'AAAA!!!!'; }, 'CHUNK_INVALID'],
    [frame => { frame.data = 'A'.repeat(4 * Math.ceil(DAILY_CHUNK_BYTES / 3) + 4); }, 'CHUNK_INVALID'],
  ];
  for (const [change, expected] of changes) {
    const f = fixture([5]), backend = observedBackend(), r = receiver(f, {backend}), input = [...frames(f)];
    await r.accept(input[0]);
    change(input[1]);
    await assert.rejects(r.accept(input[1]), code(expected));
    assert.equal(r.status().state, 'FAILED');
    assert.equal(backend.sinks[0].clears, 1);
    assert.equal(r.status().cleanup_confirmed, true);
    await assert.rejects(r.accept(input[2]), code('CLOSED'));
    await assert.rejects(r.takeFiles(), code('NOT_READY'));
  }
});

test('duplicate chunks after an accepted prefix cannot make an upload-ready batch', async () => {
  const f = fixture([6]), r = receiver(f), input = [...frames(f, {chunkBytes: 3})];
  await r.accept(input[0]);
  await r.accept(input[1]);
  await assert.rejects(r.accept(input[1]), code('SEQUENCE_INVALID'));
  assert.equal(r.status().received_bytes, 3);
  assert.equal(r.status().cleanup_confirmed, true);
  await assert.rejects(r.takeFiles(), code('NOT_READY'));
});

test('file_end and batch end require declared/actual totals and explicit completion', async () => {
  for (const change of [
    input => { input.splice(1, 1); input.forEach((frame, seq) => { frame.seq = seq; }); },
    input => { input[2].size++; }, input => { input[2].complete = false; },
    input => { input[3].file_count++; }, input => { input[3].total_bytes++; },
    input => { input[3].complete = false; },
    input => { input.splice(2, 1); input[2].seq = 2; },
  ]) {
    const f = fixture([4]), r = receiver(f), input = [...frames(f)];
    change(input);
    await assert.rejects(receive(r, input), code('NOT_COMPLETE'));
    assert.equal(r.status().cleanup_confirmed, true);
    await assert.rejects(r.takeFiles(), code('NOT_READY'));
  }
});

test('a chunk beyond the frozen file size is rejected even if below 30MB', async () => {
  const f = fixture([2]), r = receiver(f), input = [...frames(f)];
  input[1].size = 3;
  input[1].data = 'AAAA';
  await r.accept(input[0]);
  await assert.rejects(r.accept(input[1]), code('SIZE_MISMATCH'));
  assert.equal(r.status().received_bytes, 0);
});

test('truncated streams discard completed and partial files instead of releasing a subset', async () => {
  const f = fixture([2, 3]), backend = observedBackend(), r = receiver(f, {backend});
  const input = [...frames(f)];
  for (const frame of input.slice(0, 4)) await r.accept(frame);
  assert.equal(r.status().completed_files, 1);
  await r.interrupt();
  assert.equal(r.status().state, 'FAILED');
  assert.equal(r.status().code, 'DAILY_FILES_INTERRUPTED');
  assert.equal(backend.sinks[0].clears, 1);
  await assert.rejects(r.takeFiles(), code('NOT_READY'));
});

test('wire abort before begin or during reception clears only its own transfer', async () => {
  const backend = observedBackend(), other = fixture([8], {transferId: id(888), binding: {task_id: 'other-task'}});
  const otherReceiver = receiver(other, {backend});
  await otherReceiver.accept([...frames(other)][0]);
  for (const started of [false, true]) {
    const f = fixture([2]), r = receiver(f, {backend});
    if (started) for (const frame of [...frames(f)].slice(0, 2)) await r.accept(frame);
    const status = r.status();
    await r.accept({...base(f, status.next_seq, 'abort'), code: 'ATTACHMENT_TRANSFER_CANCELLED',
      total_bytes: status.received_bytes});
    assert.equal(r.status().state, 'CANCELLED');
    assert.equal(r.status().cleanup_confirmed, true);
    await assert.rejects(r.takeFiles(), code('NOT_READY'));
  }
  assert.equal(backend.sinks[0].clears, 0);
  await receive(otherReceiver, [...frames(other)].slice(1));
  assert.equal((await otherReceiver.takeFiles())[0].size, 8);
  await otherReceiver.dispose();
  assert.equal(backend.sinks[0].clears, 1);
});

test('cancel is idempotent and an old receiver can never accept the next user task', async () => {
  const f = fixture(), backend = observedBackend(), r = receiver(f, {backend});
  await r.accept([...frames(f)][0]);
  await r.cancel();
  await r.cancel();
  assert.equal(backend.sinks[0].clears, 1);
  await assert.rejects(r.accept([...frames(fixture([1], {transferId: id(777)}))][0]), code('CLOSED'));
  assert.equal(backend.sinks.length, 1);
});

test('backend write failure, short write and finish failure never release partial Files or raw error text', async () => {
  for (const hooks of [
    {write() { throw new Error('private backend path'); }},
    {write(sink, fileId, offset, bytes) { sink.write(fileId, offset, bytes); return bytes.length - 1; }},
    {finish() { throw new Error('private backend path'); }},
    {finish(sink, fileId) { const file = sink.finish(fileId); return {name: file.name, size: file.size + 1}; }},
  ]) {
    const f = fixture([2]), backend = observedBackend(hooks), r = receiver(f, {backend});
    await assert.rejects(receive(r, frames(f)), failure => {
      assert.ok(!failure.message.includes('private'));
      return failure.code.startsWith('DAILY_FILES_');
    });
    assert.equal(r.status().state, 'FAILED');
    assert.equal(r.status().cleanup_confirmed, true);
    assert.equal(backend.sinks[0].clears, 1);
    await assert.rejects(r.takeFiles(), code('NOT_READY'));
  }
});

test('cleanup failures remain explicit and dispose can explicitly retry only the owned cleanup', async () => {
  let unavailable = true;
  const backend = observedBackend({clear(sink) {
    if (unavailable) throw new Error('private cleanup path');
    sink.clear();
  }});
  const f = fixture(), r = receiver(f, {backend}), input = [...frames(f)];
  await r.accept(input[0]);
  input[1].seq++;
  await assert.rejects(r.accept(input[1]), code('SEQUENCE_INVALID'));
  assert.equal(r.status().cleanup_confirmed, false);
  assert.equal(backend.sinks[0].clears, 1);
  unavailable = false;
  await r.dispose();
  assert.equal(r.status().cleanup_confirmed, true);
  assert.equal(backend.sinks[0].clears, 2);
});

function pausedWriter() {
  let start, release;
  const entered = new Promise(resolve => { start = resolve; });
  const gate = new Promise(resolve => { release = resolve; });
  const backend = observedBackend({async write(sink, fileId, offset, bytes) {
    start();
    await gate;
    return sink.write(fileId, offset, bytes);
  }});
  return {backend, entered, release};
}

test('cancellation during an asynchronous write waits for owned cleanup and cannot resurrect readiness', async () => {
  const f = fixture([3]), pause = pausedWriter(), r = receiver(f, {backend: pause.backend}), input = [...frames(f)];
  await r.accept(input[0]);
  const pending = assert.rejects(r.accept(input[1]), code('CANCELLED'));
  await pause.entered;
  const cancelled = r.cancel();
  assert.equal(r.status().state, 'CANCELLED');
  await assert.rejects(r.takeFiles(), code('NOT_READY'));
  pause.release();
  await pending;
  await cancelled;
  assert.equal(r.status().cleanup_confirmed, true);
  assert.equal(pause.backend.sinks[0].clears, 1);
});

test('overlapping frame calls fail closed instead of queueing an unbounded batch in memory', async () => {
  const f = fixture([3]), pause = pausedWriter(), r = receiver(f, {backend: pause.backend}), input = [...frames(f)];
  await r.accept(input[0]);
  const first = assert.rejects(r.accept(input[1]), code('BACKPRESSURE_REQUIRED'));
  await pause.entered;
  const second = assert.rejects(r.accept(input[2]), code('BACKPRESSURE_REQUIRED'));
  pause.release();
  await first;
  await second;
  assert.equal(r.status().cleanup_confirmed, true);
  assert.equal(pause.backend.sinks[0].clears, 1);
});

test('changed page/task context is checked after async writes and again before handing off files', async () => {
  let current = true;
  const f = fixture([3]), pause = pausedWriter();
  const r = receiver(f, {backend: pause.backend, check: () => current}), input = [...frames(f)];
  await r.accept(input[0]);
  const pending = assert.rejects(r.accept(input[1]), code('CONTEXT_CHANGED'));
  await pause.entered;
  current = false;
  pause.release();
  await pending;
  assert.equal(r.status().cleanup_confirmed, true);
  current = true;
  const ready = receiver(f, {check: () => current});
  await receive(ready, frames(f));
  current = false;
  await assert.rejects(ready.takeFiles(), code('CONTEXT_CHANGED'));
  assert.equal(ready.status().cleanup_confirmed, true);
});

test('frozen metadata is detached from caller aliases and frame getters do not execute', async () => {
  const f = fixture([2]), expected = structuredClone(f), r = receiver(f);
  f.binding.user_id = 'changed';
  f.files[0].name = 'changed';
  await receive(r, frames(expected));
  assert.equal((await r.takeFiles())[0].name, expected.files[0].name);
  await r.dispose();
  let accessed = 0;
  const other = receiver(expected), frame = [...frames(expected)][0];
  Object.defineProperty(frame, 'total_bytes', {enumerable: true, get() { accessed++; return 2; }});
  await assert.rejects(other.accept(frame), code('FRAME_INVALID'));
  assert.equal(accessed, 0);
});

test('strict metadata and protocol fields reject incomplete downloads and invalid sizes without a content policy', async () => {
  for (const change of [
    f => { f.files[0].actual_size = f.files[0].declared_size = -1; },
    f => { f.files[0].actual_size = f.files[0].declared_size = 1.2; },
    f => { f.files[0].actual_size = f.files[0].declared_size = true; },
    f => { f.files[0].declared_size = 1; },
    f => { f.files[0].complete = false; },
    f => { f.files[0].name = '\ud800'; },
    f => { f.files[0].name = 'a\0b'; },
    f => { f.files[0].mime = 'x'.repeat(257); },
    f => { f.files.push({...f.files[0]}); },
    f => { f.binding.conversation_kind = 'latest'; },
  ]) {
    const f = fixture();
    change(f);
    assert.throws(() => receiver(f));
  }
  const f = fixture([3]), r = receiver(f), input = [...frames(f)];
  input[0].files[0].extra_content_proof = 'not part of the daily contract';
  await assert.rejects(r.accept(input[0]), code('FRAME_INVALID'));
});

for(const chunkBytes of [DAILY_CHUNK_BYTES,MAX_CHUNK_BYTES])test(`Python and JS agree for empty, duplicate-name and multi-chunk files at ${chunkBytes}`, async () => {
  const project = resolve(fileURLToPath(new URL('..', import.meta.url)));
  const script = `
from dataclasses import asdict
from io import BytesIO
import json
from tempfile import TemporaryDirectory
from bridge.attachment_stream import AttachmentSpool, AttachmentStream, TransferBinding
binding = TransferBinding('app','tenant','user','chat','topic','topic','batch','task')
with TemporaryDirectory(prefix='poe-daily-interop-') as directory:
    spool = AttachmentSpool(directory, binding)
    for data, mime in [(b'', ''), (b'first-page\\r\\nsecond-page', 'application/x-unlisted'), (b'x' * 70001, 'video/mp4')]:
        spool.receive(BytesIO(data), name='../same.unknown', mime=mime, declared_size=len(data))
    spool.freeze()
    stream = AttachmentStream(spool, binding=binding, chunk_bytes=${chunkBytes})
    output = {'transferId': stream.transfer_id, 'binding': asdict(binding), 'files': [asdict(item) for item in spool.files], 'frames': []}
    try:
        while True:
            frame = stream.next_frame()
            if frame is None: break
            output['frames'].append(frame)
        print(json.dumps(output, ensure_ascii=False))
    finally:
        if stream.state not in ('DONE','FAILED','CANCELLED'): stream.cancel()
        spool.cleanup()
`;
  const result = spawnSync('python', ['-c', script], {cwd: project, encoding: 'utf8', timeout: 15_000, maxBuffer: 200_000});
  assert.equal(result.error, undefined);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stderr, '');
  const {frames: input, ...f} = JSON.parse(result.stdout), r = receiver(f);
  await receive(r, input);
  const files = await r.takeFiles();
  assert.deepEqual(files.map(file => file.size), [0, 23, 70001]);
  assert.equal(await files[1].text(), 'first-page\r\nsecond-page');
  assert.equal(r.status().received_bytes, 70_024);
  await r.dispose();
});

test('64KiB frames still reject a 16KiB manifest and interruptions cannot produce Files',async()=>{
  const f=fixture([70000]),input=frames(f,{chunkBytes:65536}),r=receiver(f);
  const begin=input.next().value;begin.chunk_bytes=16384;await r.accept(begin);
  await assert.rejects(r.accept(input.next().value),code('CHUNK_INVALID'));
  await assert.rejects(r.takeFiles());await r.dispose();
  const r2=receiver(f),second=frames(f,{chunkBytes:65536});
  await r2.accept(second.next().value);await r2.accept(second.next().value);await r2.cancel();
  await assert.rejects(r2.takeFiles());assert.equal(r2.status().cleanup_confirmed,true);
});
