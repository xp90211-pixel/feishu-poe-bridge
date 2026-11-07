import test from 'node:test';
import assert from 'node:assert/strict';
import {seedanceDraftId} from '../extension/daily-seedance-draft.mjs';
test('draft parser accepts one labelled provider ID, never arbitrary prose or multiple IDs',()=>{
  assert.equal(seedanceDraftId('Draft ID: `draft-ab_12`'),'draft-ab_12');
  assert.equal(seedanceDraftId('草稿编号：draft-ab_12'),'draft-ab_12');
  for(const text of [null,'abc123','draft-ab_12','Draft ID:','Draft ID: a\nDraft ID: b'])assert.equal(seedanceDraftId(text),null);
});
