# AI 生题功能架构与流程图

> 本文描述当前代码中的生题实现，并标明尚未接入的扩展点。LangGraph 是当前可选的生题执行路径；配置项 `GENERATION_GRAPH_ENABLED` 默认值为 `false`，因此默认仍走兼容的 quiz-v2 路径。两条路径共用异步作业队列、模型请求封装、题目结构校验和结果持久化。

## 1. 系统组件总览

```mermaid
flowchart LR
    U[用户] --> FE[小程序生题界面\n输入主题或选择已保存主题]
    FE -->|POST /v1/generation-jobs\nIdempotency-Key| API[FastAPI 生题 API]
    FE -->|GET /v1/generation-jobs/{id}\n轮询状态和阶段| API

    API --> AUTH[登录态、输入格式、幂等、并发和配额校验]
    AUTH -->|创建 QUEUED 作业| DB[(PostgreSQL)]
    AUTH -->|读取开关| MODE{GENERATION_GRAPH_ENABLED?}
    MODE -->|false：默认| V2[记录 quiz-v2 规则版本]
    MODE -->|true：启用| SNAP[生成阶段模型策略快照\nquiz-v3 规则版本]
    V2 --> JOB[GenerationJob]
    SNAP --> JOB
    JOB --> DB

    WORKER[后台 Worker\n轮询并领取到期作业] --> DB
    DB -->|FOR UPDATE SKIP LOCKED\n租约与 lease token| WORKER
    WORKER --> ROUTE{按作业 rules_version 路由}
    ROUTE -->|quiz-v2| LEGACY[兼容线性生题路径]
    ROUTE -->|quiz-v3| GRAPH[LangGraph 工作流]

    GRAPH --> STAGE[阶段模型选择器]
    LEGACY --> AI[ChatAI 模型客户端]
    STAGE --> AI
    AI --> QWEN[Qwen]
    AI --> DS[DeepSeek]
    GRAPH --> SEARCH[检索适配器]
    LEGACY --> SEARCH
    SEARCH --> TAVILY[Tavily Search / Extract]
    SEARCH --> DB
    GRAPH --> DB
    LEGACY --> DB

    WORKER -->|通过门禁后原子写入| QUIZ[(Quiz + 展示所需引用证据)]
    QUIZ --> API
    API --> FE
    FE --> ATTEMPT[自动开始练习]
    ATTEMPT --> PRACTICE[答题、判分和讲解]

    WORKER -. 每次模型调用预留额度、状态和 token .-> CALLS[(GenerationModelCall)]
    CALLS --> DB
```

### 组件职责

| 组件 | 当前职责 |
| --- | --- |
| 小程序 | 发送主题/问题或已保存主题 key，轮询异步作业，成功后进入练习。 |
| `POST /v1/generation-jobs` | 校验输入、用户、幂等键、并发作业和每日配额；创建 `QUEUED` 作业。 |
| `GenerationJob` | 保存状态、处理阶段、失败信息、过期时间、租约、调用计数、规则版本、策略快照和 JSON checkpoint。 |
| Worker | 领取作业、运行 quiz-v2 或 LangGraph、处理重试/失败、保护租约、保存通过门禁的题组。 |
| LangGraph | 把规划、检索、证据评估、生成、结构校验、独立核验、补查/修题编排成显式状态流。 |
| 阶段模型选择器 | 根据作业入队时固定的策略，为规划、选材、生成、核验、修题分别创建/复用模型客户端。 |
| Tavily 适配器 | 搜索、按 URL 提取原文段落，规范来源字段，保留错误和 credits。 |
| `GenerationModelCall` | 记录模型阶段、provider、具体模型、调用状态、耗时及可获得的 token 用量，不保存密钥。 |
| `Quiz` | 只保存最终通过校验的题目、题目引用到的资料片段和规则版本。 |

## 2. 用户请求到异步作业的流程

### 当前两条生题执行路径

| 对比项 | 默认兼容路径 `quiz-v2` | 可选 LangGraph 路径 `quiz-v3` |
| --- | --- | --- |
| 开关 | `GENERATION_GRAPH_ENABLED=false` | 显式启用后只影响新作业 |
| 主题规划 | `resolve_topic` | `plan_topic`，增加焦点、freshness、发布日期窗口和域名偏好 |
| 检索/选材 | 两条查询检索后由 `select_sources` 选 evidence | Search 结果先经过来源/覆盖评估，必要时补查 |
| 出题/修题 | `generate` / `repair` | `generate_grounded` / `repair_grounded` |
| 质量核验 | 模型返回整组 `accepted/issues` | 逐题逐选项、逐要点绑定原文片段核验，并由程序校验判断结果和引文 |
| 模型配置 | 读取全局 provider/model | 每阶段策略可覆盖全局配置，入队时存快照 |
| 恢复 | Worker job checkpoint | 同一 GenerationJob checkpoint；图本身未配置 LangGraph checkpointer |

