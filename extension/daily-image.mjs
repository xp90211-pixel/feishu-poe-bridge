// Actual Sunburst answer layout observed 2026-09-23. Inspect only the original
// assistant body, excluding avatars, question attachments and arbitrary links.
import {chunkSize,encodeChunk} from './daily-transfer.mjs';
const sourcePattern = /^https:\/\/pfst\.cf2\.poecdn\.net\/base\/image\/[0-9a-f]{64}\?w=[1-9][0-9]*&h=[1-9][0-9]*&pmaid=[1-9][0-9]*$/u;
const fail = () => { throw Object.assign(new Error('DAILY_IMAGE_RESULT_UNVERIFIED'), {dailyCode:'DAILY_IMAGE_RESULT_UNVERIFIED'}); };
const has = (node, prefix) => Array.from(node?.classList ?? []).some(value => value.startsWith(prefix));

export function inspectDailyImages(answer, visible) {
  const bodies = Array.from(answer.querySelectorAll('[class]')).filter(node => has(node,'Message_selectableText__') && visible(node));
  if (bodies.length !== 1) fail();
  const body = bodies[0];
  if (body.querySelector('video,audio,iframe,object,embed')) fail();
  const containers = Array.from(body.querySelectorAll('[class]')).filter(node => has(node,'MarkdownImage_imageContainer__'));
  const images = Array.from(body.querySelectorAll('img'));
  if (!containers.length) {
    if (images.length || body.textContent.trim()) fail();
    return {ready:false,images:[]};
  }
  if (containers.length !== images.length) fail();
  const sources = new Set(), result = [];
  let loaded = true;
  for (const container of containers) {
    const items = Array.from(container.querySelectorAll('img'));
    const buttons = Array.from(container.querySelectorAll('button'));
    if (!visible(container) || items.length !== 1 || !has(items[0],'MarkdownImage_image__')
      || buttons.length !== 1 || !has(buttons[0],'MarkdownImage_downloadImageButton__')
      || buttons[0].getAttribute('data-downloading') !== 'false'
      || buttons[0].disabled || buttons[0].getAttribute('aria-disabled') === 'true') fail();
    const img = items[0], source = img.currentSrc || img.getAttribute('src');
    if (!sourcePattern.test(source ?? '') || source !== img.getAttribute('src') || sources.has(source)) fail();
    sources.add(source);
    const url = new URL(source), width = Number(url.searchParams.get('w')), height = Number(url.searchParams.get('h'));
    if (![width,height].every(value => Number.isSafeInteger(value) && value > 0 && value <= 32768)) fail();
    if (!img.complete || !img.naturalWidth || !img.naturalHeight) loaded = false;
    else if (img.naturalWidth !== width || img.naturalHeight !== height) fail();
    result.push({source_url:source,width,height});
  }
  // Report every output in DOM order. Never silently keep only the first image.
  return {ready:loaded,images:result};
}

// Browser-managed ordinary CORS read of the exact already displayed asset.
// No additional host permission, credential export, transformation, or total quota.
const streamFail = code => Object.assign(new Error(code), {dailyCode: code});
const streamRequire = (condition, code) => { if (!condition) throw streamFail(code); };
export async function inspectDailyImageLink({inspect,window:win=globalThis}) {
  const media=inspect(),controller=new win.AbortController();
  streamRequire(media.ready && sourcePattern.test(media.source_url),'DAILY_IMAGE_RESULT_UNVERIFIED');
  let timer,response,networkFailure=false;
  try {
    response=await Promise.race([win.fetch(media.source_url,{method:'HEAD',mode:'cors',credentials:'omit',
      redirect:'error',cache:'no-store',referrerPolicy:'no-referrer',signal:controller.signal}),
      new Promise((_,reject)=>{timer=win.setTimeout(()=>{controller.abort();reject(new Error('timeout'));},8000);})]);
  } catch {networkFailure=true;} finally {win.clearTimeout(timer);}
  const actual=inspect();
  streamRequire(actual.ready && ['source_url','width','height'].every(k=>actual[k]===media[k]),'DAILY_IMAGE_SOURCE_CHANGED');
  streamRequire(!networkFailure && ![408,425,429].includes(response?.status)
    && !(response?.status>=500 && response.status!==501),'DAILY_IMAGE_PUBLIC_LINK_NETWORK_WAIT');
  const mime=response?.headers.get('content-type')?.split(';')[0].trim().toLowerCase();
  if(response?.status===200 && !response.redirected && ['basic','cors'].includes(response.type)
    && response.url===media.source_url && ['image/png','image/jpeg','image/webp','image/gif','image/avif'].includes(mime))
    return {available:true,source_url:media.source_url,mime,checked_at_ms:Date.now()};
  return {available:false,code:'DAILY_IMAGE_PUBLIC_LINK_UNAVAILABLE'};
}

