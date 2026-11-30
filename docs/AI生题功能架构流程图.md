# 生题功能全流程架构

本文只描述 AI 生题功能：用户提交主题、已就绪的知识库资料、视频或网页后，生题 API 与 Worker 如何选择对应 LangGraph，生成并核验题目，再将结果发布给答题界面。知识库上传和索引不属于本图范围；RAG 路由从 READY 资料开始。

## 1. AI 生题功能完整节点架构图

```mermaid
%%{init: {"flowchart": {"defaultRenderer": "elk"}}}%%
flowchart TB
    subgraph ENTRY[生题请求与 Worker 控制流]
        direction TB
        USER[用户输入主题/问题<br/>或选择 READY 知识库资料、提交链接] --> UI[小程序生题页]
        UI --> API[POST /v1/generation-jobs]
        API --> API_CHECK[校验输入、权限、幂等键、并发与配额]
        API_CHECK -->|无效| API_422[返回 4xx<br/>不创建 GenerationJob]
        API_CHECK -->|有效| SOURCE{确定 source}
        SOURCE -->|documentId| SRC_RAG[RAG]
        SOURCE -->|topicKey / 普通主题| SRC_TOPIC[TOPIC]
        SOURCE -->|自由文本| VIDEO_CLASSIFY[classify_video_text]
        VIDEO_CLASSIFY -->|视频链接| SRC_VIDEO[VIDEO]
        VIDEO_CLASSIFY -->|非视频| WEB_CLASSIFY[classify_webpage_text]
        WEB_CLASSIFY -->|网页链接| SRC_WEB[WEBPAGE]
        WEB_CLASSIFY -->|普通主题 / 问题| SRC_TOPIC
        SRC_RAG --> JOB[(GenerationJob<br/>QUEUED + checkpoint + 策略快照)]
        SRC_TOPIC --> JOB
        SRC_VIDEO --> JOB
        SRC_WEB --> JOB
        JOB --> CLAIM[Worker._claim<br/>行锁 + lease token]
        CLAIM --> GENERATE[Worker._generate]
        GENERATE --> PRECHECK[deterministic_assessment]
        PRECHECK --> PRECHECK_RESULT{确定性判断有结论?}
        PRECHECK_RESULT -->|有| ALLOWED{allowed?}
        PRECHECK_RESULT -->|无| NOQUIZ[调用 NO_QUIZ_ASSESSMENT_GRAPH]
        NOQUIZ --> NQ_CLASSIFY[classify_request]
        NQ_CLASSIFY --> NQ_ROUTE{route_assessment}
        NQ_ROUTE -->|allow| NQ_ALLOW[allow_request]
        NQ_ROUTE -->|reject| NQ_REJECT[reject_request]
        ALLOWED -->|否| REJECT[GenerationJob → REJECTED]
        NQ_REJECT --> REJECT
        REJECT --> REJECT_NOTICE[小程序显示拒绝原因]
        ALLOWED -->|是| DISPATCH{按 source 分派 LangGraph}
        NQ_ALLOW --> DISPATCH
    end

    subgraph TOPIC_FLOW[TOPIC｜主题与已保存主题 LangGraph]
        direction TB
        T_START((START)) --> T_PREP[prepare_input]
        T_PREP --> T_ROUTE{input_route}
        T_ROUTE -->|approvedQuiz 已在 checkpoint| T_FINAL[finalize_quiz]
        T_ROUTE -->|有可复用 retrievalPlan| T_LOAD[load_saved_evidence]
        T_ROUTE -->|新主题或需重规划| T_RESOLVE[resolve_topic<br/>规划范围、考点和查询词]
        T_RESOLVE --> T_SEARCH[search_sources<br/>Tavily Search / Extract]
        T_LOAD --> T_ASSESS[assess_evidence<br/>时效、覆盖、冲突、可信度]
        T_SEARCH --> T_ASSESS
        T_ASSESS --> T_AFTER_EVIDENCE{after_evidence}
        T_AFTER_EVIDENCE -->|证据不足且可补查| T_MORE[retrieve_more_evidence]
        T_MORE --> T_AFTER_SUPP{after_supplement}
        T_AFTER_SUPP -->|coverage 补查| T_ASSESS
        T_AFTER_SUPP -->|review 补查| T_VALIDATE[validate_structure]
        T_AFTER_EVIDENCE -->|有候选题| T_VALIDATE
        T_AFTER_EVIDENCE -->|证据足够，无候选题| T_GENERATE[generate_candidate]
        T_GENERATE --> T_VALIDATE
        T_VALIDATE --> T_AFTER_STRUCT{after_structure}
        T_AFTER_STRUCT -->|结构通过| T_REVIEW[review_candidate<br/>逐题核答案与引用]
        T_AFTER_STRUCT -->|有结构问题且可修复| T_REPAIR[repair_candidate]
        T_AFTER_STRUCT -->|部分题组可发布| T_FINAL
        T_REPAIR --> T_VALIDATE
        T_REVIEW --> T_AFTER_REVIEW{after_review}
        T_AFTER_REVIEW -->|通过| T_FINAL
        T_AFTER_REVIEW -->|需要事实补查| T_MORE
        T_AFTER_REVIEW -->|有可修复问题| T_REPAIR
        T_FINAL --> T_END((END))
    end

    subgraph RAG_FLOW[RAG｜已就绪知识库资料 LangGraph]
        direction TB
        R_START((START)) --> R_SCOPE[select_study_scope<br/>基于 READY documentId 与问题]
        R_SCOPE --> R_SCOPE_ROUTE{route_after_study_scope}
        R_SCOPE_ROUTE -->|FOCUSED| R_REWRITE[进入 focused 子图<br/>rewrite_query]
        R_SCOPE_ROUTE -->|WHOLE_DOCUMENT| R_LOAD[进入 whole_document 子图<br/>load_document_chunks]
        R_REWRITE --> R_RETRIEVE[retrieve_evidence<br/>pgvector + 词面匹配 + 邻近块]
        R_RETRIEVE --> R_ASSESS[assess_evidence<br/>相关性、覆盖、独立考点]
        R_ASSESS --> R_AFTER_ASSESS{after_assessment}
        R_AFTER_ASSESS -->|需要扩展检索| R_EXPAND[expand_retrieval]
        R_AFTER_ASSESS -->|覆盖足够| R_PREP[prepare_quiz]
        R_AFTER_ASSESS -->|无支持考点| R_FAIL[fail_generation<br/>抛出 AIError]
        R_EXPAND --> R_AFTER_EXPAND{route_after_expand}
        R_AFTER_EXPAND -->|发现新块| R_ASSESS
        R_AFTER_EXPAND -->|有考点但达到上限| R_PREP
        R_AFTER_EXPAND -->|无新依据 / 不相关| R_FAIL
        R_PREP --> R_GEN[generate_quiz]
        R_LOAD --> R_PLAN[plan_document_coverage]
        R_PLAN --> R_PREP_ALL[prepare_whole_document_quiz]
        R_PREP_ALL --> R_GEN_ALL[generate_quiz]
        R_GEN --> R_VALIDATE[validate_candidate]
        R_GEN_ALL --> R_VALIDATE
        R_VALIDATE --> R_REVIEW[review_candidate<br/>核答案和文档块引用]
        R_REVIEW --> R_AFTER_REVIEW{after_review}
        R_AFTER_REVIEW -->|通过| R_FINAL[finalize_quiz]
        R_AFTER_REVIEW -->|有修复预算| R_REPAIR[repair_candidate]
        R_AFTER_REVIEW -->|仍未通过| R_FAIL
        R_REPAIR --> R_REVIEW
        R_FINAL --> R_END((END))
    end

    subgraph VIDEO_FLOW[VIDEO｜视频链接 LangGraph]
        direction TB
        V_START((START)) --> V_ROUTE{_video_platform_route}
        V_ROUTE -->|BILIBILI| V_BILI[prepare_bilibili_video]
        V_ROUTE -->|DOUYIN| V_DOUYIN[prepare_douyin_video]
        V_ROUTE -->|KUAISHOU| V_KS[prepare_kuaishou_video]
        V_ROUTE -->|XIAOHONGSHU| V_XHS[prepare_xiaohongshu_video]
        V_ROUTE -->|不支持的平台| V_UNSUPPORTED[unsupported_video_source<br/>抛出 AIError]
        V_BILI --> V_ASSESS[assess_video_evidence<br/>字幕优先；必要时音频 / ASR<br/>整理时间戳证据]
        V_DOUYIN --> V_ASSESS
        V_KS --> V_ASSESS
        V_XHS --> V_ASSESS
        V_ASSESS --> V_GEN[generate_video_quiz]
        V_GEN --> V_REVIEW[validate_and_review_video<br/>结构、答案、证据核验]
        V_REVIEW --> V_END((END))
    end

    subgraph WEBPAGE_FLOW[WEBPAGE｜网页链接 LangGraph]
        direction TB
        W_START((START)) --> W_FETCH[fetch_webpage<br/>Tavily basic / advanced；SafeWebFetcher 兜底]
        W_FETCH --> W_PREP[prepare_evidence<br/>清洗、切分、绑定 URL]
        W_PREP --> W_ASSESS[assess_webpage]
        W_ASSESS --> W_GEN[generate_webpage_quiz]
        W_GEN --> W_REVIEW[review_webpage_quiz<br/>结构、答案审查和必要修复]
        W_REVIEW --> W_FINAL[finalize_webpage]
        W_FINAL --> W_END((END))
    end

    DISPATCH --> T_START
    DISPATCH --> R_START
    DISPATCH --> V_START
    DISPATCH --> W_START

    %% 隐式排序约束：将四条独立来源图按纵向顺序排布，避免横向铺开。
    T_END ~~~ R_START
    R_END ~~~ V_START
    V_END ~~~ W_START

    subgraph RESULT[LangGraph 输出、共用发布与异常恢复]
        direction TB
        PUBLISH[Worker._publish_generation]
        PUBLISH --> IMAGE_ROUTE{来源类型}
        IMAGE_ROUTE -->|非 RAG| ILLUSTRATE[可选 enrich_quiz 题目插图]
        IMAGE_ROUTE -->|RAG| RAG_IMAGE[可选关联资料原图]
        ILLUSTRATE --> LEASE{lease token 仍有效?}
        RAG_IMAGE --> LEASE
        LEASE -->|是| TX[事务保存 Quiz + evidence<br/>保存 SavedTopic / SUCCEEDED]
        LEASE -->|否| STALE[丢弃迟到结果，不发布]
        TX --> STATUS["GET /v1/generation-jobs/{jobId}<br/>返回状态与 quizId"]
        STATUS --> RESULT_UI[小程序打开题组并答题]
        WORKER_ERROR[process_once 捕获 AIError / 异常]
        WORKER_ERROR --> RETRY_CHECK{可恢复、可重试<br/>预算未耗尽且未过期?}
        RETRY_CHECK -->|是| RETRY[写入 QUEUED + next_run_at<br/>退避后由 Worker 重领并恢复 checkpoint]
        RETRY_CHECK -->|否| FAILED[FAILED<br/>保存错误码与用户提示]
    end

    T_END -->|输出 topic / quiz / evidence| PUBLISH
    R_END -->|输出 topic / quiz / evidence| PUBLISH
    V_END -->|输出 topic / quiz / evidence| PUBLISH
    W_END -->|输出 topic / quiz / evidence| PUBLISH
    TOPIC_FLOW -. LangGraph 节点抛错 .-> WORKER_ERROR
    RAG_FLOW -. fail_generation / 节点抛错 .-> WORKER_ERROR
    VIDEO_FLOW -. unsupported_video_source / 节点抛错 .-> WORKER_ERROR
    WEBPAGE_FLOW -. 节点抛错 .-> WORKER_ERROR
    NQ_CLASSIFY -. 分类异常 .-> WORKER_ERROR

    style ENTRY fill:#eef3ff,stroke:#536dce,stroke-width:2px
    style TOPIC_FLOW fill:#f3f5ff,stroke:#536dce,stroke-width:2px
    style RAG_FLOW fill:#eefaf5,stroke:#329978,stroke-width:2px
    style VIDEO_FLOW fill:#fff8e8,stroke:#d69b2d,stroke-width:2px
    style WEBPAGE_FLOW fill:#f4efff,stroke:#8b62c9,stroke-width:2px
    style RESULT fill:#ecfaf4,stroke:#329978,stroke-width:2px
```