Worker 根据作业创建时保存的 `rules_version` 选择路径；部署时新 Worker 可继续处理旧作业。

```mermaid
sequenceDiagram
    autonumber
    actor User as 用户
    participant Mini as 小程序
    participant API as FastAPI
    participant DB as PostgreSQL
    participant Worker as Worker

    User->>Mini: 输入一个主题/问题，或选择已保存主题
    Mini->>API: POST /v1/generation-jobs + Idempotency-Key
    API->>API: 认证、Pydantic 格式校验、主题 normalize
    API->>DB: 锁定用户行，检查重复请求、进行中作业与配额
    alt 幂等键对应相同请求
        DB-->>API: 返回原作业
    else 配置了已保存主题
        API->>DB: 读取 SavedTopic
        API->>API: 判断证据是否仍可复用
    else 新文字主题
        API->>API: 创建新任务上下文
    end
    API->>API: 读取 generation_graph_enabled
    alt 图路径启用
        API->>API: 解析并固定五阶段模型策略快照
        API->>DB: 保存 quiz-v3 + model_policy + checkpoint
    else 默认兼容路径
        API->>DB: 保存 quiz-v2，不创建阶段模型快照
    end
    API-->>Mini: 202 + jobId + QUEUED
    Worker->>DB: 领取作业并创建带 token 的短期租约
    loop 直到成功、不可重试失败或过期
        Mini->>API: GET /v1/generation-jobs/{jobId}
        API->>DB: 查询当前状态、phase、结果或失败
        API-->>Mini: QUEUED / RUNNING / SUCCEEDED / FAILED
    end
    Worker->>DB: 通过全部门禁后写入 Quiz 并置 SUCCEEDED
    API-->>Mini: SUCCEEDED + quizId + quizExpiresAt
    Mini->>API: POST /v1/attempts
    API-->>Mini: 打开正式练习
```

**入队要点：**

- 当前 API 输入是 `topic`（最多 80 字）或 `topicKey`，二者必须且只能有一个。
- API 执行账户认证、主题格式检查、幂等校验、账户级并发保护和每日配额预留。
- 图模式创建时，阶段策略配置会被快照化。之后改环境配置不会改变已排队任务的模型路由。
- 对尚新鲜且符合复用规则的 `SavedTopic` 可直接复用主题和证据；需要更新时回到检索流程。
- 页面用 jobId 轮询；生成成功后自动创建答题 attempt。用户输入不会同步等待模型完成。

## 3. 当前 LangGraph 主流程

LangGraph state 包含输入来源、主题文本/key、checkpoint、修题标记，以及执行中产生的 intent、passages、topic、candidate、validated quiz、issues、补查模式和来源信息。节点通过 `GenerationContext` 获得 Worker 与当前租约。数据库 checkpoint 由应用 Worker 管理，**不是 LangGraph 内置 checkpoint saver**。

```mermaid
flowchart TD
    START((START)) --> PREP[prepare_input\n从 DB checkpoint 恢复候选题/已批准结果]
    PREP --> ROUTE{input_route}
    ROUTE -->|已有 approvedQuiz| FINAL[finalize_quiz]
    ROUTE -->|已有 topic| LOAD[load_saved_evidence]
    ROUTE -->|新主题| PLAN[resolve_topic\n规划范围、考点和搜索计划]

    PLAN --> SEARCH[search_sources\n执行 initial 检索或恢复已缓存结果]
    LOAD --> ASSESS[assess_evidence]
    SEARCH --> ASSESS

    ASSESS -->|资料足够| EXIST{checkpoint 有候选题?}
    EXIST -->|否| GEN[generate_candidate]
    EXIST -->|是| STRUCT[validate_structure]
    ASSESS -->|资料覆盖不足且预算允许| SUPP[retrieve_more_evidence\ncoverage 补查]
    ASSESS -->|检索暂时失败且可重试| ERR[抛出可重试错误\n队列按退避时间重排]
    ASSESS -->|证据仍不足/预算不足| FAIL[停止并返回 SOURCE_INSUFFICIENT]

    SUPP -->|coverage 补查| ASSESS
    GEN --> STRUCT
    STRUCT -->|结构合法| REVIEW[review_candidate\n逐题独立核验答案与引用]
    STRUCT -->|结构错误| REPAIR[repair_candidate\n最多一次修正]

    REVIEW -->|每题、考点、出处均通过| FINAL
    REVIEW -->|需要新证据且可以补查| SUPP_REVIEW[retrieve_more_evidence\nreview 补查]
    SUPP_REVIEW --> STRUCT
    REVIEW -->|答案冲突、unknown、引用/质量问题| REPAIR
    REPAIR --> STRUCT
    REPAIR -->|第二次仍失败或超过预算| FAIL_QUALITY[GENERATION_QUALITY_FAILED]

    FINAL --> END((END))
```

