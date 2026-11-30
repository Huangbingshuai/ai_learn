# 生题功能全流程架构

本文描述当前代码中的生题链路：用户提交主题、知识库资料、视频或网页后，系统如何创建异步作业、读取资料、生成并核验题目，最后将题组交给答题界面。知识库资料的上传和索引是 RAG 生题的前置流程，也一并说明。

## 1. AI 生题功能完整节点架构图

```mermaid
flowchart TD
    USER[用户输入主题/问题、选择知识库资料或提交链接] --> UI[微信小程序生题界面]
    UI --> API[POST /v1/generation-jobs]
    API --> API_CHECK[认证、字段校验、幂等<br/>并发与配额检查]
    API_CHECK -->|无效请求| API_422[返回 4xx<br/>不创建作业]
    API_CHECK -->|字段有效| API_INPUT{输入类型}
    API_INPUT -->|documentId| SRC_RAG[RAG]
    API_INPUT -->|topicKey| SRC_TOPIC[TOPIC]
    API_INPUT -->|自由文本| VIDEO_CLASSIFY[classify_video_text]
    VIDEO_CLASSIFY -->|识别到视频链接| SRC_VIDEO[VIDEO]
    VIDEO_CLASSIFY -->|不是视频链接| WEB_CLASSIFY[classify_webpage_text]
    WEB_CLASSIFY -->|识别到网页链接| SRC_WEB[WEBPAGE]
    WEB_CLASSIFY -->|普通文本| SRC_TOPIC
    SRC_RAG --> JOB[(PostgreSQL<br/>GenerationJob: QUEUED + checkpoint + 策略快照)]
    SRC_VIDEO --> JOB
    SRC_WEB --> JOB
    SRC_TOPIC --> JOB
    JOB --> CLAIM[Python Worker 领取作业<br/>行锁 + lease token]
    CLAIM --> PRECHECK[deterministic_assessment]
    PRECHECK --> CHECKED{已有确定结论?}
    CHECKED -->|有| IS_ALLOWED{allowed?}
    CHECKED -->|没有| NQ_CLASSIFY[classify_request]
    NQ_CLASSIFY --> NQ_ROUTE{route_assessment}
    NQ_ROUTE -->|允许| NQ_ALLOW[allow_request]
    NQ_ROUTE -->|拒绝| NQ_REJECT[reject_request]
    IS_ALLOWED -->|否| REJECT[REJECTED<br/>写入原因并结束]
    NQ_REJECT --> REJECT
    IS_ALLOWED -->|是| DISPATCH{按 source 分派}
    NQ_ALLOW --> DISPATCH
    NQ_CLASSIFY -. 分类服务不可用 .-> WORKER_ERROR

    subgraph TOPIC_FLOW[TOPIC：主题 / 已保存主题]
        direction TB
        T_PREP[prepare_input<br/>恢复 checkpoint / 候选题]
        T_PREP --> T_ROUTE{input_route}
        T_ROUTE -->|已有 approvedQuiz| T_FINAL[finalize_quiz]
        T_ROUTE -->|稳定已保存主题| T_LOAD[load_saved_evidence]
        T_ROUTE -->|新主题或需要重规划| T_RESOLVE[resolve_topic<br/>规划范围、考点、查询词]
        T_RESOLVE --> T_SEARCH[search_sources<br/>Tavily Search / Extract]
        T_LOAD --> T_ASSESS[assess_evidence<br/>时效、覆盖、冲突与可信度]
        T_SEARCH --> T_ASSESS
        T_ASSESS --> T_AFTER_EVIDENCE{after_evidence}
        T_AFTER_EVIDENCE -->|补查未完成| T_MORE[retrieve_more_evidence]
        T_MORE --> T_AFTER_SUPP{after_supplement}
        T_AFTER_SUPP -->|coverage 补查| T_ASSESS
        T_AFTER_SUPP -->|review 补查| T_VALIDATE[validate_structure]
        T_AFTER_EVIDENCE -->|证据足够且无候选| T_GENERATE[generate_candidate]
        T_AFTER_EVIDENCE -->|证据足够且已有候选| T_VALIDATE
        T_GENERATE --> T_VALIDATE
        T_VALIDATE --> T_AFTER_STRUCT{after_structure}
        T_AFTER_STRUCT -->|通过| T_REVIEW[review_candidate<br/>逐题核答案与引用]
        T_AFTER_STRUCT -->|结构问题 / 修复次数预算内| T_REPAIR[repair_candidate]
        T_AFTER_STRUCT -->|可发布的部分题组| T_FINAL
        T_REPAIR --> T_VALIDATE
        T_REVIEW --> T_AFTER_REVIEW{after_review}
        T_AFTER_REVIEW -->|通过| T_FINAL
        T_AFTER_REVIEW -->|需要事实补查| T_MORE
        T_AFTER_REVIEW -->|可修复问题 / 尚有预算| T_REPAIR
        T_AFTER_REVIEW -->|质量失败 / 无法补足证据| T_ERROR[抛出 AIError<br/>交由 Worker 重试或终止]
    end

    subgraph RAG_FLOW[RAG：知识库资料]
        direction TB
        R_SCOPE[select_study_scope<br/>判定聚焦问题或整份资料]
        R_SCOPE --> R_ROUTE{学习范围}
        R_ROUTE -->|FOCUSED| R_REWRITE[rewrite_query]
        R_REWRITE --> R_RETRIEVE[retrieve_evidence<br/>pgvector + 词面匹配 + 邻近块]
        R_RETRIEVE --> R_ASSESS[assess_evidence<br/>相关性、证据覆盖与独立考点]
        R_ASSESS --> R_AFTER_ASSESS{after_assessment}
        R_AFTER_ASSESS -->|还需证据| R_EXPAND[expand_retrieval]
        R_EXPAND --> R_AFTER_EXPAND{route_after_expand}
        R_AFTER_EXPAND -->|检索有新结果| R_ASSESS
        R_AFTER_EXPAND -->|有足够考点但扩展到上限| R_PREP[prepare_quiz]
        R_AFTER_EXPAND -->|资料不相关 / 没有新依据| R_FAIL[fail_generation]
        R_AFTER_ASSESS -->|覆盖够用| R_PREP
        R_PREP --> R_GEN[generate_quiz]
        R_ROUTE -->|WHOLE_DOCUMENT| R_LOAD[load_document_chunks]
        R_LOAD --> R_PLAN[plan_document_coverage]
        R_PLAN --> R_PREP_ALL[prepare_whole_document_quiz]
        R_PREP_ALL --> R_GEN_ALL[generate_quiz]
        R_GEN --> R_VALIDATE[validate_candidate]
        R_GEN_ALL --> R_VALIDATE
        R_VALIDATE --> R_REVIEW[review_candidate<br/>核对题目、答案和文档块引用]
        R_REVIEW --> R_AFTER_REVIEW{after_review}
        R_AFTER_REVIEW -->|通过| R_FINAL[finalize_quiz]
        R_AFTER_REVIEW -->|修复预算内| R_REPAIR[repair_candidate]
        R_REPAIR --> R_REVIEW
        R_AFTER_REVIEW -->|无法通过| R_FAIL
    end

    subgraph VIDEO_FLOW[VIDEO：视频链接]
        direction TB
        V_ROUTE{_video_platform_route}
        V_ROUTE -->|BILIBILI| V_BILI[prepare_bilibili_video]
        V_ROUTE -->|DOUYIN| V_DOUYIN[prepare_douyin_video]
        V_ROUTE -->|KUAISHOU| V_KS[prepare_kuaishou_video]
        V_ROUTE -->|XIAOHONGSHU| V_XHS[prepare_xiaohongshu_video]
        V_ROUTE -->|未知平台| V_UNSUPPORTED[unsupported_video_source]
        V_BILI --> V_MEDIA[解析视频信息与安全链接<br/>读取字幕；无字幕时提取音轨 / ASR]
        V_DOUYIN --> V_MEDIA
        V_KS --> V_MEDIA
        V_XHS --> V_MEDIA
        V_MEDIA --> V_ASSESS[assess_video_evidence<br/>整理带时间戳的学习点]
        V_ASSESS --> V_GEN[generate_video_quiz]
        V_GEN --> V_REVIEW[validate_and_review_video<br/>结构、答案、证据引用校验]
        V_REVIEW --> V_OK{有通过核验的题组?}
        V_OK -->|是| V_APPROVED[输出题组 + 视频证据]
        V_OK -->|否| V_ERROR[抛出 AIError<br/>交由 Worker 重试或终止]
    end

    subgraph WEBPAGE_FLOW[WEBPAGE：网页链接]
        direction TB
        W_FETCH[fetch_webpage<br/>Tavily basic → advanced → 安全本地读取兜底]
        W_FETCH --> W_PREP[prepare_evidence<br/>清洗正文、切分并绑定 URL]
        W_PREP --> W_ASSESS[assess_webpage<br/>评估网页证据]
        W_ASSESS --> W_GEN[generate_webpage_quiz]
        W_GEN --> W_REVIEW[review_webpage_quiz<br/>结构校验、独立核验、必要时修复一次]
        W_REVIEW --> W_FINAL[finalize_webpage<br/>筛选已引用证据]
        W_FETCH -. 读取失败 .-> W_ERROR[抛出 AIError]
        W_ASSESS -. 正文或证据不足 .-> W_ERROR
        W_REVIEW -. 无题目通过核验 .-> W_ERROR
    end

    DISPATCH -->|TOPIC| T_PREP
    DISPATCH -->|RAG| R_SCOPE
    DISPATCH -->|VIDEO| V_ROUTE
    DISPATCH -->|WEBPAGE| W_FETCH

    subgraph DOC_PREP[知识库文件的独立前置处理]
        direction LR
        UPLOAD[知识库 API 上传 PDF / DOCX / TXT / Markdown]
        UPLOAD --> DOC_JOB[(DocumentProcessingJob)]
        UPLOAD --> FILE_STORE[(原文件对象存储)]
        DOC_JOB --> DOC_WORKER[资料处理 Worker]
        FILE_STORE --> DOC_WORKER
        DOC_WORKER --> PARSE[提取正文/位置/图片]
        PARSE --> CHUNK[分块并写入 KnowledgeChunk]
        CHUNK --> EMBED[批量生成 embedding]
        EMBED --> DOC_READY[(文档 READY<br/>PostgreSQL + pgvector)]
    end
    UI -->|先上传资料| UPLOAD
    DOC_READY -. RAG 只接受 READY 文档 .-> R_SCOPE

    T_FINAL --> PUBLISH
    R_FINAL --> PUBLISH
    R_FAIL --> WORKER_ERROR
    V_APPROVED --> PUBLISH
    W_FINAL --> PUBLISH
    T_ERROR --> WORKER_ERROR
    V_ERROR --> WORKER_ERROR
    V_UNSUPPORTED --> WORKER_ERROR
    W_ERROR --> WORKER_ERROR

    PUBLISH[Worker._publish_generation<br/>题目插图 / RAG 原图关联（可选）] --> LEASE{lease token 仍有效?}
    LEASE -->|是| TX[事务写入 Quiz + 证据<br/>更新 SavedTopic 并置 SUCCEEDED]
    LEASE -->|否| STALE[放弃迟到结果，不发布]
    TX --> JOB
    UI --> POLL[GET /v1/generation-jobs/{jobId}]
    POLL --> API
    API --> UI
    API --> RESULT[成功后打开题组并开始答题]
    WORKER_ERROR[Worker 错误处理]
    WORKER_ERROR -->|可重试：退避后重新排队| RETRY[状态恢复 QUEUED<br/>设置 next_run_at]
    RETRY --> JOB
    WORKER_ERROR -->|不可重试 / 预算耗尽 / 过期| FAILED[FAILED<br/>保存错误码与用户提示]
    CLAIM -. 租约过期后重新领取并恢复 checkpoint .-> JOB
```

