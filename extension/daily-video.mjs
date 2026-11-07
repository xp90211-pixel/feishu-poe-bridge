// Observed Omni result layout, 2026-09-20. No generation, arbitrary URL input,
// privileged cross-origin fetch, whole-file buffering, or automatic retries.
import {chunkSize,encodeChunk} from './daily-transfer.mjs';
const fail = code => Object.assign(new Error(code), {dailyCode: code});
const require = (condition, code) => { if (!condition) throw fail(code); };
// A MOV result is eligible only for the new task contract that explicitly
// froze that output format. Old snapshots keep their MP4-only contract.
export function expectedDailyVideoMime(job = null) {
  if (job?.model?.id === 'Seedance-2.5-EL' && job.model.profile === 'seedance-25-el-video-v2') {
    require(['mp4', 'mov'].includes(job.parameters?.format), 'DAILY_VIDEO_FORMAT_UNSUPPORTED');
    return job.parameters.format === 'mov' ? 'video/quicktime' : 'video/mp4';
  }
  return 'video/mp4';
}
const videoSource = value => typeof value === 'string'
  && /^https:\/\/pfst\.cf2\.poecdn\.net\/base\/video\/[A-Za-z0-9_-]{1,256}(?:\?pmaid=[0-9]{1,20})?$/u.test(value);
const classes = (root, prefix) => [...root.querySelectorAll('[class]')].filter(node =>
  [...node.classList].some(name => name.startsWith(prefix)));
// Four fixed locations, bounded counts (2 means 2+) and booleans only. Keep
// them in the existing error receipt: no content, URL or new diagnostic store.
const layoutCode = (position, fields) => 'DAILY_VIDEO_LAYOUT_' + position + '_'
  + Object.entries(fields).map(([key, value]) => key + (typeof value === 'boolean'
    ? Number(value) : Math.min(value, 2))).join('_');

// Observed native player controls, 2026-09-21. isTrusted is not evidence of
// editing a task: play/seek events are trusted too. Only an already verified
// result's video and these exact controls are exempt, never the whole answer.
export function isBoundVideoPlayback(event, media) {
  const target = event.target, player = media?.player;
  if (!media?.ready || !target?.isConnected || !player?.isConnected
    || target.closest('textarea,[contenteditable="true"],select')
    || (target.tagName === 'INPUT' && target.type !== 'range')) return false;
  // Poe also renders its central Play overlay as a sibling of the player.
  // Bind the one observed button to this same attachment; the download and
  // message action buttons outside it are not playback controls.
  const attachment = player.closest('[class*="Attachments_videoAttachment__"]');
  const centers = attachment ? classes(attachment, 'VideoPlayer_centerPlayButton__') : [];
  const center = target.closest('button');
  const centerPlay = centers.length === 1 && centers[0] === center && center.tagName === 'BUTTON'
    && !center.disabled && center.getAttribute('aria-disabled') !== 'true'
    && center.textContent.trim() === '' && !center.hasAttribute('form');
  if (!player.contains(target) && !centerPlay) return false;
  const control = target.closest('button[role="button"].vds-button,[role="slider"].vds-slider');
  const slider = control?.getAttribute('role') === 'slider'
    && ['Seek','Volume'].includes(control.getAttribute('aria-label'));
  const button = control?.tagName === 'BUTTON' && !control.disabled
    && ['Play','Pause','Mute','Unmute'].includes(control.getAttribute('aria-label'));
  const video = target.tagName === 'VIDEO' && player.querySelectorAll('video').length === 1;
  if (!(centerPlay || video || control && player.contains(control) && (slider || button))) return false;
  if (event.type === 'pointerdown') return event.button === 0;
  if (event.type === 'keydown') return !event.ctrlKey && !event.altKey && !event.metaKey
    && [' ','Enter','ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home','End'].includes(event.key);
  return slider && ['input','change'].includes(event.type);
}