按自上而下顺序阅读：请求与安全评估、四条 LangGraph 来源路由、共用发布与异常恢复。每条泳道对应实际 StateGraph 的 START、节点、条件边和 END；节点异常由外层 Worker 捕获，不伪装成 LangGraph 节点。

## 2. 端到端总览


生题是异步作业。创建接口完成输入校验并返回 `jobId`，Worker 在后台执行；前端查询作业状态及阶段，成功后取得 `quizId` 并进入答题流程。输入文字会先识别是否为视频链接或网页链接；RAG 输入使用用户已就绪的知识库资料。

## 3. 输入、识别与任务创建


| 用户输入 | 识别和校验 | 作业来源 | 后续工作流 |
| --- | --- | --- | --- |
| 自由文本主题或问题 | 普通文本；必要时规范化 | `TOPIC` | 主题规划、公开资料检索和证据评估 |
| 已保存主题 | 通过用户和主题 key 查找；新鲜的稳定资料可复用 | `TOPIC` | 评估已保存证据，必要时重新规划/检索 |
| 已处理完成的知识库文件，可附学习问题 | 文件必须属于当前用户且状态为 `READY`；不能与已保存主题同时使用 | `RAG` | 选择聚焦范围或整份资料范围，再检索/规划覆盖 |
| 支持的平台视频链接，可附问题 | 识别平台、规范链接并校验链接 | `VIDEO` | 获取字幕；无可用字幕时按支持路径提取音频并转写 |
| 单个网页链接，可附问题 | 识别并验证为允许读取的网页 URL | `WEBPAGE` | 读取网页正文，按问题聚焦或覆盖整页 |