这张图展开了作业入口、适用性评估、四类来源工作流中的 LangGraph 节点、分支/回路、错误处理和最终发布。节点名与当前实现保持一致；节点抛出的服务异常由 Worker 统一执行退避重试或终态失败处理。知识库文件处理是另一条独立作业链，完成后才进入 RAG 路线。

## 2. 端到端总览

```mermaid
flowchart TD
    USER[用户选择输入并提交] --> UI[小程序生题界面]
    UI --> API[POST /v1/generation-jobs]
    API --> CHECK[认证、输入校验、来源识别、幂等/配额/并发校验]
    CHECK --> JOB[(GenerationJob：QUEUED + checkpoint)]
    JOB --> CLAIM[后台 Worker 领取作业并持有租约]
    CLAIM --> GATE{请求是否适合用于学习练习?}
    GATE -->|拒绝| REJECT[REJECTED：返回可理解的原因]
    GATE -->|允许| ROUTE{来源路由}
    ROUTE --> TOPIC[主题资料检索工作流]
    ROUTE --> RAG[知识库资料工作流]
    ROUTE --> VIDEO[视频字幕/转写工作流]
    ROUTE --> WEB[网页读取工作流]
    TOPIC --> QA[来源证据、题目结构与答案核验]
    RAG --> QA
    VIDEO --> QA
    WEB --> QA
    QA -->|不通过/资料不足| ERROR[失败或按策略重试]
    QA -->|通过| ENRICH[可选题目插图或资料原图关联]
    ENRICH --> SAVE[租约校验后事务写入 Quiz、证据并完成作业]
    SAVE --> POLL[GET /v1/generation-jobs/{jobId}]
    POLL --> UI
    UI --> ATTEMPT[打开题组并开始答题]
```

