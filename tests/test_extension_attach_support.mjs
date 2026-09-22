import assert from 'node:assert/strict';
import test from 'node:test';
import {classifyAttachSupport} from '../scripts/extension-attach-support.mjs';

const known = {version: '1.9.0', attachForwardsFlag: false, launchForwardsFlag: true,
  extensionOption: {describe: 'This feature is currently only supported with a pipe connection.'}};

test('documents the supported transport without inventing an upstream defect or CLI rejection', () => {
  const result = classifyAttachSupport(known);
  assert.equal(result.code, 'ATTACH_EXTENSION_WORKFLOW_UNSUPPORTED');
  assert.equal(result.upstream_bug_proven, false);
  assert.equal(result.cli_declares_attach_conflict, false);
  assert.equal(result.documented_pipe_only_note, true);
});

test('option forwarding alone does not establish live support', () => {
  const result = classifyAttachSupport({...known, attachForwardsFlag: true});
  assert.equal(result.code, 'ATTACH_REQUIRES_SEPARATE_LIVE_VERIFICATION');
  assert.equal(result.upstream_bug_proven, false);
});

test('changed documentation cannot inherit the old transport conclusion', () => {
  assert.equal(classifyAttachSupport({...known, extensionOption: {describe: 'New supported modes'}}).code,
    'ATTACH_REQUIRES_SEPARATE_LIVE_VERIFICATION');
});

test('unknown versions and unrecognized evidence are not accepted', () => {
  for (const change of [{version: '1.10.0'}, {launchForwardsFlag: false}, {attachForwardsFlag: undefined},
    {extensionOption: undefined}, {extensionOption: {describe: 4}}]) {
    assert.equal(classifyAttachSupport({...known, ...change}).recognized, false);
  }
});

test('actual CLI conflict declarations are kept distinct from page filtering', () => {
  const result = classifyAttachSupport({...known, extensionOption: {...known.extensionOption, conflicts: ['autoConnect']}});
  assert.equal(result.cli_declares_attach_conflict, true);
});
