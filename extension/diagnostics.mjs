export function isAllowedPoeUrl(value) {
  try {
    const u = new URL(value);
    return u.protocol === "https:" && !u.port && !u.username && !u.password &&
      ["poe.com", "www.poe.com"].includes(u.hostname);
  } catch { return false; }
}

export function isValidHostResponse(result, nonce) {
  return Boolean(result && result.v === 1 && result.ok === true &&
    result.nonce === nonce && result.mode === 'diagnostics-only' &&
    result.poe_send_enabled === false);
}

// Serialized by chrome.scripting; keep it self-contained, with no closure state.
export function inspectPoePage() {
  if (location.protocol !== "https:" || location.port ||
      !["poe.com", "www.poe.com"].includes(location.hostname)) {
    return {ok: false, code: "ORIGIN_REJECTED"};
  }
  return {
    ok: true,
    mode: "read-only-diagnostic",
    origin: location.origin,
    textareas: document.querySelectorAll("textarea").length,
    editableElements: document.querySelectorAll('[contenteditable="true"]').length,
    fileInputHints: Array.from(document.querySelectorAll('input[type="file"]'))
      .slice(0, 8).map(el => ({
        acceptHint: (el.getAttribute("accept") || "").slice(0, 120),
        multipleHint: Boolean(el.multiple)
      })),
    warning: "accept 仅为页面提示；不是已验证的机器人附件能力。未读取聊天内容或登录凭据。"
  };
}
