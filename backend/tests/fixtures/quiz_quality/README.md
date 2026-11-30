# 出题质量评测

`acceptance.json` 包含技术、科学、历史、生活实践和文学的 12 道定向题。题干、资料卡和逐项标注为人工编写的测试数据。`wusong-regressions.json` 保存实际发布的 q02、q09 和 q05，保留原题、标答、讲解、证据 ID 及相关的原样摘录。标注中的补充原文链接用于核对，未并入历史题目的证据。`baseline-v2.json` 记录当前连续选项结构校验下的固定重放结果。重放使用仓库的四季题组，按展示顺序统一选项 ID，为两道三选项多选题补齐干扰项，再用确定性审查响应走完出题与核验。12 道验收题和 3 道历史原题分别在相同结构校验下重放，只有含跳号的 q05 被结构门禁拒绝。这个记录衡量结构门禁和离线路径。人工盲评模型质量或在线检索表现需要独立采集。

以下命令在 `backend` 运行。前三条仅使用本地夹具。

```sh
uv run pytest -q tests/test_quality_cases.py
uv run python -m scripts.quiz_quality_eval baseline
uv run python -m scripts.quiz_quality_eval manifest --split heldout
```

## 固定证据的成对出题

1. `freeze` 默认选用仓库的四季和月相资料。可指定 `--case seasons` 只跑一组。完整对照使用留出集的 30 个请求。为每个请求预先选择同一份经核对的证据，把 `caseId` 与 `topic` 写入 JSON 数组或 JSONL，执行 `freeze captures.jsonl`，并保存生成文件。每个 `topic` 含 `title`、`scope` 和 `evidence`。证据项须有唯一 `evidenceId`、`text`、`sourceTitle` 和 `sourceUrl`。指定日期、版本或适用条件时同时保留相应证据和元数据。
2. 对同一冻结文件运行下列两条命令，保持相同供应商、模型、日期窗口和模型配置。记录提交版本和外部价格表。采集命令请求配置中的模型并消耗供应商配额。两臂均从固定范围和证据开始，各最多修正一轮。旧规则臂使用原有总体核验与当前连续选项校验，逐项臂使用独立核验和证据讲解组装。这一实验衡量生成、核验和修正，检索通过另一实验比较。
3. 把 `blind.json` 单独交给评审者，保留 `key.json`。相同请求中的题组顺序随机，含题组与同一份证据。失败请求保留于汇总分母，每个已交付题组需标注。补齐每个请求的统一币种实际费用后汇总。可由两位评审先独立标注，再统一有分歧的判断。

```sh
uv run python -m scripts.quiz_quality_eval freeze > frozen.json
uv run python -m scripts.quiz_quality_eval capture-v2 frozen.json > v2.jsonl
uv run python -m scripts.quiz_quality_eval capture-grounded frozen.json > grounded.jsonl
uv run python -m scripts.quiz_quality_eval capture-matrix frozen.json --seed 20261127 > matrix.jsonl
uv run python -m scripts.quiz_quality_eval capture-matrix heldout.json --seed 20261128 \
    --workers 4 --arm baseline_qwen_flash --arm qwen37_flash_all > heldout.jsonl
uv run python -m scripts.quiz_quality_eval blind v2.jsonl grounded.jsonl --key key.json > blind.json
uv run python -m scripts.quiz_quality_eval quiz-report key.json labels.jsonl
```

标注每道题时，先只读题干、选项和证据，独立判断每个选项，再比对标答、讲解和用户可见引用。完整保留主体、条件和含义的同义改写可通过。因果推断须能核验关键前提。资料未提及和影响答案的版本冲突均视为当前无法确定。按可并存的问题写入 `issues`，无问题填空数组。无可靠依据的知识要点记为 `takeawaysOk: false`。每行格式如下，`questions` 须覆盖实际交付的全部题号。

```json
{"blindId":"评审包中的 ID","questions":[{"questionId":"q01","issues":["answer_omission"]}],"takeawaysOk":true}
```

| 标注 | 判定 |
| --- | --- |
| `low_value` | 主观归类、无关细节或临时限制导致考点无助于学习目标。 |
| `ambiguous_scope` | 题干缺少会改变答案的时间、版本、对象、范围或分类条件。 |
| `false_distractor` | 拟定干扰项成立，或题干的合理理解使其成立。 |
| `answer_omission` | 明确成立的选项未进入标答。 |
| `unsupported_answer` | 标答含可据资料排除的选项。 |
| `missing_evidence` | 材料无法提供结论所需的支持或反证。 |
| `over_inference` | 选项加入未经支持的因果、绝对化推论或心理动机。 |
| `explanation_mismatch` | 讲解与最终选项、答案或显示顺序冲突。 |
| `unbound_explanation_citation` | 讲解引用的资料未在题目面向用户的证据中，或片段无法在该出处定位。 |
| `nonconsecutive_options` | 选择题的内部 ID 不是依序 A、B、C、D。 |

