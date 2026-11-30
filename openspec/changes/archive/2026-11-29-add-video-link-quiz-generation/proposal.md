# Proposal

## Why

用户目前可以通过普通主题进入联网搜索生题，也可以引用个人知识库进入 RAG 生题，但直接提交视频链接时系统不会围绕视频内容生成练习。新增自动识别的视频来源路由，让用户沿用现有输入入口，由系统取得字幕或在字幕缺失时转写音轨，并只根据可回看的视频证据出题。

## What Changes

- 在现有输入中自动识别公开的 Bilibili 与 Douyin 视频链接（包括可识别的分享链接）；不增加路由选择按钮。普通主题和知识库文档请求继续使用原路由。
- 新增隔离的视频来源处理分支，解析视频元数据，优先读取平台字幕或自动字幕；无可用字幕时提取音轨并通过异步语音识别转写。
- 将字幕或转写文本切分为带时间戳的证据片段，生成可动态决定题量的练习；逐题核验答案、讲解和引用均受视频证据支持，0 题通过时明确失败。
- 保持来源隔离：视频解析或转写失败、链接不受支持、视频不可公开读取或证据不足时不回退到联网搜索或 RAG；普通文本的现有行为不变。
- 展示与实际处理相符的解析、转写、生成和核验状态；保留现有题组、作答、记录和幂等任务流程。
- 仅处理用户有权使用且无需登录、验证码或 DRM 绕过即可读取的公开视频；不接收平台 Cookie，不保留下载的视频文件。未公开或受访问限制的内容给出明确失败原因。
- 首期不承诺支持西瓜视频及其他平台；后续按真实链接成功率增加适配器。

## Capabilities

### New Capabilities
- `video-source-quiz-generation`: 识别支持的视频链接，提取字幕或转写音轨，以带时间戳的来源证据生成练习。

### Modified Capabilities
- `source-routed-quiz-generation`: 增加后端自动识别视频链接并选择隔离视频路由的要求，同时保持知识库引用和普通主题的既有分流。
- `quiz-generation-quality`: 定义视频来源的证据边界、逐题核验和按证据动态决定题量的规则。

## Impact

- Backend: generation-job 输入判路、来源类型与幂等摘要、视频解析/字幕/转写适配器、视频 LangGraph 分支、转写状态检查点、题目证据和错误码。
- Frontend: 沿用当前输入框；同步生成阶段类型与视频转写进度，不增加路由按钮。
- Operations: 配置语音识别服务和并发/长度预算；对临时音频、任务检查点和日志设置最小留存。
- Reference implementation reviewed: [free-video-downloader README](https://github.com/Huangbingshuai/free-video-downloader/blob/master/README.md), [solution design](https://github.com/Huangbingshuai/free-video-downloader/blob/master/docs/solution-design.md), [implementation summary](https://github.com/Huangbingshuai/free-video-downloader/blob/master/docs/implementation-summary.md). Its current AI analysis reads platform subtitles and its extraction code includes a dedicated Douyin resolver; the proposed change adds the missing ASR path without bringing over its download UI or cookie handling.
- Technical references reviewed: [LangGraph conditional control flow](https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow), [yt-dlp supported extractors](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md), [Alibaba Cloud Qwen Audio transcription](https://help.aliyun.com/zh/model-studio/asr-model), and [Qwen Audio Filetrans Python SDK](https://help.aliyun.com/zh/model-studio/qwen-audio-asr-filetrans-python-sdk).
