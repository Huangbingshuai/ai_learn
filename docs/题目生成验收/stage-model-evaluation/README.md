# 分阶段模型评测记录

本目录保存 `route-quiz-generation-models` 的模型筛选和留出复验材料。筛选与复验都使用相同的 quiz-v3 结构门禁、隐藏答案的独立核验、一次修正上限和最多七次调用预算。模型思考模式关闭。逐条原始响应记录在 JSONL 中；报告中的费用按百炼公开原价估算，不能替代账单。

## 已完成的评测

- `frozen-six.json` 与 `matrix.jsonl`：六个公开主题上的三个模型组合交错筛选。`matrix-summary.json` 汇总模型版本、调用量、失败、修正、时延、token 与费用未知项。
- `blind-review.json`：筛选期实际交付的两个盲评题组。人工复核结论见 `evaluation-report.md`。
- `heldout-retrieval.jsonl` 与 `frozen-heldout.json`：未参与筛选的六个跨领域主题，经在线 Tavily 搜索后冻结的相同证据。`heldout-matrix.jsonl` 对比当前基线与筛选候选；`heldout-summary.json` 汇总失败、时延和可估费用。
- `regression-results.json`：对十二道定向验收题与三道武松历史问题运行当前结构门禁的结果。

## 复跑

以下命令在 `backend` 目录运行。在线采集会消耗 Tavily credits，模型对照会消耗 Qwen 配额。API 密钥必须从本地环境配置，不要写入评测文件。

```sh
PYTHONPATH=. uv run python scripts/quiz_quality_eval.py capture-retrieval \
  --split heldout --strategy legacy \
  --case sqlite-wal --case tides --case wright1903 \
  --case dishwasher --case poetry-farewell --case py-distutils \
  --seed 20261127 > heldout-retrieval.jsonl
```

把检索结果的每条 `passages` 映射为冻结 topic 的 `evidence`，保留唯一 ID、原始文本、来源标题、来源组织、URL 和核验日期；将用例 `input` 同时写入 topic 的 `title` 与 `scope`，固定 `version`，再执行 `freeze captures.jsonl > frozen-heldout.json`。随后复跑模型对照：

```sh
PYTHONPATH=. uv run python scripts/quiz_quality_eval.py capture-matrix \
  frozen-heldout.json --seed 20261128 --workers 4 \
  --arm baseline_qwen_flash --arm qwen37_flash_all > heldout-matrix.jsonl
PYTHONPATH=. uv run python scripts/quiz_quality_eval.py baseline > regression-results.json
```

留出集仅用于复验，不能用于继续调参。报告中没有合格组时，每组合格成本应保持未知；即使单次请求的公开原价可估，失败调用仍计入总成本。模型响应无效、无法生成完整题组时，不把空结果算作通过，也不对没有生成的题目虚构人工质量评分。
