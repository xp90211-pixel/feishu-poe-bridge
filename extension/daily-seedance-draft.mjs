// Only parse a labelled ID from the already-bound completed assistant result.
// Never use a task input, an arbitrary code block, or the account's last draft.
export function seedanceDraftId(text) {
  if(typeof text!=='string')return null;
  const ids=[...text.matchAll(/(?:\bDraft\s+ID|草稿\s*(?:ID|编号))\s*[:：]\s*[`"“]?([A-Za-z0-9_-]{1,128})(?![A-Za-z0-9_-])/giu)].map(m=>m[1]);
  return ids.length===1?ids[0]:null;
}
