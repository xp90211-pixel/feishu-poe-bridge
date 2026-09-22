// Explicit compiled whitelist. A registered candidate is not a verified model.
export const DEFAULT_TEXT_BOT='GPT-5.4-Nano';
export const MULTI_TEXT_CAPABILITY='poe_multi_text_v1';
export const TEXT_CHANNELS=Object.freeze([
  [DEFAULT_TEXT_BOT,DEFAULT_TEXT_BOT,true],
  ['Claude-Fable-5.1','Claude-Fable-5.1',false],
  ['Gemini-3.8-Flash','Gemini-3.8-Flash',false],
  ['Grok-4.6','Grok-4.6',false],
  ['muse-spark-1-1','Muse-Spark-1.1',false],
].map(([id,label,parameters])=>Object.freeze({id,label,url:'https://poe.com/'+id,parameters})));
export const textChannel=id=>TEXT_CHANNELS.find(channel=>channel.id===id);
export const validTextBotIds=ids=>Array.isArray(ids)&&ids.length>0&&ids.length<=TEXT_CHANNELS.length&&
  ids[0]===DEFAULT_TEXT_BOT&&new Set(ids).size===ids.length&&ids.every(id=>typeof id==='string'&&!!textChannel(id));
export const isTextChatUrl=url=>typeof url==='string'&&/^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/.test(url);
export const isTextUrl=(url,ids=[DEFAULT_TEXT_BOT])=>validTextBotIds(ids)&&
  (isTextChatUrl(url)||ids.some(id=>url===textChannel(id).url));
