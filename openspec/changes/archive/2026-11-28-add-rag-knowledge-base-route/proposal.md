# Proposal

## Why

用户目前只能用主题触发联网搜索生题，无法围绕自己上传的学习资料练习。新增个人知识库和独立 RAG 生题路由，让资料可管理、可查看、可引用，并确保引用资料时题目确实以该资料为依据；路由结构也为后续视频链接输入保留扩展点。

## What Changes

- 新增个人知识库页面与底栏入口，支持上传 PDF、DOCX、TXT、Markdown；展示文档处理阶段、真实进度、失败和重试状态，并允许查看原文内容。
- 完成文档文本提取、分块、向量化与按用户隔离的检索索引；文档尚未处理成功时不可用于出题。
- 在生题输入框中允许附加一份已处理文档及问题；只要选中引用文档，就强制选择 RAG 路由，禁止回退到联网搜索路由，并使题目答案、讲解和依据可追溯到该文档片段。
- 对口语化问题生成保留原意与范围的检索改写，并先判断问题是否能由所选文档回答；问题与文档无关或找不到达到相关性要求的片段时，提示用户调整问题或更换资料。
- 根据检索到的有效证据覆盖和可核验考点动态决定生成题量；不为凑固定数量而生成缺乏文档依据的题目，最终按实际合格题量返回，完全没有可靠依据时明确失败。
- 改善文档检索质量，包括语义与关键词互补检索、相关片段去重与邻近上下文补全，并校验引用片段确实支持题目结论。
- 在 LangGraph 中新增一条完整且独立的知识库生题分支，与当前联网搜索生题分支分别完成来源检索、证据判断、题目生成和质量核验；两条分支只在标准化结果持久化边界对接。保留现有联网搜索行为，并为后续视频链接输入预留独立分支；本次不实现视频解析或视频生题。
- 保持现有题组质量校验、作业可恢复机制和生题进度展示；新增文档处理任务进度，进度文案反映实际处理阶段，不以假百分比表示后台完成度。

## Capabilities

### New Capabilities
- `knowledge-library`: 用户上传、管理、查看并检索个人文档，查看异步处理进度和失败状态。
- `source-routed-quiz-generation`: 按用户输入来源选择生题路由；引用知识库文档时强制使用 RAG 并以引用片段作为出题依据。

### Modified Capabilities
- `quiz-generation-quality`: 扩展证据来源约束，使知识库路由的题目、答案、讲解和依据均可回溯到所选文档片段；沿用逐题质量核验，但知识库路由按证据动态决定题量，不使用联网生题路由的固定题量发布门槛。

## Impact

- Backend: FastAPI 上传与资料接口、用户级文档元数据/处理作业/检索片段存储、worker 文档处理阶段、LangGraph 生题路由和引用证据校验。
- Frontend: Taro/React 底栏、知识库列表与文档内容预览、异步进度状态，以及生题输入和文档引用选择。
- Data and operations: Alembic schema changes; document storage, parser and embedding dependencies; configuration for embedding/vector search; cleanup, limits and failure handling.
- Existing generation: retain the search route and its defaults for requests without a cited document. A cited document is part of the idempotent job input and determines the route.
- Official implementation references reviewed: [LangGraph graph control flow](https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow) and [FastAPI request files](https://fastapi.tiangolo.com/tutorial/request-files/).