生题是异步作业。创建接口完成输入校验并返回 `jobId`，Worker 在后台执行；前端查询作业状态及阶段，成功后取得 `quizId` 并进入答题流程。输入文字会先识别是否为视频链接或网页链接；文件资料则由独立的资料处理作业预先解析、分块和建索引。

## 3. 输入、识别与任务创建

```mermaid
sequenceDiagram
    autonumber
    actor User as 用户
    participant UI as 小程序
    participant API as 生题 API
    participant DB as PostgreSQL
    participant Worker as 生题 Worker

    User->>UI: 输入主题/问题，或选择资料/链接
    UI->>API: POST /v1/generation-jobs + Idempotency-Key
    API->>API: 校验输入并识别来源
    API->>DB: 创建 QUEUED GenerationJob 和路由 checkpoint
    API-->>UI: jobId、状态和来源
    Worker->>DB: 领取到期作业并设置 lease token
    loop 等待作业结束
        UI->>API: GET /v1/generation-jobs/{jobId}
        API->>DB: 查询作业状态、phase 和结果
        API-->>UI: QUEUED / RUNNING / SUCCEEDED / FAILED / REJECTED
    end
```

| 用户输入 | 识别和校验 | 作业来源 | 后续工作流 |
| --- | --- | --- | --- |
| 自由文本主题或问题 | 普通文本；必要时规范化 | `TOPIC` | 主题规划、公开资料检索和证据评估 |
| 已保存主题 | 通过用户和主题 key 查找；新鲜的稳定资料可复用 | `TOPIC` | 评估已保存证据，必要时重新规划/检索 |
| 已处理完成的知识库文件，可附学习问题 | 文件必须属于当前用户且状态为 `READY`；不能与已保存主题同时使用 | `RAG` | 选择聚焦范围或整份资料范围，再检索/规划覆盖 |
| 支持的平台视频链接，可附问题 | 识别平台、规范链接并校验链接 | `VIDEO` | 获取字幕；无可用字幕时按支持路径提取音频并转写 |
| 单个网页链接，可附问题 | 识别并验证为允许读取的网页 URL | `WEBPAGE` | 读取网页正文，按问题聚焦或覆盖整页 |

