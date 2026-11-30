import assert from 'node:assert/strict'
import test from 'node:test'
import { stageName } from '../src/features/knowledge-progress'

test('names the document image analysis stage', () => {
  assert.equal(stageName('ANALYZING_IMAGES'), '正在分析图片')
})
