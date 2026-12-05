import defaultBackground from '../assets/coin-shop/scenes/default.jpg'
import morningBackground from '../assets/coin-shop/scenes/morning.jpg'
import gardenBackground from '../assets/coin-shop/scenes/garden.jpg'
import defaultGreeting from '../assets/coin-shop/cover-characters/default-greeting.png'
import defaultSurprised from '../assets/coin-shop/cover-characters/default-surprised.png'
import defaultCurious from '../assets/student-thoughtful.png'
import defaultCelebrate from '../assets/student-celebrate.png'
import linGreeting from '../assets/coin-shop/cover-characters/lin-greeting.png'
import linSurprised from '../assets/coin-shop/cover-characters/lin-surprised.png'
import chenGreeting from '../assets/coin-shop/cover-characters/chen-greeting.png'
import chenSurprised from '../assets/coin-shop/cover-characters/chen-surprised.png'
import yueGreeting from '../assets/coin-shop/cover-characters/yue-greeting.png'
import yueSurprised from '../assets/coin-shop/cover-characters/yue-surprised.png'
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