### LangGraph 节点与决策

| 节点 / 条件 | 做什么 | 失败或分支行为 |
| --- | --- | --- |
| `prepare_input` | 读入 API 已保存的 checkpoint；恢复 topic、候选题和已批准结果。 | 曾启动修题但修正结果未落 checkpoint 时按超时失败处理，避免重复派发。 |
| `input_route` | 路由到已批准结果、已保存证据或新主题规划。 | 当前只识别 `question` 与 `saved_topic` 两类来源。 |
| `resolve_topic` | `plan_topic` 返回规范主题名、范围、最多两条查询、学习焦点、新旧程度、日期窗口、偏好域名和 specialty。 | 主题无法识别/范围需澄清时返回 `TOPIC_NEEDS_CLARIFICATION`。 |
| `search_sources` | 新主题执行 initial Tavily 检索；已缓存的检索结果则恢复。 | Search 报错被保留为 `SearchError`，后续按可重试性决定补查或重排作业。 |
| `assess_evidence` | 过滤不适用于日期/版本的资料；调用来源评估模型选段并判断核心考点覆盖、冲突和充分性。 | 不充分时，如果还剩至少 3 次模型调用预算，发起一次 coverage 补查；仍不足则停止，不带着空证据出题。 |
| `retrieve_more_evidence` | 对覆盖缺口或核验查询重新搜索；coverage 缺段时可对最多 3 个已发现 URL 调 Tavily Extract。 | 新段去重合并后重新评估；review 补查后回到题目结构校验。 |
| `generate_candidate` | 以范围及选定证据生成 12 题和知识要点，并写入 checkpoint。 | 模型只生成候选题，不直接发布。 |
| `validate_structure` | 严格解析 schema、题量/题型、唯一题干与 ID、答案 ID、连续 A/B/C/D、引用 ID 等。 | 不通过转入一次 repair；后续仍不通过则拒绝题组。 |
| `review_candidate` | 隐藏式独立核验每道题和每个要点：逐个判断选项 supported / excluded / unknown，并核对引用。 | 有查询线索时可进入 review 补查；其余缺陷进入一次 repair 或最终拒绝。 |
| `repair_candidate` | 按错误信息重写缺陷题，可更换考点并选用已有/补充证据；不重复派发。 | 修复次数最多一次；仍有质量缺陷返回 `GENERATION_QUALITY_FAILED`。 |
| `finalize_quiz` | 仅输出通过门禁的 quiz，并筛选题目/要点实际引用的证据。 | Worker 再检查租约后，在数据库事务内发布。 |

## 4. Tavily 检索与证据流

```mermaid
flowchart LR
    INPUT[主题输入] --> PLAN[主题规划模型\nTopicPlan]
    PLAN --> TERMS[search_terms\n清理并最多保留 2 条公开检索词]
    TERMS --> POLICY{检索策略}
    POLICY -->|普通主题| BASIC[basic depth]
    POLICY -->|专业主题或补查| ADV[advanced depth]
    POLICY -->|current| AGE[按策略加缓存年龄限制]
    POLICY -->|publication_window| DATE[加入发布日期窗口]
    POLICY -->|preferredDomains| DOMAIN[设置优先域名]
    BASIC --> TAVILY[Tavily Search]
    ADV --> TAVILY
    AGE --> TAVILY
    DATE --> TAVILY
    DOMAIN --> TAVILY
    TAVILY --> RAW[结果段落 + URL + 标题 + 发布时间 + credits]
    RAW --> DURABLE[按 batch 写入 GenerationJob.checkpoint]
    DURABLE --> FILTER[来源时间适用性过滤]
    FILTER --> ASSESS[来源核验模型\n证据 ID / 覆盖焦点 / 冲突 / 缺少查询]
    ASSESS --> OK{证据充分?}
    OK -->|是| SELECTED[Topic.evidence\n最多 16 段，可追溯来源]
    OK -->|否，缺少段落| SUPPLEMENT[一次 coverage 补查]
    SUPPLEMENT --> EXTRACT{已有 URL 但尚无可用段落?}
    EXTRACT -->|是，最多 3 URL| TAVILY_EXTRACT[Tavily Extract]
    EXTRACT -->|否| TAVILY
    TAVILY_EXTRACT --> FILTER
    OK -->|否，无法补足| STOP[结束作业\n不以“材料没写”推断选项错误]
```

