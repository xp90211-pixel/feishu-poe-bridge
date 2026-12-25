// Ordinary daily path. Selectors are reused from the historical Poe adapters;
// this module and fixtures do not establish current upstream compatibility.
// Instantiate in the selected document's ISOLATED world. The Host owns the
// persistent task/intent/outbox and must record intent BEFORE submit().
import {inspectDailyVideoResult, inspectDailyVideoLink, DailyVideoDownload, isBoundVideoPlayback} from './daily-video.mjs';
import {inspectDailyImages,DailyImageDownload,inspectDailyImageLink} from './daily-image.mjs';
import {seedanceDraftId} from './daily-seedance-draft.mjs';
export function createDailyPageAdapter({document: doc = globalThis.document,
  window: win = globalThis, location: loc = globalThis.location} = {}) {
  const CHAT = /^https:\/\/poe\.com\/chat\/[A-Za-z0-9]{8,64}$/u;
  const MID = /^message-[1-9][0-9]{0,23}$/u;
  // Exact control sets observed on the real Nano pages. Model-owned parameter
  // names remain separate. Never infer the UI language from html.lang.
  const uiLabels = [
    {locale:'en',input:'Message',send:'Send message',additional:'Additional input',newChat:'New chat',copy:'Copy message',follow:'Follow up',sidebar:'Toggle sidebar',unread:count=>`${count} unseen chats`},
    {locale:'zh-CN',input:'信息',send:'发送信息',additional:'额外输入',newChat:'新建聊天',copy:'复制信息',follow:'跟进',sidebar:'切换侧边栏',unread:count=>`${count}个未读聊天`},
  ];
  const EMAIL = /(?<![A-Za-z0-9.!#$%&'*+/=?^_`{|}~@-])[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,63}(?![A-Za-z0-9_@-])/gu;
  // Fixed contracts observed on the exact Poe pages, 2026-09-20.
  // The versioned profiles never reinterpret old parameterless candidates.
  const profiles = {
    nano: {id: 'GPT-5.4-Nano', specs: [
      ['web_search', 'Web Search', 'Enable Web Search', null],
      ['verbosity', 'Verbosity', 'Verbosity', ['low', 'medium', 'high']],
      ['reasoning_effort', 'Reasoning', 'Reasoning Effort', ['none', 'low', 'medium', 'high', 'xhigh']]]},
    'claude-fable-v1': {id: 'Claude-Fable-5.1', specs: [
      ['web_search', 'Generation', 'Web Search', null],
      ['reasoning_effort', 'Generation', 'Effort', ['low', 'medium', 'high', 'xhigh', 'max']],
      ['show_reasoning', 'Generation', 'Show reasoning', null]]},
    'claude-fable-52-v1': {id: 'Claude-Fable-5.2', specs: [
      ['web_search', 'Generation', 'Web Search', null],
      ['reasoning_effort', 'Generation', 'Effort', ['low', 'medium', 'high', 'xhigh', 'max']],
      ['show_reasoning', 'Generation', 'Show reasoning', null]]},
    'gemini-flash-v1': {id: 'Gemini-3.8-Flash', specs: [
      ['web_search', 'Web Search', 'Enable Web Search', null],
      ['thinking_level', 'Thinking Level', 'Thinking Level', ['low', 'medium', 'high']]]},
    'grok-v1': {id: 'Grok-4.6', specs: [
      ['web_search', 'Model controls', 'Web Search', null],
      ['reasoning_effort', 'Model controls', 'Reasoning Effort', ['low', 'medium', 'high', 'xhigh']]]},
    'muse-v1': {id: 'muse-spark-1-1', specs: [
      ['web_search', 'Generation', 'Web Search', null],
      ['reasoning_effort', 'Generation', 'Reasoning Effort', ['low', 'medium', 'high']]]},
    'grok-47-v1': {id: 'Grok-4.7', specs: [
      ['web_search', 'Model controls', 'Web Search', null],
      ['reasoning_effort', 'Model controls', 'Reasoning Effort', ['low', 'medium', 'high', 'xhigh']]]},
    'astra-v1': {id: 'GPT-6-Astra', specs: [
      ['web_search', 'Generation', 'Web Search', null],
      ['reasoning_effort', 'Generation', 'Reasoning effort', ['low', 'medium', 'high', 'xhigh', 'max']]]},
    'claude-opus-v1': {id: 'Claude-Opus-5.5', specs: [
      ['web_search', 'Generation', 'Web Search', null],
      ['reasoning_effort', 'Generation', 'Effort', ['low', 'medium', 'high', 'xhigh', 'max']],
      ['show_reasoning', 'Generation', 'Show reasoning', null]]},
    'gemini-neon-v1': {id: 'Gemini-4-Neon', specs: [
      ['web_search', 'Web Search', 'Enable Web Search', null],
      ['thinking_level', 'Thinking Level', 'Thinking Level', ['low', 'medium', 'high', 'xhigh']]]},
    'gemini-carbon-v1': {id: 'Gemini-4-Carbon', specs: [
      ['web_search', 'Web Search', 'Enable Web Search', null],
      ['thinking_level', 'Thinking Level', 'Thinking Level', ['low', 'medium', 'high']]]},
    'gemini-argon-v1': {id: 'Gemini-4-Argon', specs: [
      ['web_search', 'Web Search', 'Enable Web Search', null],
      ['thinking_level', 'Thinking Level', 'Thinking Level', ['low', 'medium', 'high']]]},
    'muse-wonder-v1': {id: 'Muse-Wonder-1.0', specs: [
      ['reasoning_effort', 'Reasoning', 'Reasoning effort', ['minimal', 'low', 'medium', 'high', 'xhigh']]]},
    'claude-sonnet-v1': {id: 'Claude-Sonnet-5.5', specs: [
      ['web_search', 'Generation', 'Web Search', null],
      ['reasoning_effort', 'Generation', 'Effort', ['low', 'medium', 'high', 'xhigh', 'max']],
      ['show_reasoning', 'Generation', 'Show reasoning', null]]},
    'sunburst-image-v1': {id: 'GPT-Image-2.5-Sunburst', specs: [
      ['aspect_ratio', 'Generation', 'Aspect Ratio', ['auto', '1024x1024', '1536x1024', '1024x1536']],
      ['quality', 'Generation', 'Quality', ['auto', 'low', 'medium', 'high', 'xhigh', 'max']]]},
    // Exact logged-in 2.6 controls observed 2026-11-06; 2.5 stays frozen.
    'sunburst-26-image-v1': {id: 'GPT-Image-2.6-Sunburst', specs: [
      ['aspect_ratio', 'Generation', 'Aspect Ratio', ['auto', '1024x1024', '1536x1024', '1024x1536']],
      ['quality', 'Generation', 'Quality', ['auto', 'low', 'medium', 'high', 'xhigh', 'max']],
      ['complexity', 'Generation', 'Complexity', ['low', 'medium', 'high']]]},
    'omni-video-v1': {id: 'Gemini-Omni-1.1-Flash', specs: [
      ['task', 'Generation', 'Task', ['Auto']],
      ['resolution', 'Generation', 'Resolution', ['360p', '720p', '1080p', '4K']],
      ['aspect_ratio', 'Generation', 'Aspect ratio', ['16:9', '9:16']]]},
    'omni-video-v2': {id: 'Gemini-Omni-1.1-Flash', specs: [
      ['task', 'Generation', 'Task', ['Auto', 'Use references']],
      ['resolution', 'Generation', 'Resolution', ['360p', '720p', '1080p', '4K']],
      ['aspect_ratio', 'Generation', 'Aspect ratio', ['16:9', '9:16']]]},
    'omni-12-video-v1': {id: 'Gemini-Omni-1.2-Flash', specs: [
      ['task', 'Generation', 'Task', ['Auto', 'Use references']],
      ['resolution', 'Generation', 'Resolution', ['360p', '720p', '1080p', '4K']],
      ['aspect_ratio', 'Generation', 'Aspect ratio', ['16:9', '9:16']]]},
    'seedance-25-el-video-v1': {id: 'Seedance-2.5-EL', specs: [
      ['task', 'Video Settings', 'Mode', ['Auto', 'Text-to-Video', 'First Frame', 'First + Last Frame', 'Multimodal Reference']],
      ['resolution', 'Video Settings', 'Resolution', ['480p', '720p', '1080p']],
      ['aspect_ratio', 'Video Settings', 'Aspect Ratio', ['21:9', '16:9', '4:3', '1:1', '3:4', '9:16']],
      ['duration', 'Video Settings', 'Duration (seconds)', Array.from({length:27}, (_,i)=>String(i+4))],
      ['generate_audio', 'Video Settings', 'Generate Audio', null]]},
  };
  profiles['omni-12-video-v2'] = {id:'Gemini-Omni-1.2-Flash',specs:profiles['omni-12-video-v1'].specs.map(spec=>
    spec[0]==='task'?[...spec.slice(0,3),['Auto','Use references','First and last frame (2 images)','Extend scene']]:spec)};
  profiles['seedance-25-el-video-v2'] = {id:'Seedance-2.5-EL',specs:[
    ...profiles['seedance-25-el-video-v1'].specs.map(spec=>spec[0]==='aspect_ratio'?[...spec.slice(0,3),['auto',...spec[3]]]:spec),
    ['draft','Video Settings','Draft Mode',['off','draft','final']],
    ['custom','Video Settings','Custom Duration',null],
    ['format','Video Settings','Output Format',['mp4','mov']],
    ['seed','Video Settings','Seed','integer-text'],
    ['negative','Video Settings','Negative Prompt (advisory)','text']]};
  const isSeedance = job => ['seedance-25-el-video-v1','seedance-25-el-video-v2'].includes(job.model.profile);
  const isVideo = job => ['omni-video-v1', 'omni-video-v2', 'omni-12-video-v1','omni-12-video-v2', 'seedance-25-el-video-v1','seedance-25-el-video-v2'].includes(job.model.profile);
  const isImage = job => ['sunburst-image-v1', 'sunburst-26-image-v1'].includes(job.model.profile);
  const fail = code => { throw Object.assign(new Error(code), {dailyCode: code}); };
  const require = (condition, code) => { if (!condition) fail(code); };
  const list = (root, selector) => Array.from(root.querySelectorAll(selector));
  const has = (node, prefix) => Array.from(node?.classList ?? []).some(name => name.startsWith(prefix));
  const closestClass = (node, prefix) => {
    for (let parent = node; parent; parent = parent.parentElement) if (has(parent, prefix)) return parent;
    return null;
  };
  const classes = (root, prefix) => list(root, '[class]').filter(node => has(node, prefix));
  const visible = (node, readableBackground = null, animatedRoot = null) => {
    if (!node?.isConnected) return false;
    for (let parent = node; parent; parent = parent.parentElement) {
      const style = win.getComputedStyle(parent);
      if (parent.hidden || parent.hasAttribute('inert')
        || (parent.getAttribute('aria-hidden') === 'true' && parent !== readableBackground)
        || style.display === 'none' || ['hidden', 'collapse'].includes(style.visibility)
        || style.contentVisibility === 'hidden' || (style.opacity === '0' && parent !== animatedRoot)) return false;
    }
    return true;
  };
  const disabled = node => node.disabled || node.hasAttribute('disabled')
    || node.getAttribute('aria-disabled') === 'true' || node.closest('fieldset[disabled]');
  const display = value => value.replace(/[\s\u00a0]+/gu, ' ').trim();
  const plain = value => value && typeof value === 'object' && !Array.isArray(value);
  const text = (value, limit) => typeof value === 'string' && value.trim()
    && Array.from(value).length <= limit && !/[\u0000-\u0008\u000b-\u001f]/u.test(value);
  const normalizedMime = value => /[^\x20-\x7e]/u.test(value) ? '' : value.toLowerCase();
  let active = null, ownAction = 0;
  const inspectedResults = new Set();
  const revealedResults = new Set();
  let inspectionBusy = false;
  let resultCheck = null;
  const recheckIntervention = event => { if (event.isTrusted && resultCheck) resultCheck.intervened = true; };
  const intervention = event => {
    if (!active || !event.isTrusted || ownAction) return;
    if (!active.intervened && active.phase === 'COMPLETE' && isVideo(active.job)) {
      try { if (isBoundVideoPlayback(event, checkedVideo(active))) return; } catch {}
    }
    active.intervened = true;
  };
  const events = ['pointerdown', 'keydown', 'input', 'change'];
  const own = callback => { ownAction++; try { return callback(); } finally { ownAction--; } };
  const same = (left, right) => JSON.stringify(left) === JSON.stringify(right);
  const sameImage=(a,b)=>plain(a)&&plain(b)&&Object.keys(a).length===3&&Object.keys(b).length===3
    && ['source_url','width','height'].every(k=>a[k]===b[k]);

  function jobCopy(job) {
    require(plain(job) && text(job.task_id, 256) && text(job.session_id, 256)
      && text(job.question, 20000) && plain(job.model) && /^[A-Za-z0-9_.-]{1,100}$/u.test(job.model.id)
      && job.model.url === `https://poe.com/${job.model.id}`
      && (job.model.profile === 'candidate' || Object.hasOwn(profiles, job.model.profile))
      && plain(job.parameters) && plain(job.model.parameters), 'DAILY_PAGE_JOB_INVALID');
    // Mirror the intake guard before any parameters, file selection or click.
    // Do not silently rewrite user text or let @bot bypass the frozen model.
    require(!/@[A-Za-z0-9_.-]/u.test(job.question.replace(EMAIL, ' ')), 'DAILY_PAGE_BOT_MENTION_UNSUPPORTED');
    const label = job.model.label ?? (job.model.id === 'muse-spark-1-1' ? 'Muse-Spark-1.1' : job.model.id);
    require(text(label, 256), 'DAILY_PAGE_JOB_INVALID');
    const keys = Object.keys(job.parameters).sort();
    require(!['Gemini-Omni-1.1-Flash', 'Gemini-Omni-1.2-Flash', 'Seedance-2.5-EL'].includes(job.model.id) || isVideo(job),
      'DAILY_PAGE_PARAMETERS_UNVERIFIED');
    require(!['GPT-Image-2.5-Sunburst', 'GPT-Image-2.6-Sunburst'].includes(job.model.id) || isImage(job),
      'DAILY_PAGE_PARAMETERS_UNVERIFIED');
    if (job.model.profile !== 'candidate') {
      const profile = profiles[job.model.profile];
      require(job.model.id === profile.id && same(keys, profile.specs.map(spec => spec[0]).sort())
        && same(keys, Object.keys(job.model.parameters).sort()), 'DAILY_PAGE_PARAMETERS_UNVERIFIED');
      for (const [key, , , options] of profile.specs) {
        const supported = options ?? [false, true], declared = job.model.parameters[key];
        if (options === 'text' || options === 'integer-text') {
          const expected = options === 'integer-text' ? ['default','format','type'] : ['default','type'];
          require(plain(declared) && same(Object.keys(declared).sort(),expected) && declared.type==='text'
            && declared.default==='' && (options!=='integer-text'||declared.format==='integer')
            && typeof job.parameters[key]==='string'
            && !/[\u0000-\u0008\u000b-\u001f]/u.test(job.parameters[key])
            && (options!=='integer-text'||/^(?:-?[0-9]+)?$/u.test(job.parameters[key])),
          'DAILY_PAGE_PARAMETERS_UNVERIFIED');
          continue;
        }
        require(plain(declared) && Array.isArray(declared.options) && declared.options.length > 0
          && declared.options.every(option => supported.includes(option))
          && declared.options.includes(declared.default) && declared.options.includes(job.parameters[key]),
        'DAILY_PAGE_PARAMETERS_UNVERIFIED');
      }
    } else require(keys.length === 0 && Object.keys(job.model.parameters).length === 0,
      'DAILY_PAGE_PARAMETERS_UNVERIFIED');
    const first = job.last_question_id == null && job.last_answer_id == null;
    require(first ? job.target_url === job.model.url
      : MID.test(job.last_question_id) && MID.test(job.last_answer_id)
        && job.last_question_id !== job.last_answer_id && CHAT.test(job.target_url), 'DAILY_PAGE_TARGET_INVALID');
    require(Array.isArray(job.files) && job.files.length <= 5, 'DAILY_PAGE_FILES_INVALID');
    require(!isVideo(job) || job.parameters.task !== 'Use references' || job.files.length > 0,
      'DAILY_VIDEO_REFERENCE_REQUIRED');
    if (job.model.profile==='omni-12-video-v2') {
      require(!['First and last frame (2 images)','Extend scene'].includes(job.parameters.task)||job.files.length>0,
        'DAILY_VIDEO_REFERENCE_REQUIRED');
      require(job.parameters.task!=='First and last frame (2 images)'||job.files.length<=2,'DAILY_VIDEO_FIRST_LAST_COUNT');
    }
    const finishing = job.model.profile==='seedance-25-el-video-v2' && job.parameters.draft==='final';
    const draftContext=job.seedance_context??job.seedance_draft;
    require(job.seedance_context==null || (finishing && plain(draftContext)
      && same(Object.keys(draftContext).sort(),['answer_id','question_id','task_id'])
      && /^[0-9a-f]{32}$/u.test(draftContext.task_id) && draftContext.task_id!==job.task_id),
    'DAILY_VIDEO_DRAFT_SOURCE_UNVERIFIED');
    if (job.model.profile==='seedance-25-el-video-v2') {
      require(job.parameters.draft!=='draft'||job.parameters.resolution==='480p','DAILY_VIDEO_DRAFT_RESOLUTION_REQUIRED');
      require(!finishing || (!first && job.parameters.resolution==='1080p' && job.files.length===0
        && plain(job.seedance_draft) && same(Object.keys(job.seedance_draft).sort(),['answer_id','draft_id','question_id','source_task_id'])
        && /^[0-9a-f]{32}$/u.test(job.seedance_draft.source_task_id)
        && /^[A-Za-z0-9_-]{1,128}$/u.test(job.seedance_draft.draft_id)
        && MID.test(job.seedance_draft.question_id) && MID.test(job.seedance_draft.answer_id)
        && job.seedance_draft.question_id!==job.seedance_draft.answer_id
        && draftContext.question_id===job.last_question_id && draftContext.answer_id===job.last_answer_id),
      'DAILY_VIDEO_DRAFT_SOURCE_UNVERIFIED');
    }
    require(finishing || job.seedance_draft==null,'DAILY_VIDEO_DRAFT_SOURCE_UNVERIFIED');
    if (isSeedance(job) && !finishing) {
      const mode = job.parameters.task, count = job.files.length;
      require(mode !== 'Text-to-Video' || count === 0, 'DAILY_VIDEO_TEXT_MODE_HAS_FILES');
      require(!['First Frame','First + Last Frame','Multimodal Reference'].includes(mode) || count > 0,
        'DAILY_VIDEO_REFERENCE_REQUIRED');
      require(mode !== 'First Frame' || count === 1, 'DAILY_VIDEO_FIRST_FRAME_COUNT');
      require(mode !== 'First + Last Frame' || count === 2, 'DAILY_VIDEO_FIRST_LAST_COUNT');
    }
    const ids = new Set();
    const files = job.files.map(file => {
      require(plain(file) && typeof file.file_id === 'string' && /^[0-9a-f]{32}$/u.test(file.file_id)
        && !ids.has(file.file_id) && typeof file.name === 'string' && file.name.length > 0
        && typeof file.mime === 'string' && Number.isSafeInteger(file.actual_size)
        && file.actual_size >= 0 && file.actual_size <= 30_000_000 && file.complete === true
        && (file.declared_size === null || file.declared_size === file.actual_size), 'DAILY_PAGE_FILES_INVALID');
      ids.add(file.file_id);
      return {file_id: file.file_id, name: file.name, mime: file.mime,
        actual_size: file.actual_size, declared_size: file.declared_size, complete: true};
    });
    return {task_id: job.task_id, session_id: job.session_id,
      model: {id: job.model.id, url: job.model.url, profile: job.model.profile, label,
        parameters: Object.fromEntries(Object.keys(job.model.parameters).sort().map(key => [key, job.model.parameters[key]]))},
      target_url: job.target_url, last_question_id: first ? null : job.last_question_id,
      last_answer_id: first ? null : job.last_answer_id, question: job.question,
      parameters: Object.fromEntries(keys.map(key => [key, job.parameters[key]])), files,
      ...(finishing?{seedance_draft:{...job.seedance_draft}}:{}),
      ...(job.seedance_context?{seedance_context:{...job.seedance_context}}:{})};
  }
  function owned(job, {cancelling = false} = {}) {
    const copy = jobCopy(job);
    require(active && active.signature === JSON.stringify(copy), 'DAILY_PAGE_TASK_CHANGED');
    require(cancelling || !active.intervened, 'DAILY_PAGE_USER_INTERVENTION');
    return active;
  }
  function nativeFiles(input) {
    if (!input) return [];
    const getter = Object.getOwnPropertyDescriptor(win.HTMLInputElement.prototype, 'files')?.get;
    require(getter, 'DAILY_PAGE_FILE_API_UNAVAILABLE');
    return Array.from(getter.call(input));
  }
  function metadata(files) {
    const name = Object.getOwnPropertyDescriptor(win.File.prototype, 'name')?.get;
    const size = Object.getOwnPropertyDescriptor(win.Blob.prototype, 'size')?.get;
    const type = Object.getOwnPropertyDescriptor(win.Blob.prototype, 'type')?.get;
    require(name && size && type, 'DAILY_PAGE_FILE_API_UNAVAILABLE');
    return files.map(file => {
      require(file instanceof win.File, 'DAILY_PAGE_FILE_REALM_INVALID');
      return {name: name.call(file), size: size.call(file), type: type.call(file)};
    });
  }
  function expectedMetadata(job) {
    return job.files.map(file => ({name: file.name, size: file.actual_size, type: normalizedMime(file.mime)}));
  }
  function subset(items, expected, key = value => JSON.stringify(value)) {
    const remaining = expected.map(key);
    for (const item of items) {
      const index = remaining.indexOf(key(item));
      if (index < 0) return false;
      remaining.splice(index, 1);
    }
    return true;
  }
  function panelLike(panel) {
    return (panel.matches('[role="dialog"][data-pdl-popover-overlay]') || drawerLike(panel))
      && ['initial', 'open', 'close'].includes(panel.getAttribute('data-status'))
      && classes(panel, 'ChatMessageCustomUIButton_customUITopLevelContainer__').length === 1;
  }
  function drawerLike(panel) {
    if (!panel?.matches('[role="dialog"][data-pdl-drawer-overlay][data-modal="true"][data-size="full"][data-placement="bottom"][data-position="fixed"]')
      || !has(panel, 'Drawer_drawer_overlay__')) return false;
    const bodies = list(panel, '[data-pdl-drawer-scroll-container] > [data-pdl-drawer-content] > [data-pdl-drawer-body]');
    const close = list(panel, 'button[data-pdl-drawer-close][data-pdl-drawer-trigger][data-action="close"]');
    return bodies.length === 1 && classes(bodies[0], 'ChatMessageCustomUIButton_customUITopLevelContainer__').length === 1
      && close.length === 1 && has(close[0], 'Drawer_drawer_close__') && close[0].textContent.trim() === 'Close';
  }
  // Poe can render Parameters as a modal portal beside #__next. Only the
  // opener we clicked can own it. A login, consent or unrelated dialog must stop the task.
  function responsiveClose(state, panel) {
    const opener = state.opener;
    if (!state.panelOpening || !panel?.matches('[role="dialog"][data-pdl-dialog-content][data-presentation="responsive"][data-size="md"]')
      || panel.parentElement !== doc.body || !has(panel, 'Dialog_dialog_content__')
      || !panel.id || (state.panel && panel !== state.panel)
      || (state.responsiveId && state.responsiveId !== panel.id)
      || !opener?.matches('button[data-button-custom-ui="true"][aria-haspopup="dialog"]')
      || !has(opener, 'ChatMessageCustomUIButton_button__') || disabled(opener)
      || !uiLabels.some(labels => labels.additional === opener.getAttribute('aria-label'))) return null;
    const open = panel.getAttribute('data-state') === 'open';
    if (open ? opener.getAttribute('aria-expanded') !== 'true' || opener.getAttribute('data-state') !== 'open'
      || opener.getAttribute('aria-controls') !== panel.id
      : !state.panelCloseClicked || state.responsiveId !== panel.id || panel.getAttribute('data-state') !== 'closed'
        || opener.getAttribute('aria-expanded') !== 'false' || opener.getAttribute('data-state') !== 'closed') return null;
    const roots = list(doc, 'body > #__next');
    const titles = list(panel, '[data-pdl-dialog-header] > h2[data-pdl-dialog-title]');
    const bodies = list(panel, '[data-pdl-dialog-body]');
    const closes = list(panel, 'button[data-pdl-dialog-close-float]');
    if (roots.length !== 1 || !roots[0].contains(opener) || !visible(opener, roots[0])
      || list(doc, '[id]').filter(node => node.id === panel.id).length !== 1
      || titles.length !== 1 || !titles[0].id || panel.getAttribute('aria-labelledby') !== titles[0].id
      || titles[0].textContent.trim() !== (state.uiLocale === 'zh-CN' ? '参数' : 'Parameters')
      || bodies.length !== 1 || classes(bodies[0], 'ChatMessageCustomUIButton_customUITopLevelContainer__').length !== 1
      || classes(panel, 'ChatMessageCustomUIButton_customUITopLevelContainer__').length !== 1
      || closes.length !== 1 || closes[0].parentElement !== panel || !has(closes[0], 'Dialog_dialog_close_button__')
      || closes[0].textContent.trim() !== 'Close') return null;
    return closes[0];
  }
  function controlsOpen(state, panel, animated) {
    return responsiveClose(state, panel) ? panel.getAttribute('data-state') === 'open'
      : panelLike(panel) && (panel.getAttribute('data-status') === 'open'
        || (animated && panel.getAttribute('data-status') === 'initial'));
  }
  function popoverTrigger(opener) {
    if (!opener?.matches('button[data-button-custom-ui="true"][aria-haspopup="dialog"]')
      || !uiLabels.some(labels=>opener.getAttribute('aria-label')===labels.additional)
      || !has(opener, 'ChatMessageCustomUIButton_button__')) return null;
    // The observed responsive control can retain its drawer trigger marker
    // while opening this same popover. Pin exactly one marker before clicking.
    const popover = opener.hasAttribute('data-pdl-popover-trigger'), drawer = opener.hasAttribute('data-pdl-drawer-trigger');
    return popover === drawer ? null : popover ? 'popover' : 'drawer';
  }
  function ownedAnimatedPopover(state, panel) {
    if (!state.popoverTrigger || !state.panelOpening || !panel?.isConnected || !panel.id
      || (state.panel && state.panel !== panel) || (state.popoverId && state.popoverId !== panel.id)
      || !['PARAM_OPENING', 'PARAM_VERIFYING', 'PARAM_CLOSING', 'REFERENCE_PARAM_OPENING', 'REFERENCE_PARAM_CLOSING', 'CLEANING'].includes(state.phase)
      || !panel.matches('[role="dialog"][data-pdl-popover-overlay][data-placement="top"][data-size="reference"][data-theme="base"]')
      || !has(panel, 'Popover_popover_overlay__') || !panelLike(panel)
      || list(doc, '[id]').filter(node => node.id === panel.id).length !== 1
      || popoverTrigger(state.opener) !== state.popoverTrigger || !visible(state.opener) || disabled(state.opener)) return false;
    const bodies = list(panel, '[data-pdl-popover-scroll-container] > [data-pdl-popover-content] > [data-pdl-popover-body]');
    if (bodies.length !== 1 || bodies[0].parentElement.parentElement.parentElement !== panel
      || classes(bodies[0], 'ChatMessageCustomUIButton_customUITopLevelContainer__').length !== 1) return false;
    const status = panel.getAttribute('data-status'), opener = state.opener;
    if (['initial', 'open'].includes(status) && opener.getAttribute('data-state') === 'open'
      && opener.getAttribute('aria-expanded') === 'true' && opener.getAttribute('aria-controls') === panel.id) return true;
    return state.panelCloseClicked && state.popoverId === panel.id
      && ['PARAM_CLOSING', 'REFERENCE_PARAM_CLOSING', 'CLEANING'].includes(state.phase) && status === 'close'
      && opener.getAttribute('data-state') === 'closed' && opener.getAttribute('aria-expanded') === 'false';
  }
  function panelPending(state) {
    if (!state.panel?.isConnected) return false;
    if (state.responsiveId) return state.panel.getAttribute('data-state') !== 'closed' || visible(state.panel, null, state.panel);
    // A root opacity of zero is not dismissal. Wait for removal or a closed,
    // CSS-hidden panel; a collapsed opener alone cannot enable the composer.
    return state.popoverId ? state.panel.getAttribute('data-status') !== 'close'
      || visible(state.panel, null, state.panel) : visible(state.panel);
  }
  function closePanel(state) {
    const modalClose = responsiveClose(state, state.panel);
    require(state.panel?.isConnected && (modalClose || panelLike(state.panel)), 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
    if (state.panelCloseClicked) return;
    require(!state.popoverId || (ownedAnimatedPopover(state, state.panel)
      && visible(state.panel, null, state.panel)), 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
    const closer = modalClose || (drawerLike(state.panel)
      ? list(state.panel, 'button[data-pdl-drawer-close][data-pdl-drawer-trigger][data-action="close"]')[0] : state.opener);
    require(closer?.isConnected && visible(closer) && !disabled(closer), 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
    state.panelCloseClicked = true;
    own(() => closer.click());
  }
  function page(state, {observing = false, cleanup = false, preparing = false} = {}) {
    require(win.document === doc && win.location === loc, 'DAILY_PAGE_DOCUMENT_CHANGED');
    const job = state.job, current = loc.href;
    require(current === (state.chatUrl ?? job.target_url)
      || (observing && state.clicked && !job.last_answer_id && !state.chatUrl && CHAT.test(current)),
    'DAILY_PAGE_URL_CHANGED');
    require(!state.intervened, 'DAILY_PAGE_USER_INTERVENTION');
    // A covered/minimized window may hide the document while its DOM remains
    // usable. Check the actual controls below; never restore/focus the window.
    // Each call is synchronous; waiting/readback is driven by the Native client
    // in the extension worker, not page timers or requestAnimationFrame.
    require(!list(doc, 'iframe').some(node => /captcha|challenge/iu.test(
      `${node.getAttribute('src') ?? ''} ${node.getAttribute('title') ?? ''}`)), 'DAILY_PAGE_BLOCKED');
    require(!list(doc, 'input[type="password"]').some(visible), 'DAILY_PAGE_LOGIN_REQUIRED');
    const dialogs = list(doc, '[role="dialog"],[role="alertdialog"],[aria-modal="true"],dialog[open]').filter(panel =>
      visible(panel) || (panel.matches('[role="dialog"][data-pdl-popover-overlay]')
        && ['initial', 'open'].includes(panel.getAttribute('data-status')) && visible(panel, null, panel))
      || (responsiveClose(state, panel) && visible(panel, null, panel)));
    for (const panel of dialogs) {
      const modalClose = responsiveClose(state, panel);
      require(state.panelOpening && (modalClose || (!state.responsiveId && panelLike(panel)))
        && (!state.panel || state.panel === panel), 'DAILY_PAGE_BLOCKED');
      if (modalClose) {
        state.responsiveId = panel.id;
        state.responsiveRoot = state.opener.closest('#__next');
      }
      const animated = ownedAnimatedPopover(state, panel);
      require(visible(panel) || animated || modalClose, 'DAILY_PAGE_BLOCKED');
      if (animated) state.popoverId = panel.id;
      state.panel = panel;
    }
    require(dialogs.length <= 1, 'DAILY_PAGE_BLOCKED');
    require(!state.panelOpening || !state.popoverId || !state.panel?.isConnected || ownedAnimatedPopover(state, state.panel),
      'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
    const mains = list(doc, 'main');
    require(mains.length === 1, 'DAILY_PAGE_LOADING');
    const main = mains[0];
    // The observed owned modal drawer hides just this chat section from AT.
    // Read its model/empty draft during preparation or cleanup only. Never
    // bypass actual inert/CSS hiding or allow composer actions under a modal.
    let background = null, titleBackground = null;
    if ((preparing || cleanup) && state.panelOpening && state.responsiveRoot) {
      const root = state.responsiveRoot;
      require(root.parentElement === doc.body && root.contains(main) && root.contains(state.opener),
        'DAILY_PAGE_DOCUMENT_CHANGED');
      // Only read the original conversation under this portal. The composer
      // remains unavailable until both the modal and its accessibility mask clear.
      if (root.matches('[aria-hidden="true"][data-aria-hidden="true"]')) background = root;
    }
    if ((preparing || cleanup) && state.panelOpening && drawerLike(state.panel)
      && ['PARAM_OPENING', 'PARAM_VERIFYING', 'PARAM_CLOSING', 'REFERENCE_PARAM_OPENING', 'REFERENCE_PARAM_CLOSING', 'CLEANING'].includes(state.phase)) {
      const candidates = classes(main, 'ChatPageMainColumn_scrollSectionOverflow__');
      require(candidates.length === 1, 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
      const candidate = candidates[0];
      require(!state.drawerBackground || state.drawerBackground === candidate, 'DAILY_PAGE_DOCUMENT_CHANGED');
      state.drawerBackground = candidate;
      if (candidate.getAttribute('aria-hidden') === 'true' && candidate.hasAttribute('data-floating-ui-inert')) background = candidate;
      // The same observed drawer masks the New chat title independently.
      const titles = classes(main, 'BaseNavbar_chatTitleItem__').filter(node => {
        const header = node.closest('header');
        return header && has(header, 'HeaderBar_header__') && has(header, 'BaseNavbar_chatTitleNavbar__');
      });
      require(titles.length === 1 && (!state.drawerTitle || state.drawerTitle === titles[0]), 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
      state.drawerTitle = titles[0];
      if (titles[0].getAttribute('aria-hidden') === 'true' && titles[0].hasAttribute('data-floating-ui-inert')) titleBackground = titles[0];
    }
    const contextVisible = node => visible(node, background);
    const rows = classes(main, 'ChatMessage_chatMessage__').filter(row =>
      !closestClass(row.parentElement, 'ChatMessage_chatMessage__'));
    const headings = list(main, 'h2').filter(node => !closestClass(node, 'ChatMessage_chatMessage__') && contextVisible(node));
    require(headings.length === 1 && headings[0].textContent.trim() === job.model.label, 'DAILY_PAGE_MODEL_CHANGED');
    const inputs = list(main, 'textarea').filter(node => !closestClass(node, 'ChatMessage_chatMessage__'));
    const labels = inputs.length===1&&uiLabels.find(value=>value.input===inputs[0].getAttribute('placeholder'));
    require(labels, 'DAILY_PAGE_COMPOSER_UNAVAILABLE');
    require(!state.uiLocale||state.uiLocale===labels.locale, 'DAILY_PAGE_UI_LANGUAGE_CHANGED');
    const sends = list(main, `button[aria-label="${labels.send}"]`).filter(node => !closestClass(node, 'ChatMessage_chatMessage__'));
    require(inputs.length === 1 && sends.length === 1 && contextVisible(inputs[0]) && contextVisible(sends[0])
      && !disabled(inputs[0]) && !inputs[0].readOnly, 'DAILY_PAGE_COMPOSER_UNAVAILABLE');
    const input = inputs[0], send = sends[0];
    state.uiLocale=labels.locale;
    const wrapper = closestClass(input, 'GrowingTextArea_growWrap__');
    require(wrapper && !closestClass(wrapper, 'ChatMessage_chatMessage__'), 'DAILY_PAGE_COMPOSER_UNVERIFIED');
    const uploads = list(doc, 'input[type="file"]');
    require(uploads.length <= 1, 'DAILY_PAGE_FILE_CONTROL_AMBIGUOUS');
    const strips = classes(wrapper, 'ChatMessageInputAttachments_container__');
    require(strips.length <= 1, 'DAILY_PAGE_ATTACHMENTS_UNVERIFIED');
    const cards = strips.length ? Array.from(strips[0].children) : [];
    require(cards.every(card => has(card, 'ChatMessageInputAttachments_attachment__') && contextVisible(card)),
      'DAILY_PAGE_ATTACHMENTS_UNVERIFIED');
    const busy = list(main, 'button[aria-label="Stop message"],button[aria-label="Stop generating"],button[aria-label="停止信息"]').some(contextVisible);
    return {main, rows, input, send, labels, wrapper, fileInput: uploads[0] ?? null, cards, busy, contextVisible,
      newChatVisible: node => visible(node, titleBackground ?? background),
      backgroundBlocked: background !== null || titleBackground !== null};
  }
  function rowRole(row) {
    const user = classes(row, 'ChatMessage_rightSideMessageWrapper__').length === 1;
    const assistant = classes(row, 'Message_leftSideMessageBubble__').length === 1;
    require(user !== assistant && MID.test(row.id), 'DAILY_PAGE_MESSAGE_UNVERIFIED');
    return user ? 'user' : 'assistant';
  }
  function afterAnchor(p, job, preparing = false) {
    const ids = p.rows.map(row => row.id);
    require(ids.every(id => MID.test(id)) && new Set(ids).size === ids.length, 'DAILY_PAGE_MESSAGE_UNVERIFIED');
    if (!job.last_answer_id) {
      // This bot displays one static, completed welcome message on an empty
      // model page. It is not an answer to our question. Match its exact text
      // and author; never skip arbitrary assistant history or user messages.
      const first = p.rows[0], names = first ? classes(first, 'BotHeader_name__').filter(p.contextVisible) : [];
      const welcome = isSeedance(job) && first && rowRole(first) === 'assistant'
        && first.getAttribute('data-complete') === 'true' && names.length === 1
        && names[0].textContent.trim() === 'Seedance-2.5-EL'
        && [
          'Real faces are typically blocked by the model. To work around this, generate a starting image with Seedream-5.0-Pro and upload that here. Only freshly generated images pass, and edited images (even edited with Seedream) may be blocked.',
          // The same first message is localized when the real chat is created.
          '真实人脸通常会被模型屏蔽。若要绕过此限制，请使用Seedream-5.0-Pro生成一张初始图片并上传至此。只有全新生成的图片才能通过，经过编辑的图片（即使用Seedream编辑）也可能被屏蔽。',
        ].includes(display(bodyText(first, p.contextVisible)));
      const rows = welcome ? p.rows.slice(1) : p.rows;
      if (preparing) require(rows.length === 0 && list(p.main, 'p').some(node =>
        !closestClass(node, 'ChatMessage_chatMessage__') && p.newChatVisible(node) && node.textContent.trim() === p.labels.newChat),
      'DAILY_PAGE_CHAT_NOT_EMPTY');
      return rows;
    }
    const user = ids.indexOf(job.last_question_id), answer = ids.indexOf(job.last_answer_id);
    require(user >= 0 && answer === user + 1 && rowRole(p.rows[user]) === 'user'
      && rowRole(p.rows[answer]) === 'assistant'
      && p.rows[user].getAttribute('data-complete') === 'true'
      && p.rows[answer].getAttribute('data-complete') === 'true', 'DAILY_PAGE_HISTORY_ANCHOR_MISSING');
    const next = p.rows.slice(answer + 1);
    if (preparing) require(next.length === 0, 'DAILY_PAGE_HISTORY_CHANGED');
    return next;
  }
  function resultRows(p,state) {
    if (!state.imageOutput) return afterAnchor(p,state.job);
    const ids=p.rows.map(row=>row.id),index=ids.indexOf(state.questionId);
    require(ids.every(id=>MID.test(id)) && new Set(ids).size===ids.length && index>=0
      && ids[index+1]===state.answerId,'DAILY_IMAGE_BINDING_CHANGED');
    return p.rows.slice(index,index+2);
  }
  function checkedImages(state) {
    require(isImage(state.job) && !state.intervened,'DAILY_IMAGE_BINDING_CHANGED');
    const p=page(state,{observing:true}),rows=resultRows(p,state);
    empty(p);currentNotices(p);
    require(rows.length===2 && rows[0].id===state.questionId && rows[1].id===state.answerId
      && rowRole(rows[0])==='user' && rowRole(rows[1])==='assistant'
      && rows.every(row=>row.getAttribute('data-complete')==='true')
      && display(bodyText(rows[0]))===display(state.job.question) && postedFiles(rows[0],state.job),
      'DAILY_IMAGE_BINDING_CHANGED');
    const names=classes(rows[1],'BotHeader_name__').filter(visible);
    require(names.length===1 && names[0].textContent.trim()===state.job.model.label,'DAILY_PAGE_MODEL_CHANGED');
    const media=inspectDailyImages(rows[1],visible);
    require(media.ready && same(media.images,state.images),'DAILY_IMAGE_SOURCE_CHANGED');
    return media;
  }
  function empty(p) {
    const mirror = p.wrapper.getAttribute('data-replicated-value');
    require(p.input.value === '' && (!mirror || mirror === '') && p.cards.length === 0
      && nativeFiles(p.fileInput).length === 0 && !p.busy, 'DAILY_PAGE_DRAFT_NOT_EMPTY');
  }
  function cardsMetadata(p) {
    return p.cards.map(card => {
      const titles = classes(card, 'FileInfo_title__').filter(p.contextVisible);
      const images = classes(card, 'FileInfo_image__').filter(node => node.localName === 'img' && p.contextVisible(node));
      require(titles.length === 1 || (titles.length === 0 && images.length === 1), 'DAILY_PAGE_ATTACHMENT_LAYOUT_UNVERIFIED');
      const name = titles.length ? titles[0].textContent : images[0].getAttribute('alt');
      const removes = classes(card, 'Dismissable_dismissButton__').filter(node => node.localName === 'button');
      require(typeof name === 'string' && removes.length === 1 && !disabled(removes[0]), 'DAILY_PAGE_ATTACHMENT_LAYOUT_UNVERIFIED');
      return {name, card, remove: removes[0]};
    });
  }
  function postedFiles(row, job) {
    const strips = classes(row, 'Attachments_attachments__');
    require(strips.length <= 1, 'DAILY_PAGE_POSTED_FILES_UNVERIFIED');
    const cards = strips.length ? Array.from(strips[0].children) : [];
    const names = cards.map(card => {
      require(has(card, 'Attachments_attachment__') && visible(card), 'DAILY_PAGE_POSTED_FILES_UNVERIFIED');
      if (card.localName === 'img' && has(card, 'FileInfo_interactiveImage__')) {
        require(typeof card.getAttribute('alt') === 'string', 'DAILY_PAGE_POSTED_FILES_UNVERIFIED');
        return {name: card.getAttribute('alt')};
      }
      const titles = classes(card, 'FileInfo_title__').filter(visible);
      require(has(card, 'FileInfo_fileInfo__') && titles.length === 1, 'DAILY_PAGE_POSTED_FILES_UNVERIFIED');
      return {name: titles[0].textContent};
    });
    require(names.length <= job.files.length && subset(names, job.files, item => item.name), 'DAILY_PAGE_POSTED_FILES_MISMATCH');
    // These are posted UI references, not content inspection or proof that the
    // model understands the format. Unknown new layouts must be verified live.
    return names.length === job.files.length;
  }
  function currentNotices(p) {
    const current = node => !closestClass(node, 'ChatMessage_chatMessage__');
    const navigationUnreadBadge = node => {
      // Observed English/Chinese sidebar badges (2026-09-20/22). The localized
      // name must match the composer locale, exact count and same header.
      // A live unread count is not evidence that an upload is pending.
      const count = node.textContent.trim(), toggle = node.closest(`button[aria-label="${p.labels.sidebar}"]`);
      const header = toggle?.closest('header');
      return node.localName === 'span' && node.getAttribute('role') === 'status'
        && node.hasAttribute('data-pdl-badge-notification') && has(node, 'BadgeNotification_badge_notification__')
        && node.getAttribute('aria-atomic') === 'true' && !node.hasAttribute('aria-busy')
        && !node.hasAttribute('aria-live') && /^[1-9][0-9]*$/u.test(count)
        && node.getAttribute('aria-label') === p.labels.unread(count)
        && has(toggle, 'ToggleSidebarButton_button__') && header && p.main.contains(header)
        && has(header, 'HeaderBar_header__') && has(header, 'BaseNavbar_chatTitleNavbar__');
    };
    const routeAnnouncement = node => {
      // Next.js announces SPA navigation through a clipped live region. It
      // contains the route/title after a successful send, not an upload error.
      const style = win.getComputedStyle(node);
      return node.localName === 'p' && node.id === '__next-route-announcer__'
        && node.parentElement?.localName === 'next-route-announcer'
        && node.parentElement.parentElement === doc.body
        && node.getAttribute('role') === 'alert' && node.getAttribute('aria-live') === 'assertive'
        && style.position === 'absolute' && style.width === '1px' && style.height === '1px'
        && style.overflow === 'hidden' && style.clip === 'rect(0px, 0px, 0px, 0px)';
    };
    const alerts = list(doc, '[role="alert"],[role="alertdialog"]').filter(node =>
      current(node) && visible(node) && node.textContent.trim() && !routeAnnouncement(node));
    require(alerts.length === 0, 'DAILY_PAGE_UPSTREAM_ERROR');
    const pending = list(p.main, 'progress,[role="progressbar"],[aria-busy],[role="status"],[aria-live]')
      .filter(node => current(node) && visible(node) && !navigationUnreadBadge(node)).some(node => node.localName === 'progress'
        || node.getAttribute('role') === 'progressbar'
        || (node.hasAttribute('aria-busy') && node.getAttribute('aria-busy') !== 'false')
        || (node.textContent.trim() && (node.getAttribute('role') === 'status' || node.hasAttribute('aria-live'))));
    return pending;
  }
  // Neon exposes these four English labels. Resolve the actual option value
  // from the rendered select, including when Poe uses a different wire spelling.
  const neonThinkingLevels = new Map([['Low','low'], ['Medium','medium'], ['High','high'], ['Extra High','xhigh']]);
  const isNeonThinking = (state, key) => state.job.model.profile === 'gemini-neon-v1' && key === 'thinking_level';
  const neonLevel = option => neonThinkingLevels.get((option.getAttribute('label') || option.textContent).trim());
  function panelControls(state) {
    const panel = state.panel;
    const animated = ownedAnimatedPopover(state, panel) ? panel : null;
    require(panel?.isConnected && visible(panel, null, animated) && controlsOpen(state, panel, animated),
    'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
    const containers = classes(panel, 'ChatMessageCustomUIButton_customUITopLevelContainer__');
    const container = containers[0], sections = list(container, '[data-pdl-collapsible-card-root]');
    const specs = profiles[state.job.model.profile].specs;
    const video = isVideo(state.job);
    require(sections.length === new Set(specs.map(spec => spec[1])).size
      && list(container, 'input,select,textarea').length === specs.length - Number(video)
      && (!video || list(container, '[data-pdl-toggle-group]').length === 1),
      'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
    const result = {};
    for (const [key, heading, label, options] of specs) {
      const matching = sections.filter(section => {
        const headers = list(section, 'button[data-pdl-collapsible-card-header]');
        return headers.length === 1 && headers[0].textContent.trim() === heading;
      });
      require(matching.length === 1, 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
      let field = matching[0];
      if (state.job.model.profile !== 'nano') {
        const fields = [...classes(field, 'ChatMessageCustomUIButton_component__'),
          ...classes(field, 'ChatMessageCustomUIButton_toggleSwitch__')].filter(node => {
          const labels = classes(node, 'Label_label__');
          return labels.length === 1 && labels[0].textContent.trim() === label;
        });
        require(fields.length === 1, 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
        field = fields[0];
      }
      const controls = list(field, 'input,select,textarea');
      if (video && key === 'aspect_ratio') {
        const groups = list(field, '[data-pdl-toggle-group]');
        require(controls.length === 0 && groups.length === 1 && groups[0].getAttribute('role') === 'group'
          && visible(groups[0], null, animated) && !disabled(groups[0]), 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
        const buttons = list(groups[0], 'button');
        require(buttons.length === 2 && list(field, 'button').length === 2
          && same(buttons.map(button => button.getAttribute('data-value')), options)
          && buttons.every(button => button.hasAttribute('data-pdl-toggle-group-item')
            && visible(button, null, animated) && !disabled(button)
            && button.textContent.trim() === button.getAttribute('data-value')
            && ['true', 'false'].includes(button.getAttribute('aria-checked'))
            && button.getAttribute('data-state') === (button.getAttribute('aria-checked') === 'true' ? 'on' : 'off'))
          && buttons.filter(button => button.getAttribute('aria-checked') === 'true').length === 1,
        'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
        result[key] = groups[0];
        continue;
      }
      require(controls.length === 1 && list(field, 'label').some(node => node.textContent.trim() === label),
        'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
      const control = controls[0];
      require(visible(control, null, animated) && !disabled(control) && !control.readOnly, 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
      const nativeOptions = video ? (key === 'task' ? ['auto', 'reference_to_video', 'image_to_video', 'extend']
        : ['360p', '720p', '1080p', '4k']) : options;
      if (options) {
        const items = list(control, 'option');
        const values = items.map(option => option.value);
        const keys = isNeonThinking(state, key) ? items.map(neonLevel) : values;
        require(control.localName === 'select' && same(keys, nativeOptions)
          && new Set(values).size === items.length && items.every(option => option.value && !option.disabled),
        'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
      } else require(control.localName === 'input' && control.type === 'checkbox', 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
      result[key] = control;
    }
    require(new Set(Object.values(result)).size === specs.length, 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
    return result;
  }

  const seedanceModes = {auto:'Auto',t2v:'Text-to-Video',i2v_first:'First Frame',
    i2v_both:'First + Last Frame',reference:'Multimodal Reference'};
  function seedanceControls(state, tab) {
    const panel = state.panel, animated = ownedAnimatedPopover(state, panel) ? panel : null;
    const available = node => visible(node, null, animated) && !disabled(node) && !node.readOnly;
    const code = 'DAILY_PAGE_PARAMETERS_UNAVAILABLE';
    require(panel?.isConnected && visible(panel, null, animated) && controlsOpen(state, panel, animated), code);
    const containers = classes(panel, 'ChatMessageCustomUIButton_customUITopLevelContainer__');
    require(containers.length === 1, code);
    const sections = list(containers[0], '[data-pdl-collapsible-card-root]');
    require(sections.length === 1 && list(sections[0], 'button[data-pdl-collapsible-card-header]').length === 1
      && list(sections[0], 'button[data-pdl-collapsible-card-header]')[0].textContent.trim() === 'Video Settings', code);
    const section = sections[0], tabs = list(section, 'button[role="tab"]');
    require(same(tabs.map(node=>node.textContent.trim()), ['Basic','Advanced']) && tabs.every(available)
      && tabs.filter(node=>has(node,'Tab_isActive__')).length === 1, code);
    if (!tab) return {tabs};
    require(has(tabs[['Basic','Advanced'].indexOf(tab)],'Tab_isActive__'), code);
    let specs = tab === 'Basic' ? [
      ['task','Mode',Object.keys(seedanceModes)],['draft','Draft Mode',['off','draft','final']],
      ['resolution','Resolution',['480p','720p','1080p']],['aspect_ratio','Aspect Ratio','ratio'],
      ['custom','Custom Duration','checkbox'],['duration','Duration (seconds)','slider']]
      : [['generate_audio','Generate Audio','checkbox'],['format','Output Format',['mp4','mov']],
        ['seed','Seed','input'],['negative','Negative Prompt (advisory)','textarea']];
    const fields = [...classes(section,'ChatMessageCustomUIButton_component__'),
      ...classes(section,'ChatMessageCustomUIButton_toggleSwitch__')].filter(node=>
      classes(node,'Label_label__').some(label=>label.textContent.trim()));
    if (tab === 'Basic') {
      const controlFor = label => fields.filter(node=>same(classes(node,'Label_label__').map(x=>x.textContent.trim()).filter(Boolean),[label]))
        .flatMap(node=>list(node,'input,select'));
      const draft=controlFor('Draft Mode'), custom=controlFor('Custom Duration');
      require(draft.length===1 && ['off','draft','final'].includes(draft[0].value)
        && custom.length===1 && custom[0].type==='checkbox',code);
      specs=specs.filter(([key])=>(key!=='resolution'||draft[0].value==='off')&&(key!=='duration'||custom[0].checked));
      if (draft[0].value==='final') specs.push(['draft_id','Draft ID','input']);
    }
    require(fields.length === specs.length, code);
    const result = {tabs};
    for (const [key,label,kind] of specs) {
      const matches = fields.filter(node=>same(classes(node,'Label_label__').map(x=>x.textContent.trim()).filter(Boolean),[label]));
      require(matches.length === 1, code);
      const field = matches[0], controls = list(field,'input,select,textarea,[role="slider"],[data-pdl-toggle-group]');
      // The new Draft ID field can remain at opacity:0 while Poe animates it
      // into view. Only our own pending switch to final may wait for this
      // exact field; do not write through hidden/disabled controls.
      if (key==='draft_id' && state.seedanceWrite?.key==='draft' && state.seedanceWrite.value==='final'
        && controls.length===1 && controls[0].localName==='input' && controls[0].type==='text'
        && !disabled(controls[0]) && !controls[0].readOnly && win.getComputedStyle(field).opacity==='0'
        && visible(controls[0],null,field)) fail('DAILY_PAGE_CONDITIONAL_CONTROL_PENDING');
      require(controls.length === 1 && available(controls[0]), code);
      const control = controls[0];
      if (Array.isArray(kind)) {
        require(control.localName === 'select' && same(list(control,'option').map(x=>x.value),kind)
          && list(control,'option').every(x=>!x.disabled),code);
      } else if (kind === 'ratio') {
        const buttons = list(control,'button'), options = profiles[state.job.model.profile].specs.find(s=>s[0]===key)[3];
        require(control.getAttribute('role') === 'group' && control.hasAttribute('data-pdl-toggle-group')
          && same(buttons.map(x=>x.getAttribute('data-value')),options.filter(x=>x!=='auto'))
          && buttons.every(x=>available(x) && x.hasAttribute('data-pdl-toggle-group-item')
            && x.textContent.trim()===x.getAttribute('data-value')
            && ['true','false'].includes(x.getAttribute('aria-checked'))
            && x.getAttribute('data-state')===(x.getAttribute('aria-checked')==='true'?'on':'off'))
          && buttons.filter(x=>x.getAttribute('aria-checked')==='true').length<=1,code);
      } else if (kind === 'slider') {
        require(control.getAttribute('role')==='slider' && control.hasAttribute('data-pdl-slider-thumb')
          && control.getAttribute('aria-valuemin')==='4' && control.getAttribute('aria-valuemax')==='30'
          && control.getAttribute('aria-orientation')==='horizontal'
          && /^(?:[4-9]|[12][0-9]|30)$/u.test(control.getAttribute('aria-valuenow')??''),code);
      } else require(control.localName===(kind==='checkbox'?'input':kind)
        && (kind!=='checkbox'||control.type==='checkbox') && (kind!=='input'||control.type==='text'),code);
      result[key]=control;
    }
    return result;
  }
  function seedanceValue(key, node) {
    if (key==='task') return seedanceModes[node.value];
    if (key==='duration') return node.getAttribute('aria-valuenow');
    if (key==='aspect_ratio') return list(node,'button').find(x=>x.getAttribute('aria-checked')==='true')?.getAttribute('data-value') ?? 'auto';
    if (['custom','generate_audio'].includes(key)) return node.checked;
    return node.value;
  }
  function seedanceSet(key,node,wanted) {
    if (seedanceValue(key,node)===wanted) return;
    if (key==='aspect_ratio') {
      const button=list(node,'button').find(x=>wanted==='auto'?x.getAttribute('aria-checked')==='true':x.getAttribute('data-value')===wanted);
      require(button,'DAILY_PAGE_PARAMETERS_UNAVAILABLE');button.click();return;
    }
    if (typeof wanted==='boolean') {node.click();return;}
    if (key==='duration') {
      require(typeof win.KeyboardEvent==='function' && typeof node.focus==='function','DAILY_PAGE_PARAMETERS_UNAVAILABLE');
      node.focus({preventScroll:true});
      const current=Number(seedanceValue(key,node)), target=Number(wanted), distance=Math.abs(target-current);
      // One key per render: a burst of ArrowRight events can all read the same
      // previous value. Endpoints keep the longest adjustment within 13 polls.
      const action=1+target-4<distance?'Home':1+30-target<distance?'End':target>current?'ArrowRight':'ArrowLeft';
      const next=action==='Home'?4:action==='End'?30:current+(action==='ArrowRight'?1:-1);
      for (const type of ['keydown','keyup'])
        node.dispatchEvent(new win.KeyboardEvent(type,{key:action,code:action,bubbles:true,cancelable:true}));
      return String(next);
    }
    if (key==='task') wanted=Object.keys(seedanceModes).find(native=>seedanceModes[native]===wanted);
    const proto=node.localName==='select'?win.HTMLSelectElement.prototype
      :node.localName==='textarea'?win.HTMLTextAreaElement.prototype:win.HTMLInputElement.prototype;
    const setter=Object.getOwnPropertyDescriptor(proto,'value')?.set;
    require(setter,'DAILY_PAGE_PARAMETERS_UNAVAILABLE');setter.call(node,wanted);
    for (const type of ['input','change']) node.dispatchEvent(new win.Event(type,{bubbles:true}));
  }
  function seedanceStep(state, readOnly=false) {
    const p=state.job.parameters, v2=state.job.model.profile==='seedance-25-el-video-v2';
    const draft=v2?p.draft:'off', custom=v2?p.custom:true;
    // Conditional controls are upstream semantics: draft=480p, final=1080p;
    // duration is dormant when custom=false. Never claim an absent control was set.
    const basic={task:p.task,draft,...(draft==='off'?{resolution:p.resolution}:{}),
      aspect_ratio:p.aspect_ratio,...(custom?{duration:p.duration}:{}),custom,
      ...(draft==='final'?{draft_id:state.job.seedance_draft.draft_id}:{})};
    const advanced={generate_audio:p.generate_audio,format:v2?p.format:'mp4',seed:v2?p.seed:'',negative:v2?p.negative:''};
    const check=(tab,wanted)=>{
      const controls=seedanceControls(state,tab);
      require(Object.entries(wanted).every(([k,v])=>seedanceValue(k,controls[k])===v),'DAILY_PAGE_PARAMETERS_MISMATCH');
    };
    const apply=(tab,wanted)=>{
      let controls;
      try { controls=seedanceControls(state,tab); }
      catch(error) { if(error.dailyCode==='DAILY_PAGE_CONDITIONAL_CONTROL_PENDING')return false;throw error; }
      const pending=state.seedanceWrite;
      if(pending) {
        require(pending.tab===tab && seedanceValue(pending.key,controls[pending.key])===pending.value,
          'DAILY_PAGE_PARAMETERS_MISMATCH');
        state.seedanceWrite=null;
      }
      for(const [key,value] of Object.entries(wanted)) {
        if(seedanceValue(key,controls[key])===value) continue;
        const applied=own(()=>seedanceSet(key,controls[key],value));
        // Multiple events in one call can use the same rendered settings and
        // overwrite an earlier field. Verify this write on the next Host poll
        // before changing another field; a reverted write is never retried.
        state.seedanceWrite={tab,key,value:key==='duration'?applied:value};
        return false;
      }
      return true;
    };
    const switchTab=tab=>{
      const tabs=seedanceControls(state).tabs, target=tabs[tab==='Basic'?0:1];
      if (!has(target,'Tab_isActive__')) own(()=>target.click());
    };
    if (!state.seedanceStage) {switchTab('Basic');state.seedanceStage='basic';return false;}
    if (state.seedanceStage==='basic') {
      if (readOnly) check('Basic',basic); else if(!apply('Basic',{draft})) return false;
      // React updates the selected value before mounting/removing dependent
      // controls (notably Draft ID). Let that render finish before looking up
      // another field; the next poll still validates the complete exact layout.
      state.seedanceStage='basic_custom';return false;
    }
    if (state.seedanceStage==='basic_custom') {
      if (!readOnly && !apply('Basic',{custom})) return false;
      state.seedanceStage='basic_apply';return false;
    }
    if (state.seedanceStage==='basic_apply') {
      if (!readOnly && !apply('Basic',basic)) return false;
      state.seedanceStage='basic_read';return false;
    }
    if (state.seedanceStage==='basic_read') {
      check('Basic',basic);switchTab('Advanced');state.seedanceStage='advanced';return false;
    }
    if (state.seedanceStage==='advanced') {
      if (readOnly) check('Advanced',advanced); else if(!apply('Advanced',advanced)) return false;
      state.seedanceStage='advanced_read';return false;
    }
    if (state.seedanceStage==='advanced_read') {
      check('Advanced',advanced);switchTab('Basic');state.seedanceStage='final';return false;
    }
    require(state.seedanceStage==='final','DAILY_PAGE_PARAMETERS_MISMATCH');
    check('Basic',basic);return true;
  }
  function parameterValue(state, key, control) {
    if (isNeonThinking(state, key)) {
      const selected = list(control, 'option').find(option => option.value === control.value);
      require(selected && neonLevel(selected), 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
      return neonLevel(selected);
    }
    if (isVideo(state.job)) {
      if (key === 'aspect_ratio') return list(control, 'button').find(button => button.getAttribute('aria-checked') === 'true').getAttribute('data-value');
      if (key === 'task') return ({auto: 'Auto', reference_to_video: 'Use references',image_to_video:'First and last frame (2 images)',extend:'Extend scene'})[control.value] ?? control.value;
      if (key === 'resolution') return control.value === '4k' ? '4K' : control.value;
    }
    return typeof state.job.parameters[key] === 'boolean' ? control.checked : control.value;
  }
  function setParameter(state, key, control, wanted) {
    if (parameterValue(state, key, control) === wanted) return;
    if (isNeonThinking(state, key)) {
      const option = list(control, 'option').find(item => neonLevel(item) === wanted);
      require(option, 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
      wanted = option.value;
    }
    if (isVideo(state.job)) {
      if (key === 'aspect_ratio') { list(control, 'button').find(button => button.getAttribute('data-value') === wanted).click(); return; }
      if (key === 'task') wanted = ({Auto: 'auto', 'Use references': 'reference_to_video','First and last frame (2 images)':'image_to_video','Extend scene':'extend'})[wanted];
      else if (wanted === '4K') wanted = '4k';
    }
    if (typeof wanted === 'boolean') { control.click(); return; }
    const setter = Object.getOwnPropertyDescriptor(win.HTMLSelectElement.prototype, 'value')?.set;
    require(setter, 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
    setter.call(control, wanted);
    control.dispatchEvent(new win.Event('input', {bubbles: true}));
    control.dispatchEvent(new win.Event('change', {bubbles: true}));
  }
  function setText(input, value) {
    const setter = Object.getOwnPropertyDescriptor(win.HTMLTextAreaElement.prototype, 'value')?.set;
    require(setter, 'DAILY_PAGE_INPUT_UNAVAILABLE');
    own(() => {
      setter.call(input, value);
      input.dispatchEvent(new win.Event('input', {bubbles: true}));
      input.dispatchEvent(new win.Event('change', {bubbles: true}));
    });
    require(input.value === value, 'DAILY_PAGE_DRAFT_CHANGED');
  }
  function readyState(state) {
    require(['FILLED', 'READY'].includes(state.phase) && state.parametersVerified, 'DAILY_PAGE_NOT_PREPARED');
    const p = page(state);
    afterAnchor(p, state.job, true);
    require(!p.busy && !state.panelOpening && p.input.value === state.job.question, 'DAILY_PAGE_DRAFT_CHANGED');
    const cards = cardsMetadata(p), expected = state.job.files;
    require(cards.length <= expected.length && subset(cards, expected, item => item.name), 'DAILY_PAGE_FILES_CHANGED');
    const selected = metadata(nativeFiles(p.fileInput));
    if (state.job.files.length) {
      require(state.filesAttempted && state.filesAssigned, 'DAILY_PAGE_FILES_NOT_ASSIGNED');
      require(selected.length === 0 || same(selected, expectedMetadata(state.job)), 'DAILY_PAGE_FILES_CHANGED');
    } else require(selected.length === 0, 'DAILY_PAGE_FILES_CHANGED');
    const pending = currentNotices(p) ? 'notice' : cards.length !== expected.length ? 'files'
      : disabled(p.send) ? 'send_disabled' : null;
    if (pending) {
      state.phase = 'FILLED';
      return {ok: true, code: 'DAILY_PAGE_PENDING', ready: false, pending_reason: pending};
    }
    state.phase = 'READY';
    return {ok: true, code: 'DAILY_PAGE_READY', ready: true, files: cards.length, parameters: {...state.job.parameters}};
  }
  function bodyText(row, readable = visible) {
    const boxes = classes(row, 'Message_selectableText__').filter(readable);
    require(boxes.length === 1, 'DAILY_PAGE_ANSWER_LAYOUT_UNVERIFIED');
    const block = new Set(['P', 'DIV', 'PRE', 'LI', 'UL', 'OL', 'BLOCKQUOTE', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'TR']);
    const skip = new Set(['BUTTON', 'INPUT', 'SELECT', 'TEXTAREA', 'SVG', 'SCRIPT', 'STYLE', 'IFRAME', 'OBJECT', 'EMBED']);
    const walk = node => {
      if (node.nodeType === 3) return node.textContent;
      if (node.nodeType !== 1 || !readable(node) || skip.has(node.tagName) || node.getAttribute('role') === 'button'
        || has(node, 'MarkdownThinkingBlock_root__') || has(node, 'ChatMessageInputAttachments_container__')
        || has(node, 'Attachments_attachments__')) return '';
      if (node.tagName === 'BR') return '\n';
      const text = Array.from(node.childNodes).map(walk).join('');
      return block.has(node.tagName) ? `\n${text}\n` : ['TD', 'TH'].includes(node.tagName) ? `${text}\t` : text;
    };
    return walk(boxes[0]).replace(/\n[ \t]+/gu, '\n').replace(/\n{3,}/gu, '\n\n').trim();
  }
  async function invoke(job, action, options) {
    try { return await action(owned(job, options)); }
    catch (error) { return {ok: false, code: error.dailyCode ?? 'DAILY_PAGE_DOM_CHANGED',
      ...(active?.clicked ? {may_have_submitted: true} : {})}; }
  }

  function checkedVideo(state) {
    require(state.video && state.questionId && state.answerId, 'DAILY_VIDEO_RESULT_UNVERIFIED');
    const p = page(state, {observing: true});
    const rows = state.linkReview ? p.rows.slice(-2) : afterAnchor(p, state.job);
    if (state.recovery) { empty(p); currentNotices(p); }
    require(!p.busy && rows.length === 2 && rows[0].id === state.questionId && rows[1].id === state.answerId
      && rowRole(rows[0]) === 'user' && rowRole(rows[1]) === 'assistant'
      && rows[0].getAttribute('data-complete') === 'true'
      && display(bodyText(rows[0])) === display(state.job.question), 'DAILY_VIDEO_BINDING_CHANGED');
    require(postedFiles(rows[0], state.job), 'DAILY_PAGE_POSTED_FILES_MISSING');
    const names = classes(rows[1], 'BotHeader_name__').filter(visible);
    require(names.length === 1 && names[0].textContent.trim() === state.job.model.label, 'DAILY_PAGE_MODEL_CHANGED');
    const media = inspectDailyVideoResult(rows[1], visible,state.job);
    require(media.ready && Object.keys(state.video).every(key => media[key] === state.video[key]),
      'DAILY_VIDEO_SOURCE_CHANGED');
    return media;
  }

  function observeSubmittedVideo(state, user, answer) {
    const prior = state.videoMountWait;
    require(!prior || (prior.questionId === user.id && prior.answerId === answer.id),
      'DAILY_VIDEO_BINDING_CHANGED');
    let media;
    try { media = inspectDailyVideoResult(answer, visible,state.job); }
    catch (error) {
      // A completed answer can expose its attachment before mounting a player.
      // The counts alone are not a recognized video result. Reveal this exact
      // shell once and keep spaced observations eligible; elapsed polls cannot
      // turn a slow mount into a failed generation. No source is exposed yet.
      const code = 'DAILY_VIDEO_LAYOUT_PLAYER_A1_P0_V0_C0_S1_R0';
      if (error.dailyCode !== code) throw error;
      require(!state.video && state.phase !== 'COMPLETE'
        && !answer.querySelector('source,audio,iframe,object,embed'), code);
      const wait = prior ?? {questionId:user.id, answerId:answer.id, resolved:false};
      state.videoMountWait = wait;
      require(!wait.resolved, code);
      if (!state.videoRevealed) {
        const attachment = classes(answer, 'Attachments_videoAttachment__')[0];
        require(typeof attachment.scrollIntoView === 'function', 'DAILY_VIDEO_LOAD_UNAVAILABLE');
        state.videoRevealed = true;
        own(() => attachment.scrollIntoView({block:'nearest', inline:'nearest'}));
      }
      return {ready:false};
    }
    if (prior) prior.resolved = true;
    return media;
  }

  return {
    async recheckVideo(job, binding, deadline, generic = false, imageOutput = false) {
      // A new, read-only document. It is never adopted as the submission
      // document, and cannot select files, edit a draft or click a question.
      try {
        require(!active && !inspectionBusy, 'DAILY_PAGE_ALREADY_IN_USE');
        const copy = jobCopy(job);
        require(!imageOutput || generic && isImage(copy),'DAILY_IMAGE_BINDING_CHANGED');
        require(win.navigator?.onLine !== false,'DAILY_RESULT_NETWORK_UNAVAILABLE');
        require((generic || isVideo(copy)) && plain(binding) && Object.keys(binding).length === 3
          && CHAT.test(binding.url) && MID.test(binding.question_id) && (MID.test(binding.answer_id) || generic && binding.answer_id === null)
          && binding.question_id !== binding.answer_id && Number.isSafeInteger(deadline)
          && Date.now() < deadline && deadline <= Date.now() + 65000, 'DAILY_VIDEO_RECHECK_INVALID');
        const signature = JSON.stringify([copy, binding]);
        require(!resultCheck || Boolean(resultCheck.imageOutput)===imageOutput,'DAILY_IMAGE_BINDING_CHANGED');
        if (generic && resultCheck && resultCheck.answerId === null && binding.answer_id !== null
          && same(resultCheck.job,copy) && resultCheck.chatUrl === binding.url && resultCheck.questionId === binding.question_id) {
          resultCheck.answerId=binding.answer_id;resultCheck.signature=signature;
        }
        require(!resultCheck || resultCheck.signature === signature, 'DAILY_VIDEO_BINDING_CHANGED');
        if (!resultCheck) {
          resultCheck = {signature, job:copy, chatUrl:binding.url, questionId:binding.question_id,
            answerId:binding.answer_id, phase:'RECHECK', clicked:true, recovery:true,
            panelOpening:false, intervened:false,imageOutput};
          for (const type of events) doc.addEventListener(type, recheckIntervention, true);
        }
        const state = resultCheck;
        require(!state.intervened, 'DAILY_PAGE_USER_INTERVENTION');
        if (!generic) require(!state.headAttempted, 'DAILY_VIDEO_LINK_ALREADY_ATTEMPTED');
        const p = page(state, {observing:true}), rows = resultRows(p,state);
        // A Stop control is allowed only as an incomplete observation. Empty
        // composer/native input and exact posted references remain required.
        empty({...p,busy:false}); currentNotices(p);
        require(rows.length >= 1 && rows.length <= 2 && rows[0].id === binding.question_id
          && rowRole(rows[0]) === 'user'
          && (binding.answer_id === null || rows[1]?.id === binding.answer_id)
          && rows[0].getAttribute('data-complete') === 'true'
          && display(bodyText(rows[0])) === display(copy.question), 'DAILY_VIDEO_BINDING_CHANGED');
        require(postedFiles(rows[0], copy), 'DAILY_PAGE_POSTED_FILES_MISSING');
        if (!rows[1]) return {ok:true,read_only:true,complete:false,binding};
        require(rowRole(rows[1]) === 'assistant' && MID.test(rows[1].id) && rows[1].id !== rows[0].id, 'DAILY_PAGE_ANSWER_ASSOCIATION_INVALID');
        require(!list(rows[1],'button').some(node=>visible(node)&&node.getAttribute('aria-label')==='Retry'),
          'DAILY_PAGE_UPSTREAM_FAILED');
        const candidateBinding = {...binding,answer_id:rows[1].id};
        const names = classes(rows[1], 'BotHeader_name__').filter(visible);
        require(names.length <= 1 && (names.length === 0 && copy.model.profile === 'nano'
          || names.length === 1 && names[0].textContent.trim() === copy.model.label), 'DAILY_PAGE_MODEL_CHANGED');
        if (generic && binding.answer_id === null) return {ok:true,read_only:true,complete:false,binding:candidateBinding};
        if (p.busy || rows[1].getAttribute('data-complete') !== 'true')
          return {ok:true, read_only:true, complete:false};
        if (generic && !isVideo(copy)) {
          for (const label of [p.labels.copy,p.labels.follow]) {
            const controls=list(rows[1],`button[aria-label="${label}"]`);
            if(controls.length!==1||disabled(controls[0]))return {ok:true,read_only:true,complete:false,binding};
          }
          if (isImage(copy)) {
            const media=inspectDailyImages(rows[1],visible);
            require(!state.images || same(state.images,media.images),'DAILY_IMAGE_SOURCE_CHANGED');
            if(media.ready)state.images=media.images;
            return {ok:true,read_only:true,complete:media.ready,binding,result_type:'images',images:media.images};
          }
          const answer=bodyText(rows[1]);
          return {ok:true,read_only:true,complete:Boolean(answer.trim()),binding,answer};
        }
        const media = observeSubmittedVideo(state, rows[0], rows[1]);
        if (!media.ready) {
          if (media.player && !state.videoRevealed) {
            require(typeof media.player.scrollIntoView === 'function', 'DAILY_VIDEO_LOAD_UNAVAILABLE');
            state.videoRevealed = true;
            own(() => media.player.scrollIntoView({block:'nearest',inline:'nearest'}));
          }
          return {ok:true, read_only:true, complete:false};
        }
        const video = Object.fromEntries(['source','mime','width','height','duration'].map(key=>[key,media[key]]));
        require(!state.video || same(state.video,video),'DAILY_VIDEO_SOURCE_CHANGED');
        state.video = video;
        if (generic && state.cachedLink && (state.cachedLink.available===false
          || Date.now()-state.cachedLink.checked_at_ms>=0 && Date.now()-state.cachedLink.checked_at_ms<20000)) return state.cachedLink;
        state.headAttempted = true;
        const inspect = () => {
          require(Date.now() < deadline, 'DAILY_VIDEO_RECHECK_EXPIRED');
          require(!state.intervened, 'DAILY_PAGE_USER_INTERVENTION');
          return checkedVideo(state);
        };
        const link = await inspectDailyVideoLink({window:win, inspect});
        if (!generic) require(link.available === true, 'DAILY_VIDEO_RECHECK_LINK_UNAVAILABLE');
        const draftId=copy.model.profile==='seedance-25-el-video-v2'&&copy.parameters.draft==='draft'
          ?seedanceDraftId(bodyText(rows[1])):null;
        const result = {ok:true, read_only:true, complete:true, ...link, binding,
          ...(draftId?{draft_id:draftId}:{}),
          video:{mime:media.mime,width:media.width,height:media.height,duration:media.duration}};
        if(generic){state.cachedLink=result;state.linkUnavailable=link.available===false;}
        return result;
      } catch (error) { return {ok:false, code:error.dailyCode ?? 'DAILY_VIDEO_RECHECK_FAILED'}; }
    },
    async resultImage(job,action,args) {
      try {
        const state=resultCheck;
        require(state && same(state.job,jobCopy(job)) && isImage(state.job),'DAILY_IMAGE_BINDING_CHANGED');
        if(action==='abort'){await state.imageDownload?.abort();return {ok:true};}
        const media=checkedImages(state);
        if(action==='retry'){
          require(Number.isSafeInteger(args.position) && args.position>=0 && sameImage(args.image,media.images[args.position])
            && (!state.imageDownload || ['FAILED','ENDED'].includes(state.imageDownload.state)), 'DAILY_IMAGE_READ_STILL_ACTIVE');
          state.imageDownload=null;state.imageLinkPositions?.delete(args.position);
          return {ok:true,read_only:true};
        }
        if(action==='open' || action==='link'){
          require(Number.isSafeInteger(args.position) && args.position>=0 && args.position<media.images.length
            && sameImage(args.image,media.images[args.position]),'DAILY_IMAGE_SOURCE_CHANGED');
          if(action==='link'){
            state.imageLinkPositions??=new Set();
            require(!state.imageLinkPositions.has(args.position),'DAILY_IMAGE_LINK_ALREADY_ATTEMPTED');
            state.imageLinkPositions.add(args.position);
            const inspect=()=>({ready:true,...checkedImages(state).images[args.position]});
            return {ok:true,proof:await inspectDailyImageLink({window:win,inspect})};
          }
          require(!state.imageDownload || state.imageDownload.state==='ENDED'
            && args.position>state.imagePosition,'DAILY_IMAGE_DOWNLOAD_ALREADY_ATTEMPTED');
          state.imagePosition=args.position;
          state.imageDownload=new DailyImageDownload({window:win,chunkBytes:args.chunk_bytes,inspect:()=>{
            const checked=checkedImages(state);return {ready:true,...checked.images[state.imagePosition]};
          }});
          return {ok:true,...await state.imageDownload.open()};
        }
        require(action==='read' && state.imageDownload,'DAILY_IMAGE_DOWNLOAD_NOT_READY');
        return {ok:true,...await state.imageDownload.next(args.offset)};
      } catch(error){return {ok:false,code:error.dailyCode??'DAILY_IMAGE_DOWNLOAD_FAILED'};}
    },
    async resultVideo(job, action, offset, chunkBytes) {
      try {
        const state=resultCheck;
        require(state && same(state.job,jobCopy(job)), 'DAILY_VIDEO_BINDING_CHANGED');
        if(action==='abort'){await state.videoDownload?.abort();return {ok:true};}
        require(isVideo(state.job) && state.linkUnavailable===true
          && state.video && !state.intervened, 'DAILY_VIDEO_BINDING_CHANGED');
        if(action==='open'){
          require(!state.videoDownload,'DAILY_VIDEO_DOWNLOAD_ALREADY_ATTEMPTED');
          checkedVideo(state);
          state.videoDownload=new DailyVideoDownload({window:win,chunkBytes,inspect:()=>checkedVideo(state)});
          return {ok:true,...await state.videoDownload.open()};
        }
        require(action==='read' && state.videoDownload,'DAILY_VIDEO_DOWNLOAD_NOT_READY');
        return {ok:true,...await state.videoDownload.next(offset)};
      } catch(error){return {ok:false,code:error.dailyCode??'DAILY_VIDEO_DOWNLOAD_FAILED'};}
    },
    async recheckClose(job, binding) {
      try {
        require(resultCheck && JSON.stringify(resultCheck.job) === JSON.stringify(jobCopy(job))
          && resultCheck.chatUrl === binding.url && resultCheck.questionId === binding.question_id
          && resultCheck.answerId === binding.answer_id, 'DAILY_VIDEO_BINDING_CHANGED');
        require(!resultCheck.intervened, 'DAILY_PAGE_USER_INTERVENTION');
        require(!resultCheck.videoDownload || ['ENDED','FAILED'].includes(resultCheck.videoDownload.state),
          'DAILY_VIDEO_DOWNLOAD_ACTIVE');
        require(!resultCheck.imageDownload || ['ENDED','FAILED'].includes(resultCheck.imageDownload.state),
          'DAILY_IMAGE_DOWNLOAD_ACTIVE');
        const p = page(resultCheck, {observing:true}), rows = resultRows(p,resultCheck);
        empty({...p,busy:false}); currentNotices(p);
        require(rows.length >= 1 && rows.length <= 2 && rows[0].id === binding.question_id
          && (binding.answer_id === null || rows[1]?.id === binding.answer_id)
          && rowRole(rows[0]) === 'user' && (!rows[1] || rowRole(rows[1]) === 'assistant')
          && display(bodyText(rows[0])) === display(resultCheck.job.question)
          && postedFiles(rows[0], resultCheck.job), 'DAILY_VIDEO_BINDING_CHANGED');
        if (resultCheck.headAttempted) checkedVideo(resultCheck);
        return {ok:true, read_only:true, close_safe:true};
      } catch (error) { return {ok:false, code:error.dailyCode ?? 'DAILY_VIDEO_RECHECK_FAILED'}; }
    },
    async verifyVideoClose(job, binding) { return invoke(job, state => {
      require(state.clicked && !state.videoDownload, 'DAILY_VIDEO_BINDING_CHANGED');
      const p = page(state, {observing:true}), rows = afterAnchor(p, state.job);
      empty({...p,busy:false}); currentNotices(p);
      require(loc.href === binding.url && rows.length === 2 && rows[0].id === binding.question_id
        && rows[1].id === binding.answer_id && rowRole(rows[0]) === 'user' && rowRole(rows[1]) === 'assistant'
        && rows[0].getAttribute('data-complete') === 'true'
        && display(bodyText(rows[0])) === display(state.job.question)
        && postedFiles(rows[0], state.job), 'DAILY_VIDEO_BINDING_CHANGED');
      return {ok:true, close_safe:true, page_cleanup_verified:false};
    }); },
    async recoverVideo(job, binding, linkOnly = false) {
      try {
        require(!active && !inspectionBusy, 'DAILY_PAGE_ALREADY_IN_USE');
        const copy = jobCopy(job), signature = JSON.stringify(copy);
        require(isVideo(copy) && plain(binding) && Object.keys(binding).length === 3
          && CHAT.test(binding.url) && MID.test(binding.question_id) && MID.test(binding.answer_id)
          && binding.question_id !== binding.answer_id, 'DAILY_VIDEO_RECOVERY_BINDING_INVALID');
        const candidate = {job:copy, signature, phase:'COMPLETE', clicked:true, recovery:true, linkReview:linkOnly,
          chatUrl:binding.url, questionId:binding.question_id, answerId:binding.answer_id,
          intervened:false, panelOpening:false};
        const p = page(candidate, {observing:true});
        empty(p); currentNotices(p);
        const rows = linkOnly ? p.rows.slice(-2) : afterAnchor(p, copy);
        require(rows.length === 2 && rows[1].id === binding.answer_id, 'DAILY_VIDEO_BINDING_CHANGED');
        const media = inspectDailyVideoResult(rows[1], visible,copy);
        require(media.ready, 'DAILY_VIDEO_RESULT_UNVERIFIED');
        candidate.video = Object.fromEntries(['source','mime','width','height','duration'].map(k=>[k,media[k]]));
        checkedVideo(candidate);
        active = candidate;
        for (const type of events) doc.addEventListener(type, intervention, true);
        return {ok:true, code:'DAILY_VIDEO_RECOVERY_BOUND', read_only:true};
      } catch (error) { return {ok:false, code:error.dailyCode ?? 'DAILY_VIDEO_RECOVERY_BINDING_INVALID'}; }
    },
    async recoveryCleanup(job, beforeHead = false) { return invoke(job, state => {
      require(!beforeHead || state.linkReview && !state.videoLinkAttempted, 'DAILY_VIDEO_LINK_CHECK_STARTED');
      require(state.recovery && (!state.videoDownload || ['ENDED','FAILED'].includes(state.videoDownload.state)),
        'DAILY_VIDEO_DOWNLOAD_ACTIVE');
      // Read-only release. A foreign draft, attachment or changed result is
      // never cleared just because this recovery owns the old task number.
      checkedVideo(state);
      for (const type of events) doc.removeEventListener(type, intervention, true);
      active = null;
      return {ok:true, code:'DAILY_PAGE_CLEANED', cleaned:true};
    }); },
    async inspectExistingVideo(binding, deadline) {
      // Observation of an existing result, driven by the worker's deadline.
      // It may reveal this bound player once, never adopt a business job,
      // grant a submit permit or call any composer/cleanup operation.
      let download = null;
      const interrupted = {value: false};
      const onInput = event => { if (event.isTrusted) interrupted.value = true; };
      try {
        require(!active && !inspectionBusy && plain(binding) && Object.keys(binding).length === 4
          && CHAT.test(binding.url) && MID.test(binding.question_id) && MID.test(binding.answer_id)
          && binding.question_id !== binding.answer_id && text(binding.question, 20000)
          && Number.isSafeInteger(deadline) && Date.now() < deadline && deadline <= Date.now() + 60000,
        'DAILY_VIDEO_INSPECTION_INVALID');
        const frozen = structuredClone(binding), identity = JSON.stringify(frozen);
        require(!inspectedResults.has(identity), 'DAILY_VIDEO_DOWNLOAD_ALREADY_ATTEMPTED');
        const state = {job: {target_url: frozen.url, model: {label: 'Gemini-Omni-1.1-Flash'}},
          panelOpening: false, intervened: false};
        const inspect = () => {
          require(!active && !interrupted.value && Date.now() < deadline, 'DAILY_VIDEO_INSPECTION_STOPPED');
          const p = page(state);
          empty(p); currentNotices(p);
          require(p.rows.length === 2 && p.rows[0].id === frozen.question_id && p.rows[1].id === frozen.answer_id
            && rowRole(p.rows[0]) === 'user' && rowRole(p.rows[1]) === 'assistant'
            && p.rows[0].getAttribute('data-complete') === 'true'
            && display(bodyText(p.rows[0])) === display(frozen.question), 'DAILY_VIDEO_BINDING_CHANGED');
          const names = classes(p.rows[1], 'BotHeader_name__').filter(visible);
          require(names.length === 1 && names[0].textContent.trim() === 'Gemini-Omni-1.1-Flash',
            'DAILY_PAGE_MODEL_CHANGED');
          return inspectDailyVideoResult(p.rows[1], visible);
        };
        const media = inspect();
        if (!media.ready) {
          require(['file_preview','player_mounting','placeholder','media_loading'].includes(media.loading_stage),
            'DAILY_VIDEO_RESULT_UNVERIFIED');
          if (media.player && !revealedResults.has(identity)) {
            require(typeof media.player.scrollIntoView === 'function', 'DAILY_VIDEO_LOAD_UNAVAILABLE');
            revealedResults.add(identity);
            own(() => media.player.scrollIntoView({block: 'nearest', inline: 'nearest'}));
          }
          return {ok: true, code: 'DAILY_VIDEO_EXISTING_RESULT_PENDING', loading_stage: media.loading_stage,
            reveal_count: Number(revealedResults.has(identity))};
        }
        inspectedResults.add(identity);
        inspectionBusy = true;
        for (const event of events) doc.addEventListener(event, onInput, true);
        download = new DailyVideoDownload({inspect, window: win});
        const opened = await download.open();
        let offset = 0, chunks = 0;
        while (true) {
          const frame = await download.next(offset);
          if (frame.done) break;
          offset = frame.size; chunks++;
          // Bytes are deliberately discarded here, never returned as a task
          // result, stored as a file or sent to the business Host.
        }
        inspect();
        return {ok: true, code: 'DAILY_VIDEO_EXISTING_RESULT_READ', bytes: offset, chunks,
          declared_size: opened.declared_size, width: media.width, height: media.height,
          duration: media.duration, mime: media.mime, byob: true, complete: true,
          reveal_count: Number(revealedResults.has(identity))};
      } catch (error) {
        await download?.abort();
        return {ok: false, code: error.dailyCode ?? 'DAILY_VIDEO_INSPECTION_FAILED'};
      } finally {
        for (const event of events) doc.removeEventListener(event, onInput, true);
        if (download) inspectionBusy = false;
      }
    },
    async verifyUnbound(job) {
      try {
        require(!inspectionBusy && !resultCheck, 'DAILY_PAGE_TASK_BUSY');
        // Read-only geometry/history proof does not validate or dispatch the
        // rejected question. Never normalize it into an executable job.
        const copy = jobCopy({...job, question:'Read-only preparation cleanup.'});
        if (active) {
          require(active.signature === JSON.stringify(jobCopy(job)) && active.phase === 'INSPECTED'
            && !active.clicked && !active.filesAttempted && !active.panelOpening && !active.ownsText,
          'DAILY_PREBIND_PAGE_CHANGED');
        }
        const state = active ?? {job:copy,phase:'INSPECTED',clicked:false,panelOpening:false,intervened:false};
        const p = page(state);
        afterAnchor(p, copy, true); empty(p); currentNotices(p);
        require(disabled(p.send), 'DAILY_PREBIND_PAGE_CHANGED');
        if (active) for (const type of events) doc.removeEventListener(type, intervention, true);
        active = null;
        return {ok:true,code:'DAILY_PREBIND_EMPTY_VERIFIED',empty:true,read_only:true};
      } catch(error) {return {ok:false,code:error.dailyCode ?? 'DAILY_PREBIND_PAGE_UNVERIFIED'};}
    },
    async inspect(job) {
      try {
        require(!inspectionBusy, 'DAILY_PAGE_TASK_BUSY');
        const copy = jobCopy(job), signature = JSON.stringify(copy);
        if (active) {
          require(active.signature === signature, 'DAILY_PAGE_TASK_BUSY');
          page(active);
          return {ok: true, code: 'DAILY_PAGE_INSPECTED'};
        }
        const candidate = {job: JSON.parse(signature), signature, phase: 'INSPECTED', clicked: false,
          filesAttempted: false, filesAssigned: false, panelOpening: false, panel: null,
          parametersVerified: false, intervened: false, removed: new WeakSet(), chatUrl: null, questionId: null};
        const p = page(candidate);
        afterAnchor(p, copy, true);
        empty(p);
        currentNotices(p);
        active = candidate;
        for (const type of events) doc.addEventListener(type, intervention, true);
        return {ok: true, code: 'DAILY_PAGE_INSPECTED', target_url: copy.target_url};
      } catch (error) { return {ok: false, code: error.dailyCode ?? 'DAILY_PAGE_DOM_CHANGED'}; }
    },
    async prepare(job) { return invoke(job, state => {
      const p = page(state, {preparing: true});
      afterAnchor(p, state.job, true);
      require(['INSPECTED', 'PARAM_OPENING', 'PARAM_VERIFYING', 'PARAM_CLOSING', 'PREPARED'].includes(state.phase), 'DAILY_PAGE_ALREADY_PREPARED');
      empty(p);
      if (state.phase === 'PREPARED') return {ok: true, code: 'DAILY_PAGE_PREPARED', prepared: true, parameters: {...state.job.parameters}};
      if (state.job.model.profile === 'candidate') {
        state.parametersVerified = true; state.phase = 'PREPARED';
        return {ok: true, code: 'DAILY_PAGE_PREPARED', prepared: true, parameters: {}};
      }
      if (state.phase === 'INSPECTED') {
        const openers = list(p.main, `button[aria-label="${p.labels.additional}"]`).filter(visible);
        require(openers.length === 1 && !disabled(openers[0]), 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
        state.opener = openers[0]; state.panelOpening = true; state.phase = 'PARAM_OPENING';
        state.popoverTrigger = state.opener.getAttribute('data-state') === 'closed'
          && state.opener.getAttribute('aria-expanded') === 'false' && state.opener.getAttribute('data-action') === 'open'
          ? popoverTrigger(state.opener) : null;
        own(() => state.opener.click());
        page(state, {preparing: true});
      }
      if (state.phase === 'PARAM_OPENING') {
        if (!state.panel || (state.responsiveId && !visible(state.panel))
          || (state.panel.getAttribute('data-status') === 'initial' && !ownedAnimatedPopover(state, state.panel))) {
          return {ok: true, code: 'DAILY_PAGE_PARAMETERS_PENDING', prepared: false,
            pending_reason: state.panel ? 'panel_initial' : 'panel_absent'};
        }
        if (isSeedance(state.job)) {
          if (!seedanceStep(state)) return {ok:true,code:'DAILY_PAGE_PARAMETERS_PENDING',prepared:false,pending_reason:'parameter_readback'};
          state.parametersVerified=true;state.phase='PARAM_CLOSING';closePanel(state);
        } else for (const key of Object.keys(state.job.parameters)) {
          // A previous change may replace sibling controls during a render.
          const control = panelControls(state)[key], wanted = state.job.parameters[key];
          own(() => setParameter(state, key, control, wanted));
        }
        if (!isSeedance(state.job)) state.phase = 'PARAM_VERIFYING';
        // The native setter's immediate value does not prove that the page's
        // event handlers retained it. Read back on the next Host polling call.
        return {ok: true, code: 'DAILY_PAGE_PARAMETERS_PENDING', prepared: false, pending_reason: 'parameter_readback'};
      }
      if (state.phase === 'PARAM_VERIFYING') {
        page(state, {preparing: true});
        const current = panelControls(state);
        require(Object.keys(state.job.parameters).every(key => parameterValue(state, key, current[key])
          === state.job.parameters[key]), 'DAILY_PAGE_PARAMETERS_MISMATCH');
        state.parametersVerified = true; state.phase = 'PARAM_CLOSING';
        closePanel(state);
      }
      const final = page(state, {preparing: true});
      if (panelPending(state) || final.backgroundBlocked) {
        return {ok: true, code: 'DAILY_PAGE_PARAMETERS_PENDING', prepared: false, pending_reason: 'panel_closing'};
      }
      require(state.opener?.isConnected && state.opener.getAttribute('aria-expanded') !== 'true', 'DAILY_PAGE_PARAMETERS_MISMATCH');
      page(state); // Strict background/control checks before enabling any input.
      state.panelOpening = false; state.phase = 'PREPARED';
      return {ok: true, code: 'DAILY_PAGE_PREPARED', prepared: true, parameters: {...state.job.parameters}};
    }); },
    async setFiles(job, files) { return invoke(job, state => {
      require(state.phase === 'PREPARED' && !state.filesAttempted, 'DAILY_PAGE_SELECTION_ALREADY_ATTEMPTED');
      const p = page(state);
      afterAnchor(p, state.job, true); empty(p);
      require(Array.isArray(files) && files.length === state.job.files.length && files.length <= 5
        && same(metadata(files), expectedMetadata(state.job)), 'DAILY_PAGE_FILES_CHANGED');
      if (!files.length) { state.filesAssigned = true; return {ok: true, code: 'DAILY_PAGE_NO_FILES', files_assigned: true}; }
      require(p.fileInput && !disabled(p.fileInput) && (files.length === 1 || p.fileInput.multiple), 'DAILY_PAGE_FILE_CONTROL_UNAVAILABLE');
      const setter = Object.getOwnPropertyDescriptor(win.HTMLInputElement.prototype, 'files')?.set;
      require(setter && typeof win.DataTransfer === 'function', 'DAILY_PAGE_FILE_API_UNAVAILABLE');
      const transfer = new win.DataTransfer();
      for (const file of files) require(transfer.items.add(file) !== null, 'DAILY_PAGE_FILE_API_UNAVAILABLE');
      require(same(metadata(Array.from(transfer.files)), expectedMetadata(state.job)), 'DAILY_PAGE_FILES_CHANGED');
      state.filesAttempted = true;
      own(() => setter.call(p.fileInput, transfer.files));
      require(same(metadata(nativeFiles(p.fileInput)), expectedMetadata(state.job)), 'DAILY_PAGE_FILES_CHANGED');
      state.filesAssigned = true;
      own(() => { for (const type of ['input', 'change']) p.fileInput.dispatchEvent(new win.Event(type, {bubbles: true, composed: true})); });
      page(state);
      return {ok: true, code: 'DAILY_PAGE_FILES_ASSIGNED', files_assigned: true, upstream_accepted: false};
    }); },
    async fill(job) { return invoke(job, state => {
      require(state.phase === 'PREPARED' && state.parametersVerified, 'DAILY_PAGE_NOT_PREPARED');
      const p = page(state);
      afterAnchor(p, state.job, true);
      require(p.input.value === '' && !p.busy && (!state.job.files.length || state.filesAssigned), 'DAILY_PAGE_DRAFT_CHANGED');
      state.phase = 'FILLED'; state.ownsText = true;
      setText(p.input, state.job.question);
      page(state);
      return {ok: true, code: 'DAILY_PAGE_FILLED'};
    }); },
    async ready(job) { return invoke(job, state => readyState(state)); },
    async verifyParameters(job) { return invoke(job, state => {
      require((isVideo(state.job) || isImage(state.job)) && state.job.files.length > 0
        && ['READY', 'REFERENCE_PARAM_OPENING', 'REFERENCE_PARAM_CLOSING'].includes(state.phase),
      'DAILY_PAGE_NOT_PREPARED');
      if (state.phase === 'READY') {
        require(readyState(state).ready, 'DAILY_PAGE_FILES_CHANGED');
        const p = page(state), openers = list(p.main, `button[aria-label="${p.labels.additional}"]`).filter(visible);
        require(openers.length === 1 && !disabled(openers[0]), 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
        state.opener = openers[0]; state.panelOpening = true; state.referenceParametersVerified = false;
        state.seedanceStage = null;
        state.panel = null; state.popoverId = null; state.panelCloseClicked = false;
        state.responsiveId = null; state.responsiveRoot = null;
        state.popoverTrigger = state.opener.getAttribute('data-state') === 'closed'
          && state.opener.getAttribute('aria-expanded') === 'false' && state.opener.getAttribute('data-action') === 'open'
          ? popoverTrigger(state.opener) : null;
        state.phase = 'REFERENCE_PARAM_OPENING';
        own(() => state.opener.click());
      }
      const p = page(state, {preparing: true});
      afterAnchor(p, state.job, true);
      require(!p.busy && p.input.value === state.job.question, 'DAILY_PAGE_DRAFT_CHANGED');
      require(same(cardsMetadata(p).map(card => card.name), state.job.files.map(file => file.name)),
        'DAILY_PAGE_FILES_CHANGED');
      if (state.phase === 'REFERENCE_PARAM_OPENING') {
        if (!state.panel || (state.responsiveId && !visible(state.panel))
          || (state.panel.getAttribute('data-status') === 'initial' && !ownedAnimatedPopover(state, state.panel))) {
          return {ok: true, verified: false, pending_reason: state.panel ? 'panel_initial' : 'panel_absent'};
        }
        // Read only: uploading must not silently change the frozen task mode.
        // Reapplying a different mode here could reinterpret an accepted image.
        if (isSeedance(state.job)) {
          if (!seedanceStep(state,true)) return {ok:true,verified:false,pending_reason:'parameter_readback'};
        } else {
          const controls = panelControls(state);
          require(Object.keys(state.job.parameters).every(key => parameterValue(state, key, controls[key])
            === state.job.parameters[key]), 'DAILY_PAGE_PARAMETERS_MISMATCH');
        }
        state.phase = 'REFERENCE_PARAM_CLOSING'; closePanel(state);
      }
      const final = page(state, {preparing: true});
      if (panelPending(state) || final.backgroundBlocked) return {ok: true, verified: false, pending_reason: 'panel_closing'};
      require(state.opener?.isConnected && state.opener.getAttribute('aria-expanded') !== 'true', 'DAILY_PAGE_PARAMETERS_MISMATCH');
      state.panelOpening = false; state.phase = 'FILLED';
      require(readyState(state).ready, 'DAILY_PAGE_FILES_CHANGED');
      state.referenceParametersVerified = true;
      return {ok: true, code: 'DAILY_PAGE_REFERENCE_PARAMETERS_VERIFIED', verified: true, parameters: {...state.job.parameters}};
    }); },
    async submit(job) { return invoke(job, state => {
      require(state.phase === 'READY' && !state.clicked, 'DAILY_PAGE_SUBMIT_ALREADY_ATTEMPTED');
      require(!(isVideo(state.job) || isImage(state.job)) || !state.job.files.length || state.referenceParametersVerified,
        'DAILY_PAGE_REFERENCE_PARAMETERS_UNVERIFIED');
      const ready = readyState(state);
      if (!ready.ready) return {...ready, clicked: false};
      const p = page(state);
      state.clicked = true; state.phase = 'SUBMIT_INTENT';
      // The setter/click may take effect even if it throws. Never undo the
      // latch, click Retry, repeat submit(), or infer "not submitted" here.
      own(() => p.send.click());
      return {ok: true, code: 'DAILY_PAGE_CLICKED', clicked: true};
    }); },
    async observe(job) { return invoke(job, state => {
      require(win.navigator?.onLine !== false,'DAILY_RESULT_NETWORK_UNAVAILABLE');
      require(state.clicked, 'DAILY_PAGE_NO_SUBMIT_INTENT');
      const p = page(state, {observing: true}), rows = afterAnchor(p, state.job);
      if (!rows.length) return {ok: true, code: 'DAILY_PAGE_PENDING', submitted: false, complete: false};
      require(rows.length <= 2 && rowRole(rows[0]) === 'user', 'DAILY_PAGE_ANSWER_ASSOCIATION_INVALID');
      const user = rows[0];
      // Poe can reject an optimistic question without rendering a Retry
      // button. This is the observed footer, not text inside a user message.
      require(!classes(user, 'Message_rightSideOptimisticFooter__').some(node => visible(node)
        && node.getAttribute('data-visible') === 'true' && node.getAttribute('data-error') === 'true'),
      'DAILY_PAGE_SUBMISSION_FAILED');
      require(!list(user, 'button').some(node => visible(node) && (node.getAttribute('aria-label') === 'Retry'
        || node.textContent.trim() === 'Retry')), 'DAILY_PAGE_SUBMISSION_FAILED');
      if (user.getAttribute('data-complete') !== 'true' || !CHAT.test(loc.href)) {
        return {ok: true, code: 'DAILY_PAGE_PENDING', submitted: false, complete: false};
      }
      require(display(bodyText(user)) === display(state.job.question), 'DAILY_PAGE_QUESTION_CHANGED');
      require(!state.questionId || state.questionId === user.id, 'DAILY_PAGE_QUESTION_CHANGED');
      state.chatUrl = loc.href;
      const proof = {ok: true, code: 'DAILY_PAGE_SUBMITTED', submitted: true, complete: false,
        chat_url: state.chatUrl, question_id: user.id};
      const answer = rows[1];
      require(!answer || !list(answer,'button').some(node=>visible(node)&&node.getAttribute('aria-label')==='Retry'),
        'DAILY_PAGE_UPSTREAM_FAILED');
      let filesMatch;
      try { filesMatch = postedFiles(user, state.job); }
      catch (error) { return {...proof, ok: false, code: error.dailyCode ?? 'DAILY_PAGE_POSTED_FILES_UNVERIFIED'}; }
      if (!filesMatch) {
        return answer?.getAttribute('data-complete') === 'true' && !p.busy
          ? {...proof, ok: false, code: 'DAILY_PAGE_POSTED_FILES_MISSING'}
          : {...proof, pending_reason: 'posted_files_unconfirmed'};
      }
      if (!answer || answer.getAttribute('data-complete') !== 'true' || p.busy) {
        if (answer) {
          require(rowRole(answer) === 'assistant' && answer.id !== user.id, 'DAILY_PAGE_ANSWER_ASSOCIATION_INVALID');
          const names = classes(answer, 'BotHeader_name__').filter(visible);
          require(names.length <= 1 && (names.length === 0 && state.job.model.profile === 'nano'
            || names.length === 1 && names[0].textContent.trim() === state.job.model.label), 'DAILY_PAGE_MODEL_CHANGED');
          // A candidate for cross-document observation, not canonical stored
          // submission evidence. The worker requires a sustained same pair.
          return {...proof, pending_reason:isVideo(state.job)?'video_generating':'generating', pending_answer_id:answer.id};
        }
        return proof;
      }
      require(rowRole(answer) === 'assistant' && answer.id !== user.id, 'DAILY_PAGE_ANSWER_ASSOCIATION_INVALID');
      const names = classes(answer, 'BotHeader_name__').filter(visible);
      require(names.length <= 1 && (names.length === 0 || names[0].textContent.trim() === state.job.model.label)
        && (state.job.model.profile === 'nano' || names.length === 1), 'DAILY_PAGE_MODEL_CHANGED');
      for (const label of [p.labels.copy, p.labels.follow]) {
        const controls = list(answer, `button[aria-label="${label}"]`);
        if (controls.length !== 1 || disabled(controls[0])) return proof;
      }
      if (isVideo(state.job)) {
        const media = observeSubmittedVideo(state, user, answer);
        if (!media.ready) {
          // The observed player is lazy-loaded on entering the viewport. This
          // scroll reveals only the bound result; it does not play or resend.
          if (media.player && !state.videoRevealed) {
            require(typeof media.player.scrollIntoView === 'function', 'DAILY_VIDEO_LOAD_UNAVAILABLE');
            state.videoRevealed = true;
            own(() => media.player.scrollIntoView({block: 'nearest', inline: 'nearest'}));
          }
          return {...proof, pending_reason: 'video_loading'};
        }
        const video = {source: media.source, mime: media.mime, width: media.width,
          height: media.height, duration: media.duration};
        require(!state.video || same(state.video, video), 'DAILY_VIDEO_SOURCE_CHANGED');
        require(!state.answerId || state.answerId === answer.id, 'DAILY_PAGE_ANSWER_CHANGED');
        state.video = video; state.questionId = user.id; state.answerId = answer.id; state.phase = 'COMPLETE';
        // The resource URL never crosses into Native or a caller-supplied fetch.
        return {...proof, code: 'DAILY_PAGE_COMPLETE', complete: true, answer_id: answer.id,
          ...(state.job.model.profile==='seedance-25-el-video-v2'&&state.job.parameters.draft==='draft'
            ?{draft_id:seedanceDraftId(bodyText(answer))}:{}),
          result_type: 'video', video: {mime: media.mime, width: media.width, height: media.height, duration: media.duration}};
      }
      if (isImage(state.job)) {
        const media = inspectDailyImages(answer,visible);
        if (!media.ready) return {...proof,pending_reason:'images_loading'};
        require(!state.images || same(state.images,media.images), 'DAILY_IMAGE_SOURCE_CHANGED');
        require(!state.answerId || state.answerId === answer.id, 'DAILY_PAGE_ANSWER_CHANGED');
        state.images=media.images;state.questionId=user.id;state.answerId=answer.id;state.phase='COMPLETE';
        return {...proof,code:'DAILY_PAGE_COMPLETE',complete:true,answer_id:answer.id,result_type:'images',images:media.images};
      }
      const body = bodyText(answer);
      if (!body.trim()) return proof;
      require(!state.answerId || state.answerId === answer.id, 'DAILY_PAGE_ANSWER_CHANGED');
      // Poe can mark an optimistic question complete before replacing its ID
      // with the server ID. Pin only alongside the completed associated answer.
      state.questionId = user.id; state.answerId = answer.id; state.phase = 'COMPLETE';
      return {...proof, code: 'DAILY_PAGE_COMPLETE', complete: true, answer_id: answer.id, answer: body};
    }); },
    async videoLink(job) { return invoke(job, async state => {
      require(state.phase === 'COMPLETE' && isVideo(state.job) && !state.videoDownload
        && !state.videoLinkAttempted, 'DAILY_VIDEO_LINK_ALREADY_ATTEMPTED');
      state.videoLinkAttempted = true;
      state.videoLink = await inspectDailyVideoLink({window:win, inspect:()=>checkedVideo(state)});
      return {ok:true, code:state.videoLink.available ? 'DAILY_VIDEO_LINK_READY' : 'DAILY_VIDEO_LINK_UNAVAILABLE',
        ...state.videoLink};
    }); },
    async videoOpen(job, chunkBytes) { return invoke(job, async state => {
      require(!state.linkReview && state.videoLink?.available !== true, 'DAILY_VIDEO_LINK_ONLY');
      require(isVideo(state.job) && state.phase === 'COMPLETE'
        && !state.videoDownload, 'DAILY_VIDEO_DOWNLOAD_ALREADY_ATTEMPTED');
      checkedVideo(state);
      state.videoDownload = new DailyVideoDownload({window: win, chunkBytes, inspect: () => checkedVideo(state)});
      return {ok: true, code: 'DAILY_VIDEO_DOWNLOAD_OPEN', ...await state.videoDownload.open()};
    }); },
    async videoRead(job, offset) { return invoke(job, async state => {
      require(state.videoDownload, 'DAILY_VIDEO_DOWNLOAD_NOT_READY');
      return {ok: true, code: 'DAILY_VIDEO_DOWNLOAD_FRAME', ...await state.videoDownload.next(offset)};
    }); },
    async videoAbort(job) { return invoke(job, async state => {
      await state.videoDownload?.abort();
      return {ok: true, code: 'DAILY_VIDEO_DOWNLOAD_ABORTED'};
    }, {cancelling: true}); },
    async cleanup(job) { return invoke(job, state => {
      require(!state.videoDownload || ['ENDED', 'FAILED'].includes(state.videoDownload.state),
        'DAILY_VIDEO_DOWNLOAD_ACTIVE');
      let p = page(state, {observing: state.clicked, cleanup: true});
      require(!p.busy, 'DAILY_PAGE_STILL_GENERATING');
      require(p.input.value === '' || (state.ownsText && p.input.value === state.job.question), 'DAILY_PAGE_FOREIGN_DRAFT');
      const cards = cardsMetadata(p);
      require((state.filesAttempted || cards.length === 0) && subset(cards, state.job.files, item => item.name),
        'DAILY_PAGE_FOREIGN_FILES');
      require(subset(metadata(nativeFiles(p.fileInput)), state.filesAttempted ? expectedMetadata(state.job) : []),
        'DAILY_PAGE_FOREIGN_FILES');
      state.phase = 'CLEANING';
      if (panelPending(state)) {
        closePanel(state);
        if (panelPending(state)) return {ok: true, code: 'DAILY_PAGE_CLEANUP_PENDING', cleaned: false, pending_reason: 'panel_closing'};
      }
      if (page(state, {observing: state.clicked, cleanup: true}).backgroundBlocked) {
        return {ok: true, code: 'DAILY_PAGE_CLEANUP_PENDING', cleaned: false, pending_reason: 'panel_closing'};
      }
      require(!state.panelOpening || (state.opener?.isConnected && state.opener.getAttribute('aria-expanded') !== 'true'),
        'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
      state.panelOpening = false;
      p = page(state, {observing: state.clicked});
      if (cards.length) {
        const card = cards[0];
        if (!state.removed.has(card.remove)) { state.removed.add(card.remove); own(() => card.remove.click()); }
        return {ok: true, code: 'DAILY_PAGE_CLEANUP_PENDING', cleaned: false, pending_reason: 'attachments'};
      }
      if (nativeFiles(p.fileInput).length) {
        const setter = Object.getOwnPropertyDescriptor(win.HTMLInputElement.prototype, 'files')?.set;
        require(setter && typeof win.DataTransfer === 'function', 'DAILY_PAGE_FILE_API_UNAVAILABLE');
        own(() => setter.call(p.fileInput, new win.DataTransfer().files));
      }
      if (p.input.value !== '') setText(p.input, '');
      const final = page(state, {observing: state.clicked, cleanup: true});
      const pending = final.input.value !== '' ? 'composer_value' : final.cards.length ? 'attachments'
        : nativeFiles(final.fileInput).length ? 'native_files'
        : final.wrapper.getAttribute('data-replicated-value') ? 'composer_mirror' : currentNotices(final) ? 'notice' : null;
      if (pending) {
        return {ok: true, code: 'DAILY_PAGE_CLEANUP_PENDING', cleaned: false, pending_reason: pending};
      }
      for (const type of events) doc.removeEventListener(type, intervention, true);
      active = null;
      return {ok: true, code: 'DAILY_PAGE_CLEANED', cleaned: true};
    }); },
  };
}