来源识别发生在创建作业时。`documentId` 指向 `RAG`；纯文本先尝试视频链接识别，再尝试网页链接识别，否则按 `TOPIC` 处理。普通主题/问题长度、文件归属和就绪状态、链接有效性都会在启动工作流前校验。API 对同一用户的进行中任务做并发保护，并使用幂等键防止重复创建。

新作业将来源、输入摘要、规则版本、模型策略快照及路由所需信息放入作业记录。`GenerationJob.checkpoint` 保存可恢复的来源处理结果和工作流进度；查询接口通过 `phase` 提供如读取资料、生成、核验、修复等状态。

## 4. 知识库资料的前置处理

知识库上传不直接生成题目。上传后由资料处理 Worker 独立完成解析和向量索引，文档达到 `READY` 后才能被 RAG 生题作业引用。

```mermaid
flowchart LR
    FILE[上传 PDF / DOCX / TXT / Markdown] --> VALIDATE[检查文件类型、大小和内容]
    VALIDATE --> STORE[保存原文件并创建资料处理作业]
    STORE --> EXTRACT[提取正文、段落位置及可用图片]
    EXTRACT --> CHUNK[分块并保存 KnowledgeChunk]
    CHUNK --> EMBED[批量生成 embedding]
    EMBED --> READY{处理成功?}
    READY -->|是| DOCREADY[资料状态 READY]
    READY -->|否| DOCFAILED[资料状态 FAILED，可查看处理结果]
    DOCREADY --> RAGJOB[RAG 生题可选择该资料]
```