**当前检索约束：**

- 查询词会去重、限制条数与长度，并过滤 URL、邮箱、长数字和换行，避免原始私人文本直接进入外部搜索词。
- 单次搜索最多 6 个结果、每源最多 3 个文本段；候选 passage 全组最多 16 段，主题证据最少 2 段。
- `stable` 不做发布日期窗口过滤；`current` 仅接受近 7 天发布材料并限制搜索缓存年龄；`publication_window` 按明确的来源发布日期过滤。事件发生日期不会冒充资料发布日期。
- Search batch 和尝试次数在调用前后写入作业 checkpoint；重启后可恢复成功结果，不重复已完成的检索批次。
- URL Extract 不是每个主题的必经调用；在 coverage 补查有 URL、但没有足够原始证据段时才对最多 3 个 URL 批量提取。
- 来源筛选偏好官方网站、原始文献、官方文档及权威机构；同源重复段落会去重并保留引用 ID。

## 5. 质量门禁：避免把“不知道”误判为“错误”

```mermaid
flowchart TD
    CANDIDATE[候选题与各自 evidenceIds] --> SCHEMA[结构校验\n12 题、题型齐全、选项编号连续]
    SCHEMA --> INDEP[独立核验模型\n看题干、选项和证据，不沿用拟定答案]
    INDEP --> PEROPTION{每题逐项分类}
    PEROPTION --> SUP[supported\n成立且引用可核验]
    PEROPTION --> EXC[excluded\n有证据证明不成立且引用可核验]
    PEROPTION --> UNKNOWN[unknown\n材料没写、资料冲突或推论不可靠]
    SUP --> ALIGN{与拟定答案一致?}
    EXC --> ALIGN
    UNKNOWN --> SEARCHQ{有公开事实查询线索?}
    SEARCHQ -->|有且预算允许| RETRIEVE[补充搜索并再次核验]
    RETRIEVE --> INDEP
    SEARCHQ -->|无/仍不确定| REWRITE[一次修题：换成有依据且有学习价值的考点]
    ALIGN -->|是，且全部引用有效| PASS[允许发布]
    ALIGN -->|否| REWRITE
    SCHEMA -->|格式错误| REWRITE
    REWRITE --> RESOLVE{修题后能否完整核验?}
    RESOLVE -->|能| PASS
    RESOLVE -->|不能| NO_PUBLISH[拒绝整组题\nGENERATION_QUALITY_FAILED]
```

核验规则中的关键语义：

1. `unknown` 不等于 `excluded`。材料未提某个选项时，不把它当作错项；这类题必须补查、换题或拒绝发布。
2. 标答包含未被支持的选项，或有证据排除的选项却列入标答，均与核验结果冲突，不能发布。
3. 多选题如果所有选项都被核验为正确，会被拒绝并要求替换干扰项，避免硬编错项。
4. 每道题和每条知识要点必须绑定可追溯的材料 ID；核验成功后系统生成讲解并只保留实际被引用的证据段。
5. 合理的同义表达可以通过核验；题目不得依赖题干没说的“主要”“典型”等主观标准来排除选项。

## 6. 调用、恢复和失败处理

```mermaid
stateDiagram-v2
    [*] --> QUEUED
    QUEUED --> RUNNING: Worker 领取\n创建 lease token
    RUNNING --> RUNNING: 节点 checkpoint / phase 更新
    RUNNING --> QUEUED: 可重试错误且尚有预算\n指数退避后再次领取
    RUNNING --> SUCCEEDED: 题组通过门禁\n同一事务写 Quiz 和成功状态
    RUNNING --> FAILED: 不可重试、质量不合格、预算耗尽或过期
    RUNNING --> RUNNING: 租约过期后新 Worker 重领\n恢复同一 checkpoint
    SUCCEEDED --> [*]
    FAILED --> [*]
```

