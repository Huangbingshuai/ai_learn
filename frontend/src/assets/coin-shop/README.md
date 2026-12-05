# 商城人物、背景与主页封面素材

## 独立场景背景

主页背景只包含环境、地球和书，不嵌入学习人物。每张图左侧保留地球的空白对话气泡；“今天想弄懂什么？”由主页界面显示在气泡内，以保持文字清晰。源图为 1546×1017 WebP；小程序实际引用经过缩放的 JPEG，提升 iOS 真机兼容性并控制主包体积。

| 背景 ID | 素材 |
| --- | --- |
| 默认 (`null`) | `scenes/default.jpg` |
| 晨光书房 (`morning`) | `scenes/morning.jpg` |
| 薄荷花园 (`garden`) | `scenes/garden.jpg` |

## 封面人物表情

人物是独立透明素材，趴在封面上沿，双臂锚定于画布底边。每个人物均提供招呼与惊讶状态，源图统一为 444×444 WebP；小程序实际引用采用带透明通道的调色板 PNG，提升 iOS 真机兼容性并控制主包体积。切换表情时保持图像容器与底边锚点不变。

| 人物 ID | 招呼 | 惊讶 |
| --- | --- | --- |
| 默认人物 (`null`) | `cover-characters/default-greeting.png` | `cover-characters/default-surprised.png` |
| 小林同学 (`lin`) | `cover-characters/lin-greeting.png` | `cover-characters/lin-surprised.png` |
| 小辰同学 (`chen`) | `cover-characters/chen-greeting.png` | `cover-characters/chen-surprised.png` |
| 小悦同学 (`yue`) | `cover-characters/yue-greeting.png` | `cover-characters/yue-surprised.png` |

人物形象沿用商城现有角色设计：圆眼镜绿衣男孩、小林的蓝衣短发女孩、小辰的橙衣卷发男孩、小悦的薄荷绿双马尾女孩。八张表情素材使用共同画布与底边锚点。

## 商城角色表情素材

商城仍使用 `lin.png`、`chen.png`、`yue.png` 的七格表情条，格序为欢迎、开心、惊讶、思考、发现、自信、庆祝。

## 来源

主页背景及封面角色表情是基于项目现有美术参考生成和编辑的素材。素材使用与权利以适用的 [OpenAI 使用条款](https://openai.com/policies/terms-of-use/)或账户适用的商业条款为准。
