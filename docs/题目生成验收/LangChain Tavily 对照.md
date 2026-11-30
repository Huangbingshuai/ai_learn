# LangChain Tavily 调用对照

2026-11-26 对照 Worker 的 `httpx` 适配器与已发布的 `langchain-tavily==0.2.18`。固定同一查询、URL 和模拟响应，分别在 `httpx.MockTransport` 与 `requests.Session.send` 捕获 JSON 和传输参数。测试使用占位密钥，覆盖同步 `invoke`，供应商检索效果和线上计费另行评测。[对照脚本](../../backend/scripts/compare_tavily_adapter.py) · [Worker 适配器](../../backend/app/worker/search.py) · [候选发行版](https://pypi.org/project/langchain-tavily/0.2.18/)

```sh
cd backend
uv run --locked --isolated --with 'langchain-tavily==0.2.18' python -m scripts.compare_tavily_adapter
```

| 场景 | Worker `httpx` | `langchain-tavily` 0.2.18 |
| --- | --- | --- |
| Search JSON | 明确传深度、来源偏好、日期、缓存年龄、片段数和 `include_usage`。 | 通过构造参数配置 `include_usage` 等字段，并显式省去工具附加的默认值后，捕获的 JSON 完全一致。`max_age_hours`、`include_domains_mode`、`include_published_date` 和 Search 的 `chunks_per_source` 均透传。实例已设置 `search_depth` 时，它优先于调用参数。 |
| Extract JSON | 传入 URL、缺口查询、深度、格式、片段数、服务端 `timeout` 和 `include_usage`。 | 配置完成后 JSON 完全一致。`chunks_per_source` 需要在构造时传入，调用时传入会在发出请求前返回 `TypeError`。 |
| HTTP 超时 | 捕获到连接、读取、写入和连接池等待各 3 秒的 HTTPX 超时。模拟读取超时转成可重试的 `SearchError`。 | 两个同步工具的 `requests` 传输参数均为 `timeout=None`。Extract 请求体中的 `timeout=3.0` 只传给服务端。模拟读取超时以 `{"error": ReadTimeout(...)}` 返回。 |
| HTTP 429 / 434 | 两个端点均保留数字状态和模拟 `Retry-After: 17` 对应的等待秒数。 | 返回包含状态文字的 `ValueError` 字典，调用者取不到响应头。 |
| 有结果和部分成功 | 有结果的 Search 和部分成功的 Extract 保留 credits。Extract 同时保留成功片段和失败 URL。 | 对应响应保留 `usage`、成功结果、`failed_results`。 |
| 空 Search 与全部失败的 Extract | 保留空列表和 credits，Extract 也保留失败 URL。 | 返回建议调整参数的字符串，调用者取不到 `usage` 或失败 URL 列表。 |

隔离运行使用 `langchain-core 1.8.4`、`httpx 0.28.1` 和 `langgraph 1.2.24`，与项目锁文件共有的 65 个已安装版本一致。另将 `pyproject.toml` 与 `uv.lock` 复制到临时目录运行 `uv add --no-sync 'langchain-tavily==0.2.18'`，原有 70 个锁定包版本全部保留，新增 10 个包，其中包含 `langchain 1.5.2` 和 `aiohttp 3.14.5`。项目继续采用 Worker 的 `httpx` 直连，保留作业所需的 HTTP 超时、重试调度信息和空结果用量。候选包留作隔离对照。[项目锁文件](../../backend/uv.lock)
