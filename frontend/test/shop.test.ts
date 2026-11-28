import assert from 'node:assert/strict'
import { test } from 'node:test'
import { homeBackgroundKey, homeCharacterDialogue, homeCharacterKey, toggleCoverExpression } from '../src/features/home-cover-key'
import { backpackItems, characterDialogue, currentUserBackground, currentUserOutfit, redemptionKey, shopCardLabel, shouldRetainRedemption } from '../src/features/shop-state'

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

test('switching users never displays the previous account background', () => {
  assert.equal(currentUserBackground({ userId: 'a', itemId: 'garden' }, 'a'), 'garden')
  assert.equal(currentUserBackground({ userId: 'a', itemId: 'garden' }, 'b'), null)
  assert.equal(currentUserBackground(undefined, undefined), null)
})

test('shop cards only show purchase status while backpack cards handle equipment state', () => {
  assert.equal(shopCardLabel('shop', true, true), '已购买')
  assert.equal(shopCardLabel('shop', false, false), '兑换')
  assert.equal(shopCardLabel('bag', true, true), '使用中')
  assert.equal(shopCardLabel('bag', true, false), '使用')
})

test('background and character selections resolve independently with safe defaults', () => {
  const outfitIds = [null, 'lin', 'chen', 'yue']
  const backgroundIds = [null, 'morning', 'garden']
  assert.deepEqual(outfitIds.map(homeCharacterKey), ['default', 'lin', 'chen', 'yue'])
  assert.deepEqual(backgroundIds.map(homeBackgroundKey), ['default', 'morning', 'garden'])
  assert.equal(homeCharacterKey('unknown'), 'default')
  assert.equal(homeBackgroundKey('unavailable'), 'default')
  assert.equal(homeCharacterKey('lin'), 'lin')
  assert.equal(homeBackgroundKey('garden'), 'garden')
})

test('tapping the cover character toggles pose and its matching character-specific dialogue', () => {
  const outfits = [null, 'lin', 'chen', 'yue']
  for (const outfitId of outfits) {
    const greeting = homeCharacterDialogue(outfitId, 'greeting')
    const surprised = homeCharacterDialogue(outfitId, 'surprised')
    assert.notEqual(greeting, surprised)
    assert.equal(toggleCoverExpression('greeting'), 'surprised')
    assert.equal(toggleCoverExpression('surprised'), 'greeting')
  }
  assert.equal(homeCharacterDialogue(null, 'greeting'), '走吧，今天也去发现新东西！')
})

test('the backpack contains only characters owned by the current shop account', () => {
  const items = [
    { id: 'lin', owned: true },
    { id: 'chen', owned: false },
    { id: 'yue', owned: true },
  ]
  assert.deepEqual(backpackItems(items).map(item => item.id), ['lin', 'yue'])
})
