# 视频链接生题

服务端从现有输入中自动识别视频链接，不需要小程序增加模式按钮。引用知识库文档时仍优先走 RAG；其余已支持的视频链接走独立 VIDEO 图；普通主题继续走联网搜索图。

支持公开的 Bilibili（`bilibili.com`、`m.bilibili.com`、`www.bilibili.com`、`b23.tv`）、Douyin（`douyin.com`、`www.douyin.com`、`v.douyin.com`）、Kuaishou（`kuaishou.com`、`www.kuaishou.com`、`m.kuaishou.com`、`v.kuaishou.com`）和 Xiaohongshu（`xiaohongshu.com`、`www.xiaohongshu.com`、`xhslink.com`、`www.xhslink.com`）单视频链接。已识别但未支持的平台会提示不支持，不会被当作学习主题搜索。支持范围以项目精确主机名白名单为准。

VIDEO LangGraph 在入口按已识别的平台分发到四个独立解析节点：Bilibili 优先用 yt-dlp 公开字幕/媒体路径，解析失败或没有可用字幕时降级到 ALAPI 109；抖音、快手和小红书各自优先使用 ALAPI 109，仅在未配置 ALAPI 时走自己的公开解析路径。ALAPI 109 若拒绝某条分享链接，任务会明确失败，不再尝试需要会员权限的 ALAPI 68。每个节点产出带时间戳的转写或字幕后，才进入共用的证据评估、出题和核验节点。

## 内容处理

1. 检查分享链接和公开重定向，拒绝非公开网络地址、跳转越界和不安全地址。
2. Bilibili、抖音、快手和小红书的 ALAPI 分支会直接提交平台分享链接到 ALAPI 109 短视频文案提取 API；请求不包含平台 Cookie。接口返回标题、时长、口播全文和带毫秒时间戳的句子，提交任务按服务规则扣除额度，查询任务不另扣次数。任务 ID 写入作业检查点，worker 后续轮询同一任务，避免重复提交计费。网络超时导致提交结果不确定时不会自动重提，避免潜在重复扣费。
3. ALAPI 提取失败时明确返回错误，不自动切换到其他平台的提取器、签名逆向或挑战绕过。未配置 `ALAPI_TOKEN` 时，四个平台各自使用已有的公开匿名字幕/音轨处理路径；抖音匿名解析保留原有实现，小红书和快手仅使用 yt-dlp 可公开访问的内容。
4. Bilibili 从 yt-dlp 可见的平台字幕开始处理；先尝试人工字幕，再尝试自动字幕。评论和弹幕不作题目证据。
5. 没有可用字幕时只提取音轨，不保存视频文件。默认时长上限为 120 分钟、音频上限为 100 MiB，可通过 `VIDEO_MAX_DURATION_MINUTES` 和 `VIDEO_MAX_AUDIO_BYTES` 调整。
6. 音轨上传到私有 OSS，并生成 1 小时有效的 HTTPS 签名 URL。DashScope Qwen Audio Filetrans 异步任务 ID 写入作业检查点；后续 worker claim 查询原任务。转写成功或失败后删除音频对象；OSS 必须配置不超过 48 小时的对象生命周期策略，作为 worker 崩溃或清理失败的兜底。
7. 字幕或转写文本切成带起止时间的证据片段。模型只根据这些片段列出学习点、生成题目并进行逐题答案和引用核验；发布 1–24 道通过核验的题，0 道通过则失败。题目依据显示片段文本、标题和时间范围。

ALAPI 的抖音、快手、小红书路径，以及 Bilibili 的降级路径直接返回口播转写，不会再把这些视频音轨上传到 DashScope 或 OSS。若 Bilibili 的 yt-dlp 无字幕且未配置 ALAPI，处理状态会告知用户音轨将提交给配置的 DashScope 服务。公开视频解析不读取 Cookie、登录态或验证码，也不绕过 DRM。

## 配置

先在 DashScope 开通 Filetrans 服务，并按官方说明设置地域、API Key 与 Workspace。`VIDEO_ASR_REGION` 支持 `cn-beijing` 或 `ap-southeast-1`；Workspace 与 API Key 必须属于同一地域。音频暂存仅支持配置 HTTPS OSS Endpoint、私有 Bucket 和独立最小权限访问密钥。建议使用仅允许写入 `video-asr/`、读取签名对象和删除临时对象的角色/密钥，并配置 2 天自动过期生命周期。

```dotenv
ALAPI_TOKEN=your-alapi-token
VIDEO_ASR_REGION=cn-beijing
VIDEO_ASR_WORKSPACE=your-workspace-id
VIDEO_AUDIO_OSS_ENDPOINT=https://oss-cn-beijing.aliyuncs.com
VIDEO_AUDIO_OSS_BUCKET=private-video-audio
VIDEO_AUDIO_OSS_ACCESS_KEY_ID=...
VIDEO_AUDIO_OSS_ACCESS_KEY_SECRET=...
VIDEO_MAX_DURATION_MINUTES=120
VIDEO_MAX_AUDIO_BYTES=104857600
```

视频链接路由始终开启，不设置功能开关。字幕路径不需要 OSS 或 ASR 配置；如果字幕缺失但转写配置不完整，任务会失败关闭并说明配置问题。部署前仍需应用数据库迁移；如需支持无字幕视频，再配置 ASR、OSS 和对象生命周期策略。

