import defaultBackground from '../assets/coin-shop/scenes/default.webp'
import morningBackground from '../assets/coin-shop/scenes/morning.webp'
import gardenBackground from '../assets/coin-shop/scenes/garden.webp'
import defaultGreeting from '../assets/coin-shop/cover-characters/default-greeting.webp'
import defaultSurprised from '../assets/coin-shop/cover-characters/default-surprised.webp'
import defaultCurious from '../assets/student-thoughtful.webp'
import defaultCelebrate from '../assets/student-celebrate.webp'
import linGreeting from '../assets/coin-shop/cover-characters/lin-greeting.webp'
import linSurprised from '../assets/coin-shop/cover-characters/lin-surprised.webp'
import chenGreeting from '../assets/coin-shop/cover-characters/chen-greeting.webp'
import chenSurprised from '../assets/coin-shop/cover-characters/chen-surprised.webp'
import yueGreeting from '../assets/coin-shop/cover-characters/yue-greeting.webp'
import yueSurprised from '../assets/coin-shop/cover-characters/yue-surprised.webp'
import { homeBackgroundKey, homeCharacterKey, type CoverExpression } from './home-cover-key'

const backgrounds: Record<string, string> = {
  default: defaultBackground,
  morning: morningBackground,
  garden: gardenBackground,
}

const characters: Record<string, Record<CoverExpression, string>> = {
  default: { greeting: defaultGreeting, curious: defaultCurious, surprised: defaultSurprised, celebrate: defaultCelebrate },
  lin: { greeting: linGreeting, curious: linGreeting, surprised: linSurprised, celebrate: linGreeting },
  chen: { greeting: chenGreeting, curious: chenGreeting, surprised: chenSurprised, celebrate: chenGreeting },
  yue: { greeting: yueGreeting, curious: yueGreeting, surprised: yueSurprised, celebrate: yueGreeting },
}

export function homeBackground(backgroundId: string | null): string {
  return backgrounds[homeBackgroundKey(backgroundId)]
}

export function homeCharacter(outfitId: string | null, expression: CoverExpression = 'greeting'): string {
  return characters[homeCharacterKey(outfitId)][expression]
}
