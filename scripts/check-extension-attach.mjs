// Read-only compatibility diagnostic for the pinned official tool package.
// This never connects to a browser, starts one, or changes a target filter.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFile} from 'node:fs/promises';
import {classifyAttachSupport} from './extension-attach-support.mjs';

const packageUrl = new URL('../.local/chrome-devtools-mcp-1.9.0/node_modules/chrome-devtools-mcp/', import.meta.url);
const digest = value => createHash('sha256').update(value).digest('hex');
const base = {
  mode: 'offline_extension_attach_preflight',
  browser_started: false,
  browser_connected: false,
  live_attach_verified: false,
  poe_send_enabled: false,
  file_selection_enabled: false,
  tool_package_modified: false,
};

try {
  const packageText = await readFile(new URL('package.json', packageUrl), 'utf8');
  const version = JSON.parse(packageText).version;
  if (version !== '1.9.0') {
    console.log(JSON.stringify({...base, ok: false, code: 'ATTACH_PREFLIGHT_VERSION_UNRECOGNIZED', package_version: version}, null, 2));
    process.exitCode = 1;
  } else {
    const [indexSource, browserSource, urlSource, categorySource] = await Promise.all([
      readFile(new URL('build/src/index.js', packageUrl), 'utf8'),
      readFile(new URL('build/src/browser.js', packageUrl), 'utf8'),
      readFile(new URL('build/src/utils/url.js', packageUrl), 'utf8'),
      readFile(new URL('build/src/config/category-options.js', packageUrl), 'utf8'),
    ]);
    const connectedCalls = [...indexSource.matchAll(/await ensureBrowserConnected\(\{([\s\S]*?)\}\)/g)];
    const launchedCalls = [...indexSource.matchAll(/await ensureBrowserLaunched\(\{([\s\S]*?)\}\)/g)];
    assert.equal(connectedCalls.length, 1);
    assert.equal(launchedCalls.length, 1);
    const forwardPattern = /enableExtensions\s*:\s*this\.#serverArgs\.categoryExtensions\b/;
    const attachForwardsFlag = forwardPattern.test(connectedCalls[0][1]);
    const launchForwardsFlag = forwardPattern.test(launchedCalls[0][1]);
    assert.equal(launchForwardsFlag, true);
    assert.match(browserSource, /makeTargetFilter\(enableExtensions\s*=\s*false\)/);
    assert.match(browserSource, /targetFilter:\s*makeTargetFilter\(enableExtensions\)/);

    // Only the pure predicate runs, against synthetic strings. No Browser object
    // is obtained and no Puppeteer connect/launch method is called.
    const {makeTargetFilter} = await import(new URL('build/src/browser.js', packageUrl));
    const {getCategoryOptions} = await import(new URL('build/src/config/category-options.js', packageUrl));
    const support = classifyAttachSupport({version, attachForwardsFlag, launchForwardsFlag,
      extensionOption: getCategoryOptions().categoryExtensions});
    assert.equal(support.recognized, true);
    const defaultFilter = makeTargetFilter();
    const enabledFilter = makeTargetFilter(true);
    const samples = [
      ['blank', 'about:blank', true, true],
      ['local_page', 'http://127.0.0.1:8765/attach-check', true, true],
      ['extension_popup', 'chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/popup.html', false, true],
      ['extension_worker', 'chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/background.js', false, true],
      ['extension_manager', 'chrome://extensions/', false, false],
      ['browser_inspect', 'chrome://inspect/#remote-debugging', true, true],
    ];
    const checks = samples.map(([label, url, expectedDefault, expectedEnabled]) => {
      const target = {url: () => url};
      const defaultAllowed = defaultFilter(target);
      const enabledAllowed = enabledFilter(target);
      assert.equal(defaultAllowed, expectedDefault, label);
      assert.equal(enabledAllowed, expectedEnabled, label);
      return {label, without_extension_flag: defaultAllowed, with_extension_flag: enabledAllowed};
    });
    console.log(JSON.stringify({
      ...base, ok: false,
      ...support,
      package_version: version,
      attach_forwards_extension_flag: attachForwardsFlag,
      launch_forwards_extension_flag: launchForwardsFlag,
      offline_filter_checks_passed: checks.length,
      checks,
      source_sha256: {index: digest(indexSource), browser: digest(browserSource), url: digest(urlSource),
        category_options: digest(categorySource)},
      support_reference: 'https://github.com/ChromeDevTools/chrome-devtools-mcp/issues/1173',
    }, null, 2));
  }
} catch {
  console.log(JSON.stringify({...base, ok: false, code: 'ATTACH_PREFLIGHT_SOURCE_OR_PACKAGE_UNRECOGNIZED'}, null, 2));
  process.exitCode = 1;
}