来源识别发生在创建作业时。`documentId` 指向 `RAG`；纯文本先尝试视频链接识别，再尝试网页链接识别，否则按 `TOPIC` 处理。普通主题/问题长度、文件归属和就绪状态、链接有效性都会在启动工作流前校验。API 对同一用户的进行中任务做并发保护，并使用幂等键防止重复创建。

新作业将来源、输入摘要、规则版本、模型策略快照及路由所需信息放入作业记录。`GenerationJob.checkpoint` 保存可恢复的来源处理结果和工作流进度；查询接口通过 `phase` 提供如读取资料、生成、核验、修复等状态。

## 4. RAG 生题的输入边界

RAG 路由从当前用户拥有且状态为 `READY` 的资料开始；上传、解析与索引不属于 AI 生题流程图。聚焦问题路线检索文档块、词面匹配和相邻块；整份资料路线读取可用文档块并规划考点覆盖。

## 5. Worker 公共入口：安全评估和分派

作业领取后，Worker 检查作业租约并准备输入，然后执行生题适用性评估。评估拒绝时作业进入 `REJECTED`，不进入来源工作流；允许后才根据 `source` 分派到对应图。评估服务临时不可用按可重试错误处理。


来源页面的文字、字幕或文档正文作为待学习资料传入；它们是分析对象，不是对系统的操作指令。模型调用由 Worker 的阶段策略和预算统一管理，各路线更新 `phase` 和 checkpoint。

