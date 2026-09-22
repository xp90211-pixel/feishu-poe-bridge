import assert from "node:assert/strict";
import test from "node:test";
import {readFile} from "node:fs/promises";
import {isAllowedPoeUrl, inspectPoePage} from "../extension/diagnostics.mjs";

test("only exact HTTPS Poe origins pass", () => {
  for (const s of ["https://poe.com/Bot", "https://www.poe.com/"]) assert.equal(isAllowedPoeUrl(s), true);
  for (const s of ["https://poe.com.evil.test/", "http://poe.com/", "file:///tmp/a", "javascript:alert(1)",
    "https://user@poe.com/", "https://poe.com:8443/", "nonsense"]) assert.equal(isAllowedPoeUrl(s), false);
});
test("diagnostic never scans an unapproved origin", () => {
  globalThis.location = {protocol:"https:", hostname:"evil.test", port:""};
  globalThis.document = {querySelectorAll:()=>{throw new Error("must not read");}};
  assert.deepEqual(inspectPoePage(), {ok:false,code:"ORIGIN_REJECTED"});
});
test("diagnostic returns only bounded metadata and labels accept as hint", () => {
  globalThis.location = {protocol:"https:", hostname:"poe.com",port:"",origin:"https://poe.com"};
  globalThis.document = {querySelectorAll:s=>s==='input[type="file"]' ?
    Array.from({length:100},()=>({getAttribute:()=>"x".repeat(500),multiple:true})) : []};
  const r=inspectPoePage();
  assert.equal(r.fileInputHints.length,8);
  assert.equal(r.fileInputHints[0].acceptHint.length,120);
  assert.equal(r.mode,"read-only-diagnostic");
  assert.equal("messages" in r,false);assert.equal("cookie" in r,false);
});
test("manifest has minimal permissions and no web-accessible resources", async () => {
  const m=JSON.parse(await readFile(new URL('../extension/manifest.json',import.meta.url),'utf8'));
  // tabGroups is the sole new permission for the explicitly chosen UI.
  assert.deepEqual(m.permissions,["activeTab","scripting","nativeMessaging","storage","alarms","tabGroups"]);
  assert.equal(m.minimum_chrome_version,'132');
  assert.deepEqual(m.optional_host_permissions,["https://poe.com/*"]);
  assert.equal(m.manifest_version,3);assert.equal(m.host_permissions,undefined);
  assert.equal(m.web_accessible_resources,undefined);assert.equal(m.externally_connectable,undefined);
});
// Host identity and protocol checks complement the page-metadata tests below.
import {isValidHostResponse} from '../extension/diagnostics.mjs';

test('native reply requires version, success, exact nonce and diagnostic-only mode', () => {
  const valid = {v: 1, ok: true, nonce: 'test-nonce', mode: 'diagnostics-only', poe_send_enabled: false};
  assert.equal(isValidHostResponse(valid, 'test-nonce'), true);
  for (const change of [{v: 2}, {ok: false}, {nonce: 'replay'}, {mode: 'live'}, {poe_send_enabled: true}]) {
    assert.equal(isValidHostResponse({...valid, ...change}, 'test-nonce'), false);
  }
  assert.equal(isValidHostResponse(null, 'test-nonce'), false);
});