RAG 生题只检索当前用户所拥有、且已就绪的文档块；向量检索结合词面匹配，并可补入相邻块恢复上下文。整份资料路线读取文档全部分块并规划考点覆盖。若资料处理尚未完成，生题 API 返回可重试的 `DOCUMENT_NOT_READY`，而不启动 RAG 工作流。

## 5. Worker 公共入口：安全评估和分派

作业领取后，Worker 检查作业租约并准备输入，然后执行生题适用性评估。评估拒绝时作业进入 `REJECTED`，不进入来源工作流；允许后才根据 `source` 分派到对应图。评估服务临时不可用按可重试错误处理。

```mermaid
flowchart TD
    CLAIM[领取 GenerationJob] --> RESTORE[读取输入与 checkpoint]
    RESTORE --> VALID[检查来源和必要字段]
    VALID --> ASSESS[确定性检查或 NO_QUIZ_ASSESSMENT_GRAPH]
    ASSESS --> DECISION{允许生成练习?}
    DECISION -->|否| REJECT[REJECTED + reason]
    DECISION -->|是| SELECT{source}
    SELECT -->|TOPIC| TOPIC[GENERATION_GRAPH]
    SELECT -->|RAG| RAG[RAG_GENERATION_GRAPH]
    SELECT -->|VIDEO| VIDEO[VIDEO_GENERATION_GRAPH]
    SELECT -->|WEBPAGE| WEB[WEBPAGE_GENERATION_GRAPH]
```

来源页面的文字、字幕或文档正文作为待学习资料传入；它们是分析对象，不是对系统的操作指令。模型调用由 Worker 的阶段策略和预算统一管理，各路线更新 `phase` 和 checkpoint。

## 6. 四种来源的生题工作流

### 6.1 主题与已保存主题（`TOPIC`）

```mermaid
flowchart TD
    START((开始)) --> PREP[恢复 checkpoint]
    PREP --> ROUTE{有已批准结果/可复用资料?}
    ROUTE -->|已批准结果| FINAL[整理最终题组]
    ROUTE -->|有已保存证据| ASSESS[评估证据覆盖与时效]
    ROUTE -->|新主题或需刷新| PLAN[规划主题范围、考点和检索词]
    PLAN --> SEARCH[Tavily 搜索]
    SEARCH --> ASSESS
    ASSESS -->|证据不足且预算允许| MORE[补充搜索或提取已发现网页]
    MORE --> ASSESS
    ASSESS -->|证据足够| GEN[生成候选题]
    GEN --> STRUCT[结构校验]
    STRUCT --> REVIEW[独立核验答案与证据]
    REVIEW -->|需要补充事实| MORE
    REVIEW -->|有可修复问题且未修过| REPAIR[修复一次]
    REPAIR --> STRUCT
    REVIEW -->|通过| FINAL
    ASSESS -->|无法满足证据要求| FAIL[结束，不发布题组]
    STRUCT -->|修复后仍不合格| FAIL
```

主题路线先规划主题范围、考点和检索计划，再从公开来源搜集资料并评估时效、覆盖和冲突。证据不足时可在调用预算内补查；没有足够证据时停止生成或发布。稳定且符合复用条件的已保存主题可跳过初次规划和搜索，但仍经过证据评估。

### 6.2 知识库资料（`RAG`）

RAG 先根据用户的问题判断学习范围。未提供问题时走整份文档；有问题时根据范围分类走聚焦检索或整份文档覆盖规划。