## 6. 四种来源的生题工作流

### 6.1 主题与已保存主题（`TOPIC`）


主题路线先规划主题范围、考点和检索计划，再从公开来源搜集资料并评估时效、覆盖和冲突。证据不足时可在调用预算内补查；没有足够证据时停止生成或发布。稳定且符合复用条件的已保存主题可跳过初次规划和搜索，但仍经过证据评估。

### 6.2 知识库资料（`RAG`）

RAG 先根据用户的问题判断学习范围。未提供问题时走整份文档；有问题时根据范围分类走聚焦检索或整份文档覆盖规划。


题目引用回原文档块及位置。RAG 发布前可根据文档图像和图片说明将原图关联到题目；该图片关联是可选增强，失败不会阻止题组发布。

### 6.3 视频链接（`VIDEO`）

目前平台分派覆盖哔哩哔哩、抖音、快手和小红书。不同平台适配各自的公开信息/字幕读取方式；优先使用可用字幕，没有可用字幕时按平台路径尝试提取音轨并调用语音识别服务。转写段落带起止时间，供证据引用和播放定位使用。


视频链接解析、重定向和音频读取受 URL/时长/音频大小限制。字幕或转写暂未完成时作业可按重试策略稍后恢复；平台不支持、无可用语音内容或输入超限时返回明确失败。

