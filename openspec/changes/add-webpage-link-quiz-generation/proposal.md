# Proposal

## Why

用户可以通过输入主题、视频链接或引用知识库资料生成练习，但目前不能直接围绕一个网页链接学习。新增自动网页来源路由，让用户沿用现有输入入口提交公开网页，并直接根据网页正文生成有依据的题目。

## What Changes

- 在现有生题输入中自动识别普通网页链接，不增加来源开关或新入口；优先识别现有视频链接，避免视频网址进入网页解析。
- 为网页链接增加独立来源分支，优先复用现有 Tavily Extract 读取一篇公开 HTML 页面的正文；提取失败时按受限策略升级提取深度，并在适用时降级到安全的本地静态 HTML 解析。
- 每道题的答案、讲解及证据均须能回看并对应到该网页；题量按合格证据动态决定，最多 24 题。
- 网页读取失败、页面受限或正文不足时给出明确原因和粘贴正文的替代建议；降级仅留在 WEBPAGE 来源，不回退到联网搜索、视频解析或知识库 RAG。
- 复用现有异步作业、幂等、重试、进度展示和题组持久化流程；普通主题、视频及知识库来源行为保持不变。

## Capabilities

### New Capabilities

- `webpage-source-quiz-generation`: 自动识别公开网页链接，读取单页正文，并以网页证据生成可追溯的练习。

### Modified Capabilities

- `source-routed-quiz-generation`: 增加网页来源的自动识别、优先级及路由隔离要求。
- `quiz-generation-quality`: 定义网页来源的证据边界、逐题核验和按证据动态决定题量的规则。

## Impact

- Backend: 扩展生题输入判路与来源枚举，复用现有 `TavilySearch.extract` 能力并补全单页正文结果，再增加独立 LangGraph 分支、受限本地回退读取器、URL/来源检查点和网页特有阶段错误。
- API and persistence: 保持既有作业、幂等和标准化题组发布边界；迁移需兼容已有 `TOPIC`、`RAG` 与 `VIDEO` 作业。
- Frontend: 沿用现有输入框和作业状态页，显示网页读取、正文核验、生成及题目核验的真实阶段，并呈现可回看的网页出处。
- Security and operations: Tavily Extract 接收用户提交的公开网页 URL；拒绝带凭据 URL、内网/本机目标及需要登录、验证码或付费访问的页面。仅本地回退路径直接连接目标，并对 DNS/IP、重定向、响应大小和耗时执行严格限制。网页正文作为不可信资料处理，并记录和限制 Tavily 用量。
- Technical references reviewed: [Tavily Extract API](https://docs.tavily.com/documentation/api-reference/endpoint/extract), [LangGraph conditional control flow](https://docs.langchain.com/oss/python/langgraph/graph-api#conditional-edges), [HTTPX timeouts](https://www.python-httpx.org/advanced/timeouts/), [Trafilatura Python usage](https://trafilatura.readthedocs.io/en/latest/usage-python.html), and [OWASP SSRF Prevention Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html).
