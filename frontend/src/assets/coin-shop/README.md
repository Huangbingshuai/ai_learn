# 商城人物素材

人物表情图使用 OpenAI 内置 image generation 工具，参考 `prototype/assets/student-happy.webp` 的人物比例、深色描边和漫画风格生成，再编码为 WebP。每张图按从左到右依次包含欢迎、开心、惊讶、思考、发现、自信、庆祝七种表现。角色分别为短发蓝衣的小林、卷发橙衣的小辰和双马尾绿衣的小悦；不是同一人物换色。

生成输出的使用与权利以适用的 [OpenAI 使用条款](https://openai.com/policies/terms-of-use/)或账户适用的商业条款为准；输入参考为项目现有素材。

首页原图 `cover.webp` 保持不变。`cover-background.webp` 使用内置图像工具对原封面的默认人物区域进行局部背景补全，仅用于覆盖该区域；`default-student.webp` 从原封面分离默认人物供统一叠加。生成素材供本项目使用，原始 PNG 保留在 `prototype/assets/coin-shop/`。

主要生成提示：以现有默认人物为风格参考，绘制三个外形不同的卡通人物，每个人物提供欢迎、开心、惊讶、思考、发现、自信、庆祝七种表情，透明背景；首页图只去除左下角人物并补全其背景，默认人物单独提取。