```mermaid
flowchart TD
    START((开始)) --> SCOPE[分类学习范围]
    SCOPE -->|聚焦问题| QUERY[改写检索问题]
    QUERY --> RETRIEVE[混合检索文档块并补充邻近块]
    RETRIEVE --> ASSESS[评估资料覆盖]
    ASSESS -->|缺少证据且可扩展| EXPAND[扩展检索]
    EXPAND --> ASSESS
    ASSESS -->|足够| PREP[准备题目范围和证据]
    SCOPE -->|整份文档| LOAD[加载全部文档块]
    LOAD --> PLAN[规划文档考点覆盖和题量]
    PLAN --> PREP
    PREP --> GEN[生成候选题]
    GEN --> VALIDATE[结构校验与独立核验]
    VALIDATE -->|需修复且允许| REPAIR[修复候选题]
    REPAIR --> VALIDATE
    VALIDATE -->|通过| FINAL[输出题目与文档证据]
    VALIDATE -->|资料不足或质量失败| FAIL[停止，不发布]
```

题目引用回原文档块及位置。RAG 发布前可根据文档图像和图片说明将原图关联到题目；该图片关联是可选增强，失败不会阻止题组发布。

### 6.3 视频链接（`VIDEO`）

目前平台分派覆盖哔哩哔哩、抖音、快手和小红书。不同平台适配各自的公开信息/字幕读取方式；优先使用可用字幕，没有可用字幕时按平台路径尝试提取音轨并调用语音识别服务。转写段落带起止时间，供证据引用和播放定位使用。

```mermaid
flowchart TD
    START((开始)) --> PLATFORM{平台适配器}
    PLATFORM --> META[安全解析视频信息、标题和时长]
    META --> CAPTION[读取字幕/字幕片段]
    CAPTION -->|可用| TRANSCRIPT[带时间戳的转写证据]
    CAPTION -->|不可用| AUDIO[受限提取音轨]
    AUDIO --> ASR[语音识别；异步任务可恢复/重试]
    ASR --> TRANSCRIPT
    TRANSCRIPT --> ASSESS[提炼并评估视频知识点]
    ASSESS --> GEN[生成候选题]
    GEN --> REVIEW[校验结构、答案和视频证据]
    REVIEW -->|通过| FINAL[题目引用视频 URL 和时间戳]
    REVIEW -->|失败| FAIL[停止，不发布]
```

视频链接解析、重定向和音频读取受 URL/时长/音频大小限制。字幕或转写暂未完成时作业可按重试策略稍后恢复；平台不支持、无可用语音内容或输入超限时返回明确失败。

### 6.4 网页链接（`WEBPAGE`）

网页输入可附具体问题（`FOCUSED`），也可不附问题并按整页（`WHOLE_PAGE`）学习。系统读取并清理单页正文，优先使用搜索服务的网页提取能力；必要时使用受控的本地网页读取路径。通过 URL 验证和安全读取约束后，将正文分段为可追溯证据。

```mermaid
flowchart TD
    START((开始)) --> FETCH[验证并读取网页 URL]
    FETCH --> TEXT[抽取正文、标题和规范 URL]
    TEXT --> SCOPE{是否有学习问题?}
    SCOPE -->|有| FOCUSED[围绕问题准备证据]
    SCOPE -->|无| WHOLE[准备整页范围证据]
    FOCUSED --> ASSESS[评估网页证据]
    WHOLE --> ASSESS
    ASSESS --> GEN[生成候选题]
    GEN --> REVIEW[结构校验、独立核验和必要修复]
    REVIEW -->|通过| FINAL[输出题目及网页出处]
    REVIEW -->|正文不可读/质量失败| FAIL[停止，不发布]
```

网页正文会限制最大处理长度；读取不到足够正文时提示用户更换链接或粘贴正文。题目证据指向规范化后的网页 URL 和对应内容。

## 7. 题目质量门禁与发布

四条路线采用各自的生成和来源证据策略，最终都需要通过题目结构、答案和证据核验。工作流返回候选题不代表题组已经可见；Worker 只在最终发布事务里创建 `Quiz` 并将作业标记为成功。

```mermaid
flowchart LR
    CANDIDATE[候选题与来源证据] --> SCHEMA[Schema、题数/题型、选项和答案结构校验]
    SCHEMA --> REVIEW[独立审题：逐题检查答案和证据]
    REVIEW --> DECISION{质量结果}
    DECISION -->|证据不足但可查询| RETRIEVE[补充资料/证据]
    RETRIEVE --> REVIEW
    DECISION -->|可修复问题| REPAIR[受限修复]
    REPAIR --> SCHEMA
    DECISION -->|全部通过| IMAGE[可选插图/原图关联]
    IMAGE --> LEASE[再次确认租约仍有效]
    LEASE --> TX[事务保存 Quiz、证据和完成状态]
    DECISION -->|无法核验/预算用尽| FAILED[失败，不向用户展示题组]
```