export class DailyImageDownload {
  constructor({inspect, window: win = globalThis, chunkBytes}) {
    this.chunkBytes = chunkSize(chunkBytes);
    this.inspect = inspect; this.win = win; this.state = 'NEW'; this.size = 0;
    this.reader = null; this.controller = null; this.reading = false;
    this.pagehide = () => { void this.abort(); };
  }
  assertSame() {
    const actual = this.inspect();
    streamRequire(actual.ready && ['source_url','width','height'].every(key => actual[key] === this.media[key]),
      'DAILY_IMAGE_SOURCE_CHANGED');
  }
  async bounded(operation) {
    let timer;
    try {
      return await Promise.race([operation(), new Promise((_, reject) => {
        timer = this.win.setTimeout(() => {
          reject(streamFail('DAILY_IMAGE_DOWNLOAD_IDLE_TIMEOUT')); this.controller?.abort();
        }, 10000);
      })]);
    } finally { this.win.clearTimeout(timer); }
  }
  async open() {
    streamRequire(this.state === 'NEW', 'DAILY_IMAGE_DOWNLOAD_ALREADY_ATTEMPTED');
    this.state = 'OPENING'; // A new read requires a separately acknowledged cleanup.
    try {
      this.media = this.inspect();
      streamRequire(this.media.ready, 'DAILY_IMAGE_RESULT_UNVERIFIED');
      this.controller = new this.win.AbortController();
      this.win.addEventListener?.('pagehide', this.pagehide, {once: true});
      const response = await this.bounded(() => this.win.fetch(this.media.source_url, {
        method: 'GET', mode: 'cors', credentials: 'same-origin', redirect: 'error', cache: 'no-store',
        referrerPolicy: 'strict-origin-when-cross-origin', signal: this.controller.signal,
      }));
      this.assertSame();
      streamRequire(![408,425,429].includes(response.status) && response.status<500,'DAILY_IMAGE_NETWORK_WAIT');
      streamRequire(this.state === 'OPENING' && response.status === 200 && !response.redirected
        && ['basic','cors'].includes(response.type) && response.url === this.media.source_url,
      'DAILY_IMAGE_DOWNLOAD_RESPONSE_UNVERIFIED');
      this.mime = response.headers.get('content-type')?.split(';')[0].trim().toLowerCase();
      streamRequire(['image/png','image/jpeg','image/webp','image/gif','image/avif'].includes(this.mime),
        'DAILY_IMAGE_FORMAT_UNSUPPORTED');
      const length = response.headers.get('content-length');
      const encoded = response.headers.get('content-encoding');
      this.declared = null;
      if (length !== null && (!encoded || encoded.toLowerCase() === 'identity')) {
        streamRequire(/^[1-9][0-9]*$/u.test(length) && Number.isSafeInteger(Number(length)),
          'DAILY_IMAGE_LENGTH_INVALID');
        this.declared = Number(length);
      }
      // Require a Fetch byte stream; real content-world capability still needs
      // validation. Never fall back to a whole-file Blob/arrayBuffer read.
      try { this.reader = response.body.getReader({mode: 'byob'}); }
      catch { throw streamFail('DAILY_IMAGE_BYTE_STREAM_UNAVAILABLE'); }
      this.state = 'OPEN';
      return {declared_size: this.declared, mime: this.mime};
    } catch (error) {
      await this.abort();
      throw error.dailyCode ? error : streamFail('DAILY_IMAGE_DOWNLOAD_FAILED');
    }
  }
  async next(offset) {
    streamRequire(this.state === 'OPEN' && !this.reading, 'DAILY_IMAGE_DOWNLOAD_NOT_READY');
    this.reading = true;
    try {
      streamRequire(Number.isSafeInteger(offset) && offset === this.size, 'DAILY_IMAGE_OFFSET_CHANGED');
      this.assertSame();
      if (this.eof) return this.finish();
      const part = await this.bounded(() => this.reader.read(new Uint8Array(this.chunkBytes)));
      this.assertSame();
      streamRequire(this.state === 'OPEN' && typeof part.done === 'boolean', 'DAILY_IMAGE_DOWNLOAD_NOT_READY');
      const bytes = part.value;
      streamRequire(bytes instanceof Uint8Array && bytes.byteLength <= this.chunkBytes,
        'DAILY_IMAGE_CHUNK_INVALID');
      if (part.done && bytes.byteLength === 0) return this.finish();
      streamRequire(bytes.byteLength > 0 && Number.isSafeInteger(this.size + bytes.byteLength)
        && (this.declared === null || this.size + bytes.byteLength <= this.declared),
      'DAILY_IMAGE_LENGTH_INVALID');
      const data = encodeChunk(bytes,value=>this.win.btoa(value));
      this.size += bytes.byteLength;
      // A byte reader may return a final partial view with done=true. Deliver
      // those bytes once; expose EOF only after the caller acknowledges them.
      this.eof = part.done;
      return {done: false, offset, data, size: this.size};
    } catch (error) {
      await this.abort();
      throw error.dailyCode ? error : streamFail('DAILY_IMAGE_DOWNLOAD_FAILED');
    } finally { this.reading = false; }
  }
  finish() {
    streamRequire(this.size > 0 && (this.declared === null || this.size === this.declared),
      'DAILY_IMAGE_DOWNLOAD_INCOMPLETE');
    this.state = 'ENDED'; this.release();
    return {done: true, size: this.size};
  }
  release() {
    try { this.reader?.releaseLock(); } catch {}
    this.reader = null;
    this.win.removeEventListener?.('pagehide', this.pagehide);
  }
  async abort() {
    this.state = 'FAILED';
    this.controller?.abort();
    // A cancelled reader's underlying source may never settle. Cancellation
    // must still return promptly after disconnect or human intervention.
    try {
      const cancelled = this.reader?.cancel();
      if (cancelled) void (async () => { try { await cancelled; } catch {} })();
    } catch {}
    this.release();
  }
}