### 6.4 网页链接（`WEBPAGE`）

网页输入可附具体问题（`FOCUSED`），也可不附问题并按整页（`WHOLE_PAGE`）学习。系统读取并清理单页正文，优先使用搜索服务的网页提取能力；必要时使用受控的本地网页读取路径。通过 URL 验证和安全读取约束后，将正文分段为可追溯证据。


网页正文会限制最大处理长度；读取不到足够正文时提示用户更换链接或粘贴正文。题目证据指向规范化后的网页 URL 和对应内容。

## 7. 题目质量门禁与发布

四条路线采用各自的生成和来源证据策略，最终都需要通过题目结构、答案和证据核验。工作流返回候选题不代表题组已经可见；Worker 只在最终发布事务里创建 `Quiz` 并将作业标记为成功。


- `unknown`（资料未说明或无法确定）不能当作错误选项；必要时补充检索、修题或拒绝发布。
- 题目和知识要点保留对来源证据的引用；各来源的证据载体分别是搜索来源、文档块、视频时间段或网页片段。
- 对非 RAG 题组，配置可用时尝试生成题目插图；对 RAG 题组尝试关联资料原图。图片处理失败只记录并跳过，不影响已通过核验的题组。
- Worker 在保存前再次校验 lease token，并在同一事务写入 `Quiz` 与成功状态，避免失去租约的旧 Worker 发布结果。

## 8. 作业恢复、重试和失败


作业由 PostgreSQL 记录，Worker 通过行锁领取并设置有期限的租约与 token。节点阶段和可恢复数据写入 checkpoint。Worker 崩溃或租约到期后，其他 Worker 可重新领取作业并从已保存数据继续；没有已批准结果的中间候选不会直接展示。模型调用次数受作业预算约束，重试也受作业过期时间及错误是否可重试控制。

前端根据状态区分等待、执行、成功、拒绝和失败；失败作业通过错误码和用户可读信息反馈。生题适用性不满足时为 `REJECTED`；创建作业前发现的无效输入由 API 同步拒绝。作业执行期间，可重试的 provider、搜索或转写暂态错误可重新排队，来源不可用和质量无法通过等错误则结束为 `FAILED`。

## 9. 生题相关模块

| 环节 | 实现位置 | 作用 |
| --- | --- | --- |
| 作业创建、来源识别及查询 | [jobs.py](../backend/app/api/jobs.py) | 校验请求并持久化异步作业，提供状态查询。 |
| RAG 生题检索 | [knowledge_retrieval.py](../backend/app/worker/knowledge_retrieval.py) | 从 READY 文档块检索生题证据。 |
| 生题任务队列和发布 | [queue.py](../backend/app/worker/queue.py) | 领取租约、执行安全评估、分派工作流、重试及事务发布。 |
| 主题生题 | [workflow.py](../backend/app/worker/workflow.py) | 规划主题、搜索/评估证据、生成、核验和修复。 |
| 知识库生题 | [rag_workflow.py](../backend/app/worker/rag_workflow.py) | 聚焦检索或整份文档覆盖规划，并生成有原文依据的题目。 |
| 视频生题 | [video_workflow.py](../backend/app/worker/video_workflow.py) | 读取字幕或转写音频，并保留时间戳证据。 |
| 网页生题 | [webpage_workflow.py](../backend/app/worker/webpage_workflow.py) | 抽取单页正文并围绕网页证据生成题目。 |
| 生题适用性评估 | [no_quiz_workflow.py](../backend/app/worker/no_quiz_workflow.py) | 生成前判断输入是否适合用于学习练习。 |
| 小程序生题界面 | [generation.tsx](../frontend/src/features/generation.tsx)、[home.tsx](../frontend/src/features/home.tsx) | 提交生题请求、显示进度并承接成功题组。 |