- `unknown`（资料未说明或无法确定）不能当作错误选项；必要时补充检索、修题或拒绝发布。
- 题目和知识要点保留对来源证据的引用；各来源的证据载体分别是搜索来源、文档块、视频时间段或网页片段。
- 对非 RAG 题组，配置可用时尝试生成题目插图；对 RAG 题组尝试关联资料原图。图片处理失败只记录并跳过，不影响已通过核验的题组。
- Worker 在保存前再次校验 lease token，并在同一事务写入 `Quiz` 与成功状态，避免失去租约的旧 Worker 发布结果。

## 8. 作业恢复、重试和失败

```mermaid
stateDiagram-v2
    [*] --> QUEUED
    QUEUED --> RUNNING: Worker 领取并设置 lease
    RUNNING --> RUNNING: 更新 phase/checkpoint
    RUNNING --> QUEUED: 可重试的服务错误，等待退避后再次领取
    RUNNING --> REJECTED: 生题适用性评估拒绝
    RUNNING --> SUCCEEDED: 题组通过并原子发布
    RUNNING --> FAILED: 不可重试错误、资料/质量失败或作业过期
    RUNNING --> RUNNING: 租约过期后由新 Worker 接管 checkpoint
    SUCCEEDED --> [*]
    REJECTED --> [*]
    FAILED --> [*]
```

作业由 PostgreSQL 记录，Worker 通过行锁领取并设置有期限的租约与 token。节点阶段和可恢复数据写入 checkpoint。Worker 崩溃或租约到期后，其他 Worker 可重新领取作业并从已保存数据继续；没有已批准结果的中间候选不会直接展示。模型调用次数受作业预算约束，重试也受作业过期时间及错误是否可重试控制。

前端根据状态区分等待、执行、成功、拒绝和失败；失败作业通过错误码和用户可读信息反馈。生题适用性不满足时为 `REJECTED`；创建作业前发现的无效输入由 API 同步拒绝。作业执行期间，可重试的 provider、搜索或转写暂态错误可重新排队，来源不可用和质量无法通过等错误则结束为 `FAILED`。

## 9. 生题相关模块

| 环节 | 实现位置 | 作用 |
| --- | --- | --- |
| 作业创建、来源识别及查询 | [jobs.py](../backend/app/api/jobs.py) | 校验请求并持久化异步作业，提供状态查询。 |
| 资料上传和状态查询 | [knowledge.py](../backend/app/api/knowledge.py) | 接收文件、创建资料处理任务并报告处理状态。 |
| 资料解析与索引 | [documents.py](../backend/app/worker/documents.py)、[knowledge_retrieval.py](../backend/app/worker/knowledge_retrieval.py) | 提取文档内容、分块/向量化并检索资料证据。 |
| 生题任务队列和发布 | [queue.py](../backend/app/worker/queue.py) | 领取租约、执行安全评估、分派工作流、重试及事务发布。 |
| 主题生题 | [workflow.py](../backend/app/worker/workflow.py) | 规划主题、搜索/评估证据、生成、核验和修复。 |
| 知识库生题 | [rag_workflow.py](../backend/app/worker/rag_workflow.py) | 聚焦检索或整份文档覆盖规划，并生成有原文依据的题目。 |
| 视频生题 | [video_workflow.py](../backend/app/worker/video_workflow.py) | 读取字幕或转写音频，并保留时间戳证据。 |
| 网页生题 | [webpage_workflow.py](../backend/app/worker/webpage_workflow.py) | 抽取单页正文并围绕网页证据生成题目。 |
| 生题适用性评估 | [no_quiz_workflow.py](../backend/app/worker/no_quiz_workflow.py) | 生成前判断输入是否适合用于学习练习。 |
| 小程序生题界面 | [generation.tsx](../frontend/src/features/generation.tsx)、[home.tsx](../frontend/src/features/home.tsx) | 提交生题请求、显示进度并承接成功题组。 |