export function inspectDailyVideoResult(row, visible, job = null) {
  const mime = expectedDailyVideoMime(job);
  require(row?.isConnected && /^message-[1-9][0-9]{0,23}$/u.test(row.id)
    && classes(row, 'Message_leftSideMessageBubble__').length === 1,
  'DAILY_VIDEO_RESULT_UNVERIFIED');
  if (row.getAttribute('data-complete') !== 'true') return {ready: false};
  const attachments = classes(row, 'Attachments_videoAttachment__');
  const players = [...row.querySelectorAll('[data-media-player]')];
  const videos = [...row.querySelectorAll('video')];
  if (!attachments.length && !players.length && !videos.length) {
    // The same completed answer first renders a FileInfo video preview before
    // mounting its lazy player. Only wait for this observed single preview;
    // never follow its link or treat a generic file card as a video result.
    const groups = classes(row, 'Attachments_attachments__');
    const files = classes(row, 'FileInfo_fileInfo__');
    const contained = groups.length === 1 && files.length === 1 && groups[0].contains(files[0]);
    const type = files.length === 1 && files[0].tagName === 'A'
      && [...files[0].classList].some(name => name.startsWith('Attachments_attachment__'));
    const shown = contained && visible(groups[0]) && visible(files[0]);
    const url = files.length === 1 && videoSource(files[0].getAttribute('href'));
    require(contained && type && shown && url, layoutCode('PREVIEW',
      {G: groups.length, F: files.length, C: contained, T: type, V: shown, U: url}));
    // Compatibility candidate: some MOV codecs cannot mount a Chrome player.
    // Use only the bound completed answer's unique original video file link;
    // HEAD/download must still prove video/quicktime before any delivery.
    // No dimensions are invented when the original cannot be decoded.
    if (mime === 'video/quicktime') {
      require(!row.querySelector('audio,video,source,iframe')
        && groups[0].querySelectorAll('a').length === 1, 'DAILY_VIDEO_RESULT_UNVERIFIED');
      return {ready: true, player: null, source: files[0].getAttribute('href'),
        mime, width: null, height: null, duration: null};
    }
    return {ready: false, loading_stage: 'file_preview'};
  }
  const contained = attachments.length === 1 && players.length === 1 && videos.length === 1
    && attachments[0].contains(players[0]) && players[0].contains(videos[0]);
  const shown = attachments.length === 1 && visible(attachments[0]);
  const role = players.length === 1 && players[0].getAttribute('role') === 'region'
    && players[0].getAttribute('aria-label') === 'Video Player';
  // Observed mount transition: the single lazy player/provider exists before
  // its native <video>. Wait only for this exact bounded shape, not arbitrary
  // missing media. Return the same player for the existing one-time reveal.
  let mounting = false;
  if (attachments.length === 1 && players.length === 1 && !videos.length && shown && role) {
    const attachment = attachments[0], player = players[0];
    const containers = classes(attachment, 'VideoPlayer_videoContainer__');
    const providers = [...row.querySelectorAll('[data-media-provider]')];
    const canvases = classes(attachment, 'VideoPlayer_placeHolder__');
    const type = (node, prefix) => [...node.classList].some(name => name.startsWith(prefix));
    mounting = containers.length === 1 && providers.length === 1 && canvases.length === 1
      && attachment.contains(player) && containers[0].contains(player)
      && player.contains(providers[0]) && containers[0].contains(canvases[0]) && !player.contains(canvases[0])
      && player.tagName === 'DIV' && providers[0].tagName === 'DIV' && canvases[0].tagName === 'CANVAS'
      && type(player, 'VideoPlayer_mediaPlayerWithPlaceHolder__') && type(player, 'Attachments_attachment__')
      && type(providers[0], 'VideoPlayer_video__') && type(providers[0], 'Attachments_attachment__')
      && player.getAttribute('aria-busy') === 'true' && player.getAttribute('data-load') === 'visible'
      && !player.hasAttribute('data-can-play') && !player.hasAttribute('src') && !providers[0].hasAttribute('src')
      && !row.querySelector('source,audio,iframe') && !classes(row, 'FileInfo_fileInfo__').length
      && visible(player, null, player) && visible(providers[0], null, player) && visible(canvases[0]);
  }
  require((contained || mounting) && shown && role, layoutCode('PLAYER',
    {A: attachments.length, P: players.length, V: videos.length, C: contained, S: shown, R: role}));
  const downloads = classes(attachments[0], 'VideoPlayer_downloadVideoButton__');
  require(downloads.length <= 1, layoutCode('BUTTONS', {N: downloads.length}));
  if (mounting) return {ready: false, player: players[0], loading_stage: 'player_mounting'};
  const player = players[0], video = videos[0], sources = [...video.querySelectorAll('source')];
  require(sources.length <= 1 && !video.getAttribute('src') && (mime === 'video/quicktime' || !video.error),
    'DAILY_VIDEO_MEDIA_UNVERIFIED');
  let source = null;
  if (sources.length) {
    require(sources[0].getAttribute('type') === mime, 'DAILY_VIDEO_FORMAT_UNSUPPORTED');
    source = sources[0].getAttribute('src');
    // Even a loading placeholder cannot introduce an unrelated source.
    require(videoSource(source)
      && (!(video.currentSrc || video.readyState >= 2) || video.currentSrc === source),
    'DAILY_VIDEO_SOURCE_UNVERIFIED');
  }
  if (mime === 'video/quicktime' && sources.length && visible(player)) {
    require(downloads.length === 1 && downloads[0].tagName === 'BUTTON'
      && !downloads[0].disabled && downloads[0].getAttribute('aria-disabled') !== 'true'
      && downloads[0].getAttribute('data-downloading') === 'false', 'DAILY_VIDEO_DOWNLOAD_UNAVAILABLE');
    // The original MOV download does not depend on local codec support. Keep
    // optional decode metadata absent across lazy-player transitions so its
    // late availability cannot invalidate a transfer of this same file.
    return {ready: true, player, source, mime, width: null, height: null, duration: null};
  }
  if (!visible(player)) {
    // Observed lazy transition: own opacity=0 with no source/busy=true,
    // then a valid loaded source/can-play while this placeholder class stays
    // transparent for one render. A revisited element can retain readyState.
    // Ignore ONLY the exact placeholder's own opacity during bounded waiting;
    // hidden/inert/other invisible ancestors and all ready downloads stay strict.
    const loading = player.getAttribute('aria-busy') === 'true' && !player.hasAttribute('data-can-play');
    const loaded = sources.length === 1 && player.getAttribute('aria-busy') === 'false'
      && player.hasAttribute('data-can-play') && video.readyState >= 2;
    const type = [...player.classList].some(name => name.startsWith('VideoPlayer_mediaPlayerWithPlaceHolder__'));
    const shown = visible(player, null, player);
    require(type && (loading || loaded) && shown, layoutCode('PLACEHOLDER',
      {T: type, L: loading, C: loaded, V: shown}));
    return {ready: false, player, loading_stage: loading && !sources.length ? 'placeholder' : 'media_loading'};
  }
  if (!sources.length || player.getAttribute('aria-busy') !== 'false'
    || !player.hasAttribute('data-can-play') || video.readyState < 2) return {ready: false, player, loading_stage: 'media_loading'};
  // This is the media URL observed in this result's DOM, not a digest supplied
  // by a task. No permission is added for the CDN; normal page CORS applies.
  require(video.currentSrc === source, 'DAILY_VIDEO_SOURCE_UNVERIFIED');
  require(downloads.length === 1 && downloads[0].tagName === 'BUTTON'
    && !downloads[0].disabled && downloads[0].getAttribute('aria-disabled') !== 'true'
    && downloads[0].getAttribute('data-downloading') === 'false', 'DAILY_VIDEO_DOWNLOAD_UNAVAILABLE');
  require(Number.isFinite(video.duration) && video.duration > 0
    && Number.isSafeInteger(video.videoWidth) && video.videoWidth > 0
    && Number.isSafeInteger(video.videoHeight) && video.videoHeight > 0,
  'DAILY_VIDEO_METADATA_UNVERIFIED');
  return {ready: true, player, source, mime, width: video.videoWidth,
    height: video.videoHeight, duration: video.duration};
}

