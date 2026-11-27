import assert from 'node:assert/strict'
import { test } from 'node:test'
import { backpackItems, characterDialogue, currentUserOutfit, redemptionKey, shouldRetainRedemption } from '../src/features/shop-state'

test('reuses a pending request key only for the same account, item and price', () => {
  const pending = { userId: 'a', itemId: 'lin', price: 80, key: 'original' }
  assert.equal(redemptionKey(pending, 'a', 'lin', 80, () => 'new'), 'original')
  assert.equal(redemptionKey(pending, 'b', 'lin', 80, () => 'new'), 'new')
  assert.equal(redemptionKey(pending, 'a', 'chen', 120, () => 'new'), 'new')
  assert.equal(redemptionKey(pending, 'a', 'lin', 100, () => 'new'), 'new')
})

test('retains the request only when the result may be unknown', () => {
  assert.equal(shouldRetainRedemption(0), true)
  assert.equal(shouldRetainRedemption(500), true)
  assert.equal(shouldRetainRedemption(409), false)
})

test('each character has distinct cover dialogue and unknown characters use the default', () => {
  const values = [null, 'lin', 'chen', 'yue'].map(characterDialogue)
  assert.equal(new Set(values.map(value => value.join(''))).size, 4)
  assert.deepEqual(characterDialogue('unknown'), characterDialogue(null))
})

test('switching users never displays the previous account character', () => {
  assert.equal(currentUserOutfit({ userId: 'a', itemId: 'lin' }, 'a'), 'lin')
  assert.equal(currentUserOutfit({ userId: 'a', itemId: 'lin' }, 'b'), null)
  assert.equal(currentUserOutfit(undefined, undefined), null)
})

test('the backpack contains only characters owned by the current shop account', () => {
  const items = [
    { id: 'lin', owned: true },
    { id: 'chen', owned: false },
    { id: 'yue', owned: true },
  ]
  assert.deepEqual(backpackItems(items).map(item => item.id), ['lin', 'yue'])
})