汇总同时给出整体和领域结果。错误或歧义题率以含任一非 `low_value` 问题标签的题数除以已标注题数；低价值率以该标签的题数使用相同分母。漏放率为已交付但人工评审未达标的题组占交付题组的比例。合格产出率以 12 题及知识要点均合格、且包含三类题型的题组数除以预先认定有效的配对请求数。P95 使用全部有效请求（包括失败和修正）的耗时，采用最近秩。每组合格成本以上述请求中成功和失败的总费用除以合格组数。将同币种费用填入私有对照文件的 `cost`，未提供完整账单、无合格组或指标分母为零时返回 `null`。模型采集记录已返回的用量，失败调用的实际费用以账单补齐。

## 同查询检索对照

`retrieval-cases.json` 固定 10 个调参主题和 30 个独立留出主题、查询及预期考点。留出集中包含常识、版本限定、时效性、资料稀疏、同源转载，每个领域 6 例。日期场景明确写出核对月份。考点 ID 是标注目标，来源 ID 代表期望找到的原始发布方；同一发布方的其他内容还需按原问题判断有效性。

在相同日期窗口运行各策略，先用调参集选参数，再用留出集复测。输入查询及顺序固定，策略按固定随机种子交错，记录实际请求及状态。用 `--case seasons` 可在调参集内先试跑一个请求。对照策略至少选两项，加入中间臂可区分适配器、缓存和深度各自的影响。

```sh
uv run python -m scripts.quiz_quality_eval capture-retrieval --split tuning \
    --strategy legacy --strategy advanced-fixed --strategy advanced-intent \
    --strategy tiered --strategy tiered-extract > retrieval.jsonl
uv run python -m scripts.quiz_quality_eval retrieval-report labeled-retrieval.jsonl --split tuning
```

| 策略 | 搜索参数与执行 |
| --- | --- |
| `legacy` | 原适配器的固定 advanced、每查询 6 个结果、每源 3 段、24 小时缓存限制及全文核对。评测附加 `include_usage` 以记录用量。 |
| `advanced-fixed` | 使用可保留部分成功的按查询适配器，保留 advanced 和 24 小时缓存限制。 |
| `advanced-intent` | 在上一臂基础上仅在时效场景限制缓存年龄，判断内容有效时间时仍查实际出处。 |
| `tiered` | 在上一臂基础上给版本限定和稀疏主题使用 advanced，其余 basic。 |
| `tiered-extract` | 在上一臂基础上，可对无已核对片段的至多三个已发现 URL 做一次批量 Extract。 |

评审者对输出中的每个片段填写 `usable`、`duplicate`（均为布尔值）、`corePointIds` 与 `keySourceIds`（从用例清单选）。`usable` 要求原文可核查、与范围相关、版本及时间适用并且能独立贡献有效论据。`duplicate` 标同源转载或已出现的同一事实片段，同一来源的互补片段分别保留。若存在部分失败，从最终证据是否仍足以支撑原范围决定 `recovered`。记录失败请求的 `credits` 时使用可核对的供应商用量或账单，缺失保持 `null`。

- 有效证据率和重复率分别按适配器返回的可标注片段数计算，覆盖率按每个场景有至少一个有效片段支持的不同核心考点数除以预设考点数。
- 关键来源命中率用同样方式统计预设发布方。部分失败后恢复率按仍有条件完成原任务的请求数除以部分失败请求数。
- P95 包括失败与补查耗时。credits 汇总包括所有请求；部分计费未知时保留未知。策略之间不得省略失败场景或使用不同的查询。采集记录提供每次实际 HTTP 请求的状态与已报告 credits，可核查每一臂的总消耗。

完成全部盲评后对照建议门槛。错误或歧义题率与低价值率分别至少下降一半，合格产出率下降不超过 5 个百分点，P95 和每组合格成本均不超过基线 1.2 倍。样本过少或基线没有观测到错误时须扩样再判断。当前执行结果、留出组别和默认策略决定记录在 `docs/题目生成验收/stage-model-evaluation/evaluation-report.md`。