// A link is offered only after this exact DOM media passes an anonymous HEAD.
// No response body, cookies, redirects or arbitrary URL supplied by a task.
export async function inspectDailyVideoLink({inspect, window: win = globalThis}) {
  const media = inspect();
  require(media.ready && ['video/mp4','video/quicktime'].includes(media.mime), 'DAILY_VIDEO_RESULT_UNVERIFIED');
  const controller = new win.AbortController();
  let timer, response;
  try {
    response = await Promise.race([
      win.fetch(media.source, {method:'HEAD', mode:'cors', credentials:'omit', redirect:'error',
        cache:'no-store', referrerPolicy:'no-referrer', signal:controller.signal}),
      new Promise((_, reject) => { timer = win.setTimeout(() => {
        controller.abort(); reject(fail('DAILY_VIDEO_LINK_UNAVAILABLE'));
      }, 8000); }),
    ]);
  } catch {
    // Availability failure may use the original-file path, but a changed
    // document/source below is an intervention and may never do so.
    response = null;
  } finally { win.clearTimeout(timer); }
  const actual = inspect();
  require(actual.ready && ['source','mime','width','height','duration'].every(k=>actual[k]===media[k]),
    'DAILY_VIDEO_SOURCE_CHANGED');
  const available = response?.status === 200 && !response.redirected
    && ['basic','cors'].includes(response.type) && response.url === media.source
    && response.headers.get('content-type')?.split(';')[0].trim().toLowerCase() === media.mime;
  return available ? {available:true, url:media.source, checked_at_ms:Date.now()}
    : {available:false};
}

