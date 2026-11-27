const knownOutfits = new Set(['lin', 'chen', 'yue'])
const knownBackgrounds = new Set(['morning', 'garden'])

export type CoverExpression = 'greeting' | 'curious' | 'surprised' | 'celebrate'
const dialogues: Record<string, Record<CoverExpression, string[]>> = {
  default: {
    greeting: ['走吧，今天也去发现新东西！', '准备好和我一起探索了吗？', '问题一出现，冒险就开始啦！'],
    curious: ['等等，我好像想到一个线索。', '这个现象背后藏着什么呢？', '让我把线索串起来看看。'],
    surprised: ['哇，原来还能这样！', '这个发现也太神奇了吧！', '咦？答案比我想的更有趣！'],
    celebrate: ['耶，知识又增加了一点！', '这次发现值得击个掌！', '太棒啦，我们又学会新东西！'],
  },
  lin: {
    greeting: ['地球今天又有什么新点子？', '来吧，我们从一个问题出发。', '我准备好一起探索啦！'],
    curious: ['把线索连起来试试看。', '我猜答案就藏在这里。', '这个角度很值得研究。'],
    surprised: ['等等，竟然是这个原因！', '哇，这个转折我没想到！', '原来小线索能解释大问题！'],
    celebrate: ['解开啦，继续保持好奇心！', '找到答案，开心值加满！', '这一题我们拿下啦！'],
  },
  chen: {
    greeting: ['我带了好多好奇心，出发！', '新问题？这可是我的强项。', '一起去知识地图上探险吧！'],
    curious: ['先观察，再大胆猜一猜。', '说不定藏着一个小秘密。', '咦，细节里有线索。'],
    surprised: ['这也太出乎意料啦！', '哇，真相原来在这儿！', '我就知道会有惊喜！'],
    celebrate: ['漂亮！又点亮一个知识点。', '发现完成，庆祝一下！', '太厉害了，我们弄明白啦！'],
  },
  yue: {
    greeting: ['让我们把好奇心带上吧！', '想知道答案？我陪你找！', '今天也来认识新朋友吧！'],
    curious: ['你觉得下一步会是什么？', '让我猜猜看这背后的故事。', '这个问题值得慢慢想。'],
    surprised: ['噢，答案藏在这个地方！', '太有趣了，我也想到了！', '哇，世界比想象中更奇妙。'],
    celebrate: ['答对啦，给你一个大大的赞！', '好耶，又学会一个新本领！', '找到啦，我们真棒！'],
  },
}
const coverExpressions: CoverExpression[] = ['greeting', 'curious', 'surprised', 'celebrate']

export function homeBackgroundKey(backgroundId: string | null): string {
  return backgroundId && knownBackgrounds.has(backgroundId) ? backgroundId : 'default'
}

export function homeCharacterKey(outfitId: string | null): string {
  return outfitId && knownOutfits.has(outfitId) ? outfitId : 'default'
}

export function toggleCoverExpression(expression: CoverExpression): CoverExpression {
  return expression === 'greeting' ? 'surprised' : 'greeting'
}

export function nextCoverExpression(expression: CoverExpression): CoverExpression {
  return coverExpressions[(coverExpressions.indexOf(expression) + 1) % coverExpressions.length]
}

export function coverExpressionAt(turnIndex: number): CoverExpression {
  return coverExpressions[((turnIndex % coverExpressions.length) + coverExpressions.length) % coverExpressions.length]
}

export function homeCharacterDialogue(outfitId: string | null, expression: CoverExpression = 'greeting', variation = 0): string {
  const lines = dialogues[homeCharacterKey(outfitId)][expression]
  return lines[((variation % lines.length) + lines.length) % lines.length]
}