- 作业按 `QUEUED` 和到期租约领取，使用数据库行锁与 lease token 避免多个 Worker 同时发布同一任务。
- 每个模型请求发出前，在检查租约有效后原子增加 `call_count`、设置 phase/租约时间并创建 `GenerationModelCall(status=pending)`；再实际调用模型。
- 成功或失败后更新调用状态、耗时及已知输入/缓存/输出 token。租约失效后到达的响应标记为 late，不越过发布保护。
- Graph job 的模型上限由设置控制，默认配置至少容纳 4 次调用；主题规划、来源评估、生成、核验、补查、修题均消耗同一预算，最多修题一次。
- 可重试的 provider/search 错误按退避策略重新排队；质量失败、明确不可重试错误、预算耗尽或任务到期终止。
- 题目发布时再次验证 lease token。checkpoint 里已有候选内容但没有最终通过状态，不等于已向用户发布。

## 7. 模型路由与成本观测

LangGraph 作业入队时固化五个阶段的策略：

| 阶段 | 当前调用 |
| --- | --- |
| `planning` | `plan_topic`：主题范围、考点、检索计划 |
| `sources` | `assess_sources`：检索段落选择与覆盖判断 |
| `generation` | `generate_grounded`：题目候选生成 |
| `review` | `review_grounded`：选项与要点独立核验 |
| `repair` | `repair_grounded`：一次缺陷修正 |

未配置阶段继承全局 provider/model/timeout。阶段显式覆盖会校验对应供应商密钥；缺失密钥或策略版本无效时返回配置错误，不静默切换供应商。模型调用记录包含阶段、provider、model、状态、耗时和 token 用量；日志不记录完整提示词、题目文本或密钥。费用按可得用量和核实过的价格估算；缓存拆分或账单不完整时将费用标为未知，不按零计算。

## 8. 当前版本边界与后续接入点

以下输入能力**尚未实现**，不属于现行生题链路：

```mermaid
flowchart LR
    NEW[未来统一输入入口] --> SENS[敏感信息识别与处置]
    SENS --> CLASSIFY{输入类型路由}
    CLASSIFY --> TEXT[问题/主题]
    CLASSIFY --> URL[普通网址]
    CLASSIFY --> VIDEO[视频链接]
    CLASSIFY --> ARTICLE[长文章]
    TEXT --> NORMALIZE[统一解析为 GenerationInput]
    URL --> FETCH[网页读取与清洗]
    VIDEO --> TRANSCRIPT[字幕/转录获取]
    ARTICLE --> CHUNK[长文切块与证据定位]
    FETCH --> NORMALIZE
    TRANSCRIPT --> NORMALIZE
    CHUNK --> NORMALIZE
    NORMALIZE --> CURRENT[当前 prepare_input / resolve_topic / evidence 流程]
```

建议扩展时在 API 输入校验之后、当前 `resolve_topic` 之前增加输入预处理/类型路由，统一输出 `GenerationInput` 和来源元数据；后续获取到的网页、视频转录或文章片段再统一转成带来源 URL/位置/发布时间的 evidence。敏感信息检查应在任何外部模型和 Tavily 请求之前执行。此图只标示扩展插槽，不表示这些能力已经上线。

## 9. 关键实现文件

| 范围 | 文件 |
| --- | --- |
| 生题 API、作业创建和状态查询 | [jobs.py](../backend/app/api/jobs.py) |
| LangGraph state、节点、条件边和编排 | [workflow.py](../backend/app/worker/workflow.py) |
| Worker 领取/租约、模型请求预算、路由快照、checkpoint 和最终发布 | [queue.py](../backend/app/worker/queue.py) |
| Qwen / DeepSeek 客户端、提示词、结构化模型输出和 token 采集 | [ai.py](../backend/app/worker/ai.py) |
| Tavily Search / Extract、段落规范化和来源字段 | [search.py](../backend/app/worker/search.py) |
| freshness、搜索策略、主题计划、来源覆盖规则 | [retrieval.py](../backend/app/worker/retrieval.py) |
| 持久化检索批次、恢复和 passage 合并 | [job_search.py](../backend/app/worker/job_search.py) |
| 逐题独立判定、原文引用验证和通过/拒绝判定 | [quality.py](../backend/app/worker/quality.py) |
| 题组 schema、答案和选项基本约束 | [quizzes.py](../backend/app/domain/quizzes.py) |
| 全局与五阶段模型设置 | [config.py](../backend/app/config.py) |
| GenerationJob、Quiz、SavedTopic、GenerationModelCall 数据结构 | [db.py](../backend/app/db.py) |
| 前端发起作业、状态轮询和进入练习 | [client.ts](../frontend/src/api/client.ts)、[generation.tsx](../frontend/src/features/generation.tsx) |