export class DailyVideoDownload {
  constructor({inspect, window: win = globalThis, chunkBytes}) {
    this.chunkBytes = chunkSize(chunkBytes);
    this.inspect = inspect; this.win = win; this.state = 'NEW'; this.size = 0;
    this.reader = null; this.controller = null; this.reading = false;
    this.pagehide = () => { void this.abort(); };
  }
  assertSame() {
    const actual = this.inspect();
    require(actual.ready && ['source','mime','width','height','duration'].every(key => actual[key] === this.media[key]),
      'DAILY_VIDEO_SOURCE_CHANGED');
  }
  async bounded(operation) {
    let timer;
    try {
      return await Promise.race([operation(), new Promise((_, reject) => {
        timer = this.win.setTimeout(() => {
          reject(fail('DAILY_VIDEO_DOWNLOAD_IDLE_TIMEOUT')); this.controller?.abort();
        }, 10000);
      })]);
    } finally { this.win.clearTimeout(timer); }
  }
  async open() {
    require(this.state === 'NEW', 'DAILY_VIDEO_DOWNLOAD_ALREADY_ATTEMPTED');
    this.state = 'OPENING'; // A failed fetch may never be restarted on this task.
    try {
      this.media = this.inspect();
      require(this.media.ready && ['video/mp4','video/quicktime'].includes(this.media.mime), 'DAILY_VIDEO_RESULT_UNVERIFIED');
      this.controller = new this.win.AbortController();
      this.win.addEventListener?.('pagehide', this.pagehide, {once: true});
      const response = await this.bounded(() => this.win.fetch(this.media.source, {
        method: 'GET', mode: 'cors', credentials: 'omit', redirect: 'error', cache: 'no-store',
        referrerPolicy: 'no-referrer', signal: this.controller.signal,
      }));
      this.assertSame();
      require(this.state === 'OPENING' && response.status === 200 && !response.redirected
        && ['basic','cors'].includes(response.type) && response.url === this.media.source,
      'DAILY_VIDEO_DOWNLOAD_RESPONSE_UNVERIFIED');
      require(response.headers.get('content-type')?.split(';')[0].trim().toLowerCase() === this.media.mime,
        'DAILY_VIDEO_FORMAT_UNSUPPORTED');
      const length = response.headers.get('content-length');
      const encoded = response.headers.get('content-encoding');
      this.declared = null;
      if (length !== null && (!encoded || encoded.toLowerCase() === 'identity')) {
        require(/^[1-9][0-9]*$/u.test(length) && Number.isSafeInteger(Number(length)),
          'DAILY_VIDEO_LENGTH_INVALID');
        this.declared = Number(length);
      }
      // Require a Fetch byte stream; real content-world capability still needs
      // validation. Never fall back to a whole-file Blob/arrayBuffer read.
      try { this.reader = response.body.getReader({mode: 'byob'}); }
      catch { throw fail('DAILY_VIDEO_BYTE_STREAM_UNAVAILABLE'); }
      this.state = 'OPEN';
      return {declared_size: this.declared};
    } catch (error) {
      await this.abort();
      throw error.dailyCode ? error : fail('DAILY_VIDEO_DOWNLOAD_FAILED');
    }
  }
  async next(offset) {
    require(this.state === 'OPEN' && !this.reading, 'DAILY_VIDEO_DOWNLOAD_NOT_READY');
    this.reading = true;
    try {
      require(Number.isSafeInteger(offset) && offset === this.size, 'DAILY_VIDEO_OFFSET_CHANGED');
      this.assertSame();
      if (this.eof) return this.finish();
      const part = await this.bounded(() => this.reader.read(new Uint8Array(this.chunkBytes)));
      this.assertSame();
      require(this.state === 'OPEN' && typeof part.done === 'boolean', 'DAILY_VIDEO_DOWNLOAD_NOT_READY');
      const bytes = part.value;
      require(bytes instanceof Uint8Array && bytes.byteLength <= this.chunkBytes,
        'DAILY_VIDEO_CHUNK_INVALID');
      if (part.done && bytes.byteLength === 0) return this.finish();
      require(bytes.byteLength > 0 && Number.isSafeInteger(this.size + bytes.byteLength)
        && (this.declared === null || this.size + bytes.byteLength <= this.declared),
      'DAILY_VIDEO_LENGTH_INVALID');
      const data = encodeChunk(bytes,value=>this.win.btoa(value));
      this.size += bytes.byteLength;
      // A byte reader may return a final partial view with done=true. Deliver
      // those bytes once; expose EOF only after the caller acknowledges them.
      this.eof = part.done;
      return {done: false, offset, data, size: this.size};
    } catch (error) {
      await this.abort();
      throw error.dailyCode ? error : fail('DAILY_VIDEO_DOWNLOAD_FAILED');
    } finally { this.reading = false; }
  }
  finish() {
    require(this.size > 0 && (this.declared === null || this.size === this.declared),
      'DAILY_VIDEO_DOWNLOAD_INCOMPLETE');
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
