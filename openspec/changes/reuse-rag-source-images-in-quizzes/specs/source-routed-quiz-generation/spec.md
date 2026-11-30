# Spec Delta

## ADDED Requirements

### Requirement: RAG题组禁止调用AI配图生成
系统 MUST 在RAG题组发布过程中禁止AI图片生成，并仅在题目和知识库源图可由已核验证据可靠关联时复用原图；此规则不得改变其他生题来源的配图行为。

#### Scenario: RAG题目具备可复用的来源图片
- **WHEN** RAG题组完成质量核验并进入共用发布边界，且部分题目的证据可关联到知识库原图
- **THEN** 系统复用相应原图，且不调用AI图片生成服务

#### Scenario: RAG证据没有可用图片
- **WHEN** RAG题组完成质量核验，但题目证据没有可用或可可靠关联的知识库原图
- **THEN** 系统发布不带配图的题目，且不调用AI图片生成服务

#### Scenario: 其他来源发布题组
- **WHEN** TOPIC、VIDEO或WEBPAGE题组进入共用发布边界
- **THEN** 系统沿用这些来源现有的AI配图选择、生成和失败隔离行为
