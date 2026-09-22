// Local Native Messaging only: no DOM, network, browser navigation or Poe submission.
const HEX = /^[0-9a-f]{32}$/;
const TAG = /^[0-9a-f]{8}$/;
const JOB_KEYS = ['mode', 'task_id', 'lease', 'deadline_ms', 'question', 'bot_id', 'bot_label', 'session_tag', 'config_version'];

const exactKeys = (value, keys) => value !== null && typeof value === 'object' && !Array.isArray(value) &&
  Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));

export function validJob(job, now = Date.now()) {
  return exactKeys(job, JOB_KEYS) && job.mode === 'browser_mock' &&
    typeof job.task_id === 'string' && HEX.test(job.task_id) && typeof job.lease === 'string' && HEX.test(job.lease) &&
    Number.isSafeInteger(job.deadline_ms) && job.deadline_ms > now && job.deadline_ms <= now + 65000 &&
    typeof job.question === 'string' && job.question.length > 0 && Array.from(job.question).length <= 8000 &&
    ['mock-a', 'mock-b'].includes(job.bot_id) && typeof job.bot_label === 'string' &&
    Array.from(job.bot_label).length > 0 && Array.from(job.bot_label).length <= 120 &&
    typeof job.session_tag === 'string' && TAG.test(job.session_tag) &&
    Number.isInteger(job.config_version) && job.config_version >= 1 && job.config_version <= 2147483647;
}

export function mockResult(job) {
  return `[MOCK / 非 Poe 回答] ${job.bot_label}\n执行器：Chrome 扩展（Native Messaging）\n` +
    `会话 ${job.session_tag}；配置 V${job.config_version}\n已收到：${Array.from(job.question).slice(0, 500).join('')}`;
}

function failure(code) { return Object.assign(new Error(code), {code}); }

export class BrowserMockClient {
  constructor({connect, nonce = () => crypto.randomUUID(), clock = () => Date.now(),
    schedule = (fn, ms) => setTimeout(fn, ms), cancel = id => clearTimeout(id), timeout = 10000}) {
    Object.assign(this, {connect, nonce, clock, schedule, cancel, timeout});
    this.port = null;
    this.pending = null;
    this.timer = null;
    this.session = null;
    this.runId = null;
    this.completed = 0;
    this.state = 'stopped';
    this.code = 'NOT_CONNECTED';
    this.generation = 0;
    this.sequence = 0;
  }

  status() {
    return {ok: this.state === 'ready', state: this.state, code: this.code,
      mode: 'browser_mock', completed: this.completed, poe_send_enabled: false};
  }

  stop(code = 'STOPPED') {
    this.generation += 1;
    const port = this.port;
    this.port = null;
    if (this.timer !== null) this.cancel(this.timer);
    this.timer = null;
    if (this.pending) {
      this.cancel(this.pending.timer);
      this.pending.reject(failure(code));
      this.pending = null;
    }
    this.session = null;
    this.runId = null;
    this.state = code === 'STOPPED' ? 'stopped' : 'failed';
    this.code = code;
    if (port) {
      try { port.disconnect(); } catch { /* The host may already have exited. */ }
    }
    return this.status();
  }

  async start() {
    if (this.port) return this.status();
    const generation = ++this.generation;
    this.state = 'connecting';
    this.code = 'CONNECTING';
    this.completed = 0;
    this.sequence = 0;
    try {
      const port = this.connect();
      this.port = port;
      port.onMessage.addListener(message => { if (this.port === port) this.receive(message); });
      port.onDisconnect.addListener(() => { if (this.port === port) this.stop('HOST_DISCONNECTED'); });
      const reply = await this.request('hello');
      if (generation !== this.generation) return this.status();
      if (!exactKeys(reply, ['v', 'ok', 'nonce', 'seq', 'mode', 'poe_send_enabled', 'session', 'run_id']) ||
          typeof reply.session !== 'string' || !HEX.test(reply.session) || typeof reply.run_id !== 'string' || !HEX.test(reply.run_id)) {
        throw failure('INVALID_HOST_RESPONSE');
      }
      this.session = reply.session;
      this.runId = reply.run_id;
      this.state = 'ready';
      this.code = 'BROWSER_MOCK_READY';
      this.timer = this.schedule(() => { if (generation === this.generation) this.step(); }, 0);
      return this.status();
    } catch (error) {
      return generation === this.generation ? this.stop(error.code || 'CONNECT_FAILED') : this.status();
    }
  }

  request(action, body = {}) {
    if (!this.port || this.pending) return Promise.reject(failure('REQUEST_NOT_READY'));
    const nonce = this.nonce();
    const seq = ++this.sequence;
    const message = {v: 2, action, nonce, seq, ...(action === 'hello' ? {} : {session: this.session, run_id: this.runId}), ...body};
    return new Promise((resolve, reject) => {
      const timer = this.schedule(() => this.stop('HOST_REQUEST_TIMED_OUT'), this.timeout);
      this.pending = {nonce, seq, resolve, reject, timer};
      try { this.port.postMessage(message); }
      catch { this.stop('HOST_DISCONNECTED'); }
    });
  }

  receive(reply) {
    const pending = this.pending;
    if (!pending || !reply || reply.v !== 2 || reply.nonce !== pending.nonce || reply.seq !== pending.seq ||
        reply.mode !== 'browser_mock' || reply.poe_send_enabled !== false || typeof reply.ok !== 'boolean') {
      this.stop('INVALID_HOST_RESPONSE');
      return;
    }
    this.cancel(pending.timer);
    this.pending = null;
    if (reply.ok) pending.resolve(reply);
    else {
      const safe = typeof reply.code === 'string' && /^[A-Z][A-Z0-9_]{0,63}$/.test(reply.code) ? reply.code : 'HOST_REJECTED';
      pending.reject(failure(safe));
    }
  }

  async step() {
    this.timer = null;
    if (!this.port || this.state !== 'ready') return;
    const generation = this.generation;
    try {
      const reply = await this.request('claim');
      if (generation !== this.generation) return;
      if (!exactKeys(reply, ['v', 'ok', 'nonce', 'seq', 'mode', 'poe_send_enabled', 'job'])) throw failure('INVALID_HOST_RESPONSE');
      if (reply.job !== null) {
        if (!validJob(reply.job, this.clock())) throw failure('INVALID_MOCK_JOB');
        const job = reply.job;
        const result = await this.request('complete', {task_id: job.task_id, lease: job.lease, result: mockResult(job)});
        if (generation !== this.generation) return;
        if (!exactKeys(result, ['v', 'ok', 'nonce', 'seq', 'mode', 'poe_send_enabled', 'completed']) || result.completed !== true) {
          throw failure('INVALID_HOST_RESPONSE');
        }
        this.completed += 1;
      }
      if (this.port && this.state === 'ready') this.timer = this.schedule(() => {
        if (generation === this.generation) this.step();
      }, 1000);
    } catch (error) {
      if (generation === this.generation && this.state !== 'stopped') this.stop(error.code || 'BROWSER_MOCK_FAILED');
    }
  }
}
