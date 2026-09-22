// Self-contained ISOLATED-world action. Selectors were observed on 2026-09-07.
// No fetch, private page state, browser storage, arbitrary URLs, or script input.
export function poeDom(action, args) {
  const fail = code => ({ok:false,code});
  const ENTRY = 'https://poe.com/GPT-5.4-Nano';
  const QUESTION = '3+5 等于几？只回复数字，不要联网搜索。';
  const HEX = /^[0-9a-f]{32}$/;
  const CHAT = /^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/;
  const KEY = '__feishuPoeTextTestV1';
  try {
    if (location.href !== ENTRY && !CHAT.test(location.href)) return fail('POE_URL_REJECTED');
    if (!args || !HEX.test(args.task_id) || args.question !== QUESTION ||
        !['inspect','fill','ready','submit','observe','cancel'].includes(action)) return fail('POE_ACTION_REJECTED');
    const main = document.querySelector('main');
    // Poe keeps modal content mounted beneath display:none. Only that explicit
    // layout state proves a modal is closed; zero size/opacity alone is not proof.
    const closedModal = element => {
      for (let node=element;node;node=node.parentElement) {
        if (getComputedStyle(node).display === 'none') return true;
      }
      return false;
    };
    const modal = Array.from(document.querySelectorAll('[role="dialog"], [role="alertdialog"], [aria-modal="true"]'))
      .some(element=>!closedModal(element));
    // Challenge frames remain a hard stop, including invisible ones.
    if (!main || modal || document.querySelector('iframe[title*="captcha"], iframe[title*="challenge"]')) return fail('POE_PAGE_BLOCKED');
    const headings = main.querySelectorAll('h2');
    if (headings.length !== 1 || headings[0].textContent.trim() !== 'GPT-5.4-Nano') return fail('POE_BOT_NOT_CONFIRMED');
    const inputs = main.querySelectorAll('textarea[placeholder="Message"]');
    const buttons = main.querySelectorAll('button[aria-label="Send message"]');
    if (inputs.length !== 1 || buttons.length !== 1) return fail('POE_COMPOSER_NOT_READY');
    const input = inputs[0], send = buttons[0];
    const nodes = Array.from(main.querySelectorAll('.ChatMessage_chatMessage__xkgHx'));
    const blank = location.href === ENTRY && nodes.length === 0 &&
      Array.from(main.querySelectorAll('p')).some(p=>p.textContent.trim()==='New chat');
    let state = globalThis[KEY];
    if (action === 'cancel') {
      if (state?.taskId === args.task_id) state.phase = 'cancelled';
      return {ok:true,cancelled:true};
    }
    if (action === 'inspect') {
      if (!blank) return fail('POE_CHAT_NOT_EMPTY');
      if (input.value !== '') return fail('POE_DRAFT_NOT_EMPTY');
      if (state) return fail('POE_DOCUMENT_ALREADY_USED');
      return {ok:true,entry_url:ENTRY,empty_chat:true,empty_draft:true};
    }
    if (action === 'fill') {
      if (!blank || input.value !== '' || state) return fail('POE_PREPARE_CHANGED');
      // Only this extension's isolated-world state is used; never page internals.
      globalThis[KEY] = state = {taskId:args.task_id,phase:'filled',userId:null};
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value')?.set;
      if (!setter) return fail('POE_INPUT_UNSUPPORTED');
      setter.call(input,QUESTION);
      input.dispatchEvent(new Event('input',{bubbles:true}));
      input.dispatchEvent(new Event('change',{bubbles:true}));
      return {ok:input.value === QUESTION,code:input.value === QUESTION ? 'POE_DRAFT_READY' : 'POE_DRAFT_MISMATCH'};
    }
    if (!state || state.taskId !== args.task_id || state.phase === 'cancelled') return fail('POE_DOCUMENT_SESSION_LOST');
    if (action === 'ready' || action === 'submit') {
      if (state.phase !== 'filled' || !blank || input.value !== QUESTION) return fail('POE_PREPARE_CHANGED');
      if (action === 'ready') return {ok:true,entry_url:ENTRY,question:input.value,send_enabled:!send.disabled};
      if (send.disabled || !HEX.test(args.permit)) return fail('POE_SUBMIT_NOT_READY');
      // Write before click. Even a lost acknowledgement cannot cause a second click.
      state.phase = 'submit_intent';
      state.permit = args.permit;
      send.click();
      return {ok:true,clicked:true};
    }
    if (state.phase !== 'submit_intent') return fail('POE_NO_SUBMIT_INTENT');
    if (nodes.length > 2) return fail('POE_UNEXPECTED_MESSAGES');
    if (!nodes.length) return {ok:true,submitted:false,complete:false};
    const read = node => {
      const texts = node.querySelectorAll('.Message_selectableText__SQ8WH');
      const right = !!node.querySelector('.ChatMessage_rightSideMessageWrapper__r0roB');
      const left = !!node.querySelector('.Message_leftSideMessageBubble__VPdk6');
      const text = texts.length === 1 ? texts[0].textContent : null;
      if (text !== null && Array.from(text).length > 4500) throw new Error('POE_ANSWER_TOO_LONG');
      return {id:/^message-[1-9][0-9]{0,23}$/.test(node.id) ? node.id : null,
        role:right && !left ? 'user' : left && !right ? 'assistant' : 'unknown',text,
        complete:node.getAttribute('data-complete') === 'true',
        copy:!!node.querySelector('button[aria-label="Copy message"]:not([disabled])'),
        follow:!!node.querySelector('button[aria-label="Follow up"]:not([disabled])')};
    };
    const user = read(nodes[0]);
    if (user.role !== 'user' || user.text !== QUESTION) return fail('POE_QUESTION_MISMATCH');
    if (!user.id || !user.complete || !CHAT.test(location.href)) return {ok:true,submitted:false,complete:false};
    if (state.userId !== null && state.userId !== user.id) return fail('POE_QUESTION_ID_CHANGED');
    state.userId = user.id;
    const proof = {ok:true,submitted:true,chat_url:location.href,user_message_id:user.id,complete:false};
    if (nodes.length !== 2) return proof;
    const answer = read(nodes[1]);
    if (answer.role !== 'assistant' || answer.id === user.id) return fail('POE_ANSWER_ASSOCIATION_REJECTED');
    if (!answer.id || !answer.complete || !answer.copy || !answer.follow || !answer.text?.trim()) return proof;
    return {...proof,complete:true,assistant_message_id:answer.id,answer:answer.text,data_complete:true};
  } catch (error) {
    return fail(error?.message === 'POE_ANSWER_TOO_LONG' ? 'POE_ANSWER_TOO_LONG' : 'POE_DOM_CHANGED');
  }
}
