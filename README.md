# 轻知闯关

轻知闯关是一款微信小程序学习应用：输入感兴趣的主题，生成有资料依据的练习题，逐题作答并查看讲解；答完后可以回顾学习记录、错题和收藏，并查看 AI 学习总结。

## 界面预览

<table>
  <tr><th>首页</th><th>题库</th></tr>
  <tr>
    <td><img src="docs/images/readme-home.png" width="250" alt="轻知闯关首页与主题出题入口"></td>
    <td><img src="docs/images/readme-question-bank.png" width="250" alt="按日期浏览题组和答题进度"></td>
  </tr>
  <tr><th>知识库</th><th>答题与解析</th></tr>
  <tr>
    <td><img src="docs/images/readme-knowledge-library.png" width="250" alt="管理 PDF、DOCX 等学习资料"></td>
    <td><img src="docs/images/readme-answer.png" width="250" alt="练习答题、金币反馈和题目解析"></td>
  </tr>
  <tr><th>错题本</th><th>金币小铺</th></tr>
  <tr>
    <td><img src="docs/images/readme-mistakes.png" width="250" alt="按题组回顾错题"></td>
    <td><img src="docs/images/readme-coin-shop.png" width="250" alt="浏览学习伙伴和主页背景"></td>
  </tr>
  <tr><th>答题反馈</th><th>本次结果</th></tr>
  <tr>
    <td><img src="docs/images/readme-practice-feedback.png" width="250" alt="查看作答对错和题目配图"></td>
    <td><img src="docs/images/readme-result.png" width="250" alt="查看练习正确率、金币和 AI 学习总结"></td>
  </tr>
  <tr><th>个人主页</th><th></th></tr>
  <tr>
    <td><img src="docs/images/readme-profile.png" width="250" alt="查看学习统计、金币和最近学习记录"></td>
    <td></td>
  </tr>
</table>

## 功能

- 输入主题、网页链接、视频链接或知识库资料，异步生成有来源依据的练习题，并查看生成进度。
- 从 Bilibili、Douyin 等支持的平台读取视频字幕；字幕不可用时可配置音轨转写，题目依据包含视频时间范围。
- 上传和管理 PDF、DOCX 等知识库资料，检索文档文本与图片，并按资料范围出题。
- 支持单选、多选和判断题；逐题查看答案、讲解、资料出处及配图，也可按题号跳转。
- 保存答题进度、学习记录、错题和收藏；完成练习后可查看 AI 学习总结。
- 在金币小铺兑换学习伙伴和主页背景，在背包中预览、切换装扮，并查看金币收支明细。
- 微信登录；本地开发可启用开发会话。

## 技术结构

```mermaid
flowchart LR
    MiniProgram[微信小程序<br/>Taro · React · TypeScript] -->|REST API| API[FastAPI]
    API --> DB[(PostgreSQL)]
    Worker[Python 工作进程] --> DB
    Worker --> Sources[主题 · 网页 · 视频 · 知识库]
    Sources --> Search[检索与资料解析]
    Worker --> Model[AI 模型<br/>千问默认 · DeepSeek 可选]
```

| 目录 | 内容 |
| --- | --- |
| `frontend/` | Taro 微信小程序、页面、组件及 API 客户端 |
| `backend/app/api/` | FastAPI 路由和接口模型 |
| `backend/app/domain/` | 答题、题组校验和业务规则 |
| `backend/app/worker/` | 异步出题、资料检索和 AI 总结工作进程 |
| `backend/alembic/` | 数据库迁移 |
| `docs/` | 需求、方案设计和运行验收文档 |

## 本机运行

需要 Docker Compose、Node.js 20.18 或更高版本、npm、Python 3.12，以及 [uv](https://docs.astral.sh/uv/)。

### 启动数据库和后端 API

在仓库根目录执行：

```bash
docker compose up -d --wait postgres
cd backend
cp -n .env.example .env
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 8000
```

本地数据库默认监听 `127.0.0.1:55432`，API 文档地址为 <http://127.0.0.1:8000/docs>。后端设置见 `backend/.env.example`；配置微信登录、模型或检索服务时，将对应凭证填入本机 `backend/.env`，不要提交密钥。

开发环境的 API 启动时会同时启动常驻工作进程，负责处理出题、学习总结和资料上传任务；保持 API 终端运行即可。默认模型供应商为千问；所需 API 密钥及 DeepSeek 备选配置见 `backend/.env.example`。生产环境仍需单独部署 `python -m app.worker` 工作进程。

### 启动小程序

另开终端，在仓库根目录执行：

```bash
cd frontend
npm ci
QINGZHI_DEV_AUTH=1 npm run dev:weapp
```

微信开发者工具导入 `frontend`，项目运行目录指向 `frontend/dist`。本地 API 地址默认为 `http://127.0.0.1:8000`。开发者工具中允许本地服务请求；开发会话仅用于本地调试。

生产构建需使用 HTTPS API 地址和小程序 AppID：

```bash
cd frontend
TARO_APP_ID=wx-your-app-id QINGZHI_API_BASE_URL=https://api.example.com npm run build:weapp
```

## 常用命令

```bash
# 前端
npm --prefix frontend run typecheck
npm --prefix frontend test

# 后端
(cd backend && uv run --locked pytest --cov=app --cov-branch --cov-report=term-missing)
(cd backend && uv run --locked alembic check)
(cd backend && uv run --locked ruff check . && uv run --locked ruff format --check .)
```

后端端到端冒烟验证需要本地 API、数据库及相应服务配置：

```bash
(cd backend && uv run --locked python scripts/smoke.py --topic '光合作用原理')
```

## 文档

- [生题功能全流程架构](docs/AI生题功能架构流程图.md)
- [方案设计文档](docs/方案设计文档.md)
- [最终版本需求分析文档](docs/最终版本需求分析文档.md)
- [运行与验收](docs/运行与验收.md)
- [知识库部署与运维](docs/知识库部署与运维.md)