不要把 API Token、OSS 密钥、签名 URL、音频或完整转写文本写入日志或提交到仓库。配置 ALAPI Token 后，抖音、快手、小红书的分享链接，以及 Bilibili 解析失败或无字幕时的链接会提交给 ALAPI 处理；服务商价格与扣额规则以 [ALAPI 109 文档](https://www.alapi.cn/api/109/api_document)为准。DashScope Filetrans 结果 URL 官方有效期为 24 小时；系统立即下载结果并只在作业检查点保留生成和恢复所需内容，作业成功后清理转写检查点，仅保留被题目引用的片段快照。

## 状态与错误

阶段包含 `RESOLVING_VIDEO`、`READING_CAPTIONS`、`TRANSCRIBING_AUDIO`、`GENERATING` 和 `VERIFYING`。视频处理中不显示估算百分比。失败码按链接无效、平台不支持、视频不可读、时长/音频超限、ASR 配置或提供方失败、无语音、依据不足和质量失败区分。公开视频解析和 ASR 提供方临时错误可按现有作业预算重试；验证/配置/依据类错误不切换到搜索或 RAG。

## 接口与部署检查

- 生题仍使用 `POST /v1/generation-jobs` 的 `topic` 输入字段，可附带不超过 80 字的学习问题；响应的 `source` 为 `VIDEO`。
- 应用 `0028_video_generation_source` 迁移，确认既有 `TOPIC`/`RAG` 作业数据未变。
- API 与所有 worker 必须部署相同代码和锁定依赖。worker 要能访问 Bilibili、Douyin、Kuaishou、Xiaohongshu 公网页面、ALAPI、媒体 CDN、DashScope 和 OSS；限制网络出口，拒绝私有/本地 IP。
- 验收短链、抖音 API 正常响应、抖音 API 加密/空响应后分享页回退、两种入口都不可用时的明确失败（且不进入 yt-dlp）、已失效/私密/登录限制视频、无字幕视频、ASR 排队恢复、失败清理、超过时长/大小、时间戳引用和 0 题失败。平台公开接口可能返回 `encrypt_data_miss`；该响应会触发分享页回退，若分享页同样不提供媒体信息，则当前视频仍无法匿名读取。

### 当前部署验收记录（2026-11-29）

- 数据库迁移 `0028_video_generation_source` 已应用。真实 Bilibili 视频 `BV1xx411c7mD` 经 worker 下载 34 分钟音轨、提交 DashScope Filetrans 并完成出题，成功发布 17 道题；结果含 `video_asr` 来源、片段时间戳和同一 BV 号的视频链接。字幕、mock ASR、检查点恢复、截止时间和小程序构建也通过。
- OSS Bucket 控制台确认 ACL 为私有、已启用阻止公共访问；`expire-video-audio-48h` 规则已启用，对象与碎片均在 2 天后删除。运行凭证实测私有上传、HTTPS 签名读取和删除成功；短语音及成功的真实转写均由流程清理暂存对象。首次中断的 worker 验收留下一个临时音频对象；应用 RAM 凭证没有列举对象的权限，不能即时定位删除，该对象由已验证的 2 天生命周期兜底。应用 RAM 凭证也没有读取生命周期配置的权限（API 返回 403），生命周期状态由已登录主账号控制台核对。
- DashScope `cn-beijing` Workspace 实际接受了短语音验收任务，也完成了真实 Bilibili 音轨转写；两条并发 Filetrans 任务同时提交并完成。控制台模型卡显示该 Filetrans 模型为 600 RPM；此次只验证了并发 2 个任务，没有压力测试账号上限。
- 两条 Douyin 短链均可跳转并解析到 aweme ID，但无法通过匿名公开视频接口取得媒体信息。最新复测时 iteminfo 返回 HTTP 200 空响应，分享页 HTTP 200 仅含 `video_(id)/page.itemId` 的 SSR 外壳，没有 `aweme_detail` 或媒体地址；此前也观测到 `encrypt_data_miss`。两条都以 `VIDEO_UNAVAILABLE` 失败，且没有进入 yt-dlp。登录后的 Chrome 页面可访问不代表匿名 worker 可访问；本次验收不使用 Cookie、登录态或挑战绕过。需要真实成功样本时，须接入已获准且已配置的公开视频解析服务，或等待抖音公开接口恢复可用元数据后重测。
- 小红书匿名解析尝试（2026-11-29）：yt-dlp 内置的两条 XiaoHongShu 测试笔记都返回 `No video formats found`。用户提供的分享链接直接提交 ALAPI 109 后返回 HTTP 200、业务码 400（公共异常），没有可轮询的 task ID；未继续重复提交以避免可能的重复扣额。当前小红书只尝试 ALAPI 109，不调用需要会员权限的 API 68。

## 参考

- [yt-dlp 支持站点列表](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md)（上游说明站点变化可能导致提取器失效，列表不能保证每条链接可用）
- [yt-dlp 小红书提取器源码](https://github.com/yt-dlp/yt-dlp/blob/master/yt_dlp/extractor/xiaohongshu.py)（提取器从笔记页的公开初始状态中读取视频流；若页面未给匿名访问提供流，则不会返回视频格式）
- [DashScope Filetrans Python SDK](https://help.aliyun.com/zh/model-studio/qwen-audio-asr-filetrans-python-sdk)（异步任务、轮询、HTTPS 音频 URL、地域和 Workspace）
- [DashScope ASR 音频规格](https://help.aliyun.com/zh/model-studio/non-realtime-speech-recognition-user-guide)
