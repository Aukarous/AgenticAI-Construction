# 智能建造多智能体协作平台

面向建筑设计、施工管理和设施运维团队。项目计划让不同专业的智能体围绕同一项工程问题核对资料、分析影响，并将有分歧或缺少依据的事项交给专业人员复核。

## 设计协调工作台

工作台支持工程资料管理、知识检索、问题关联、周报起草和人工复核。FastAPI 提供同源页面和接口，SQLite 保存资料版本、索引、问题、信息请求（RFI）、周报及审计记录。原件保存在本机。首页协作任务和除资料检索外的专业卡片仍为独立演示。

在仓库根目录使用 Python 3.10 及以上版本和 uv 启动服务。

```powershell
uv sync --locked
uv run python -m app.server
```

打开 [设计协调](http://127.0.0.1:8010/#coordination) 或从 [工作台](http://127.0.0.1:8010/) 顶部进入。直接打开 `index.html` 仍为离线演示，不会连接数据库。

### 一键重启

点击工作台右上角的「重启服务」。启动程序会等待当前 Uvicorn 子进程处理完请求并退出，再用原端口启动新进程。页面检测到新进程并确认数据库可读后自动重连，保留当前页面和统计日。SQLite 中的周报、台账与复核记录不受影响。

- 默认仅监听 `127.0.0.1:8010`。如需换端口，可运行 `uv run python -m app.server --port 8011`。端口被占用时启动程序会退出。
- 若之前直接运行 `uvicorn app.main:app` 或使用 `--reload`，请先在原终端按 `Ctrl+C`，再用上方命令启动并刷新页面。普通 Uvicorn 模式下点击按钮会显示切换说明。需要停止整个服务时，在启动终端按 `Ctrl+C`。
- 按钮重启后端进程。前端资源更新后请刷新浏览器。服务已经停止时需从终端重新启动。

### 从项目资料到周报依据

1. 在 [项目资料](http://127.0.0.1:8010/#documents) 上传 PDF、IFC 或空间清单 JSON。填写资料编号、版本号、专业、阶段、文件日期、来源和负责人。默认状态为草稿。每次上传上限 32 MiB。
2. 登记时自动解析。PDF 每页一个片段，保留页码、原文和主题。IFC 提取空间名称、类型、GlobalId 及所属楼层，查不到楼层关系时留空。已有空间清单可按 `[{"ifc_id":"S01","name":"水泵房","type":"设备房","storey":"地下二层"}]` 上传。
3. 在「核验资料」补全缺项，按实际审批情况选择「已批准」或「协调用」。只有检查通过的在用版本可检索。空白页、未识别的扫描页、无空间模型均需核对。PDF 最多 1,000 页，空间清单最多 20,000 个空间。
4. 在 [资料检索](http://127.0.0.1:8010/#knowledge) 输入关键词或问题，按专业、资料类型和状态过滤。可从首页的「资料检索」卡片进入，顶部搜索也能定位真实资料。点击「查看原文」定位 PDF 对应页，IFC 和清单可下载原件。
5. 从片段选择「关联问题」，或在设计协调中选择「关联资料」，核对候选后再确认。后续周报记录资料版本、原件摘要、页码或空间编号以及当时的摘录。问题原有的资料名称仍保留，只有名称的记录标为待核验。
6. 同一资料更新时使用「上传新版本」。草稿不影响在用版本，通过核验后才切换。相同资料编号内的版本号不能重复。历史版本可查看且不参与常规检索，重新启用需明确核验发布。换版、归档或文件日期晚于统计日时，旧链接提示复核，需人工重新关联。旧周报保留生成时的依据。

默认检索在本机运行，使用中文分词、工程同义词和 SQLite FTS5 的 BM25 排序。还可以选择离线 TF-IDF 或两者的排名融合。分数用于同一查询内排序，不代表工程可信度。「依据问答」默认返回编号原文，无匹配时明确提示缺少依据。

### 使用台账与周报

1. 首次启动自动建立 `data/demo.sqlite3`，内含 6 项虚构问题和 3 项信息请求。选择统计日，展开各组核对明细，切换到「信息请求」查看待答复记录。
2. 在「导入台账」下载 JSON 样例或选取 Excel 文件。只追加新编号，同一类记录编号重复时整批回滚。单次最多 1,000 条，工作台文件上限为 2 MiB。
3. 选择「生成周报」，查看专业摘要、风险、来源和操作记录。生成时保存完整快照，后续导入不会修改旧报告。
4. 由负责人填写姓名并选择通过或退回。退回必须注明原因，复核结果只能写入一次。需要调整时另行生成报告。复核不会关闭问题、分配责任或向外发送报告。

### 项目数据与统计口径

每个数据库对应一个项目。在启动前设置 `$env:COORDINATION_DB = "data/project.sqlite3"` 可使用独立业务库，新库初始为空。移除此环境变量可回到默认演示库。已有数据库启动时自动追加资料表和全文索引，保留原业务数据。运行环境的 SQLite 须支持 FTS5。迁移或备份前请停止服务，同时复制数据库和同级 `documents/<数据库文件名>/` 原件目录。默认演示库的原件位于 `data/documents/demo.sqlite3/`。请勿将业务文件、数据库或凭据加入版本控制。

- 统计当前台账中提出日期不晚于统计日、状态不是 `Closed` 的问题。到期当天不算逾期。最近 7 天含统计日，早于此窗口的未关闭问题仍计入存量。仅统计 `Open` 的信息请求。
- 缺少关联资料的项目会标记风险，周报置信度降为中。选择过去的日期不会还原当时的状态，过去生成的报告可从「周报记录」回查。
- 复核姓名由操作人填写，当前未接入账号认证与权限管理，适合单机可信环境。其他工作台演示数据与业务库相互独立。

### 台账格式

JSON 顶层为对象，支持 `issues` 和 `rfis` 两个数组。Excel 使用同名工作表，第一行写字段名。可只提供其中一类。日期用 `YYYY-MM-DD` 或 Excel 原生日期，编号使用文本。请先将公式转换为值。

| 类别 | 必填字段 | 可选字段 |
| --- | --- | --- |
| 公共 | `discipline` 专业、`zone` 区域、`raised_date` 提出日、`due_date` 截止日、`status` 状态 | 无 |
| 问题 | `issue_id` 编号、`description` 描述 | `linked_document` 关联资料 |
| 信息请求 | `rfi_id` 编号、`question` 问题内容 | 无 |

问题状态支持 `Open`、`In Progress`、`In Review`、`Pending`、`Resolved`、`Closed`。信息请求状态支持 `Open`、`Answered`、`Closed`、`Pending`、`In Review`。

### 服务接口

在 [接口文档](http://127.0.0.1:8010/docs) 查看数据结构和调试请求。以下路径均以 `/api/v1` 开头。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/health` | 检查存储和演示模式 |
| POST | `/service/restart` | 仅限本机同源工作台，使用健康检查响应头 `X-Workbench-Instance` 指定本次实例，返回 202 后等待新实例就绪 |
| GET | `/issues`、`/rfis` | 查看完整台账 |
| POST | `/coordination/import`、`/coordination/import/excel` | 导入 JSON 或直接提交 xlsx 文件二进制内容 |
| GET | `/coordination/statistics` | 查询分组及风险，可带 `as_of` 日期 |
| POST | `/coordination/reports` | 提交 `{}` 使用当天日期，或提交 `{"as_of":"2026-12-22"}` 指定统计日 |
| GET | `/coordination/reports`、`/coordination/reports/{id}` | 查看列表、快照和审计轨迹 |
| POST | `/coordination/reports/{id}/review` | 提交 `reviewer`、`decision`（`approved` 或 `rejected`）和 `comment` |
| POST | `/documents/upload`、`/documents/{id}/versions` | 表单上传 `file`、`code`、`revision`、`discipline`、`stage`、`date`、`owner`、`source`、`status`，可选 `vision` |
| GET | `/documents`、`/documents/{id}`、`/documents/{id}/versions` | 最新登记列表、当前版本、历史版本 |
| GET | `/document-versions/{id}/preview`、`/document-versions/{id}/chunks`、`/document-versions/{id}/readiness` | 校验并获取原件、分页读取片段、查看核验结果 |
| PATCH / POST | `/document-versions/{id}`、`/document-versions/{id}/parse` | 补全元数据并核验、从原件重新解析 |
| GET / POST | `/knowledge/statistics`、`/knowledge/reindex` | 查看统计、重建索引 |
| POST | `/knowledge/search`、`/knowledge/ask` | 提交 `{"query":"车库净高","top_k":5,"mode":"keyword"}`。可选 `tfidf`、`hybrid` 或 `semantic` |
| GET / POST | `/issues/{id}/documents` | 查看已有链接，或用 `{"chunk_id":1}` 确认关联 |
| DELETE | `/issues/{id}/documents/{chunk_id}` | 解除问题关联 |
| GET | `/coordination/reports/{id}/citations` | 读取冻结的报告引用 |

### 模型与测试

默认由本地模板起草，性能跟踪关闭。所有外部服务默认关闭。请仅在允许发送相应项目资料时配置以下选项。

- 周报导语使用 `COORDINATION_MODEL_URL`（兼容 Chat Completions 的完整请求地址）和 `COORDINATION_MODEL_KEY`。`gpt-6-luna` 仅接收汇总数字，超时或数字不符时使用本地模板。
- 额外设置 `KNOWLEDGE_AI=1` 后，勾选模型问答才会向 `gpt-6-luna` 发送问题与命中摘录。选择扫描识别才向 `gpt-6.1-terra` 发送无文本页图像，每次最多 10 页。识别结果先存为草稿，核验后再使用。
- 语义检索独立配置 `KNOWLEDGE_EMBEDDING_URL`、`KNOWLEDGE_EMBEDDING_KEY` 和 `KNOWLEDGE_EMBEDDING_MODEL`。确认「生成语义索引」后，向兼容 Embeddings 的端点提交在用片段各自前 4,000 个字符。选择语义混合检索时发送查询并融合向量和关键词排名。资料变更后需重新生成向量。

```powershell
uv run ruff check app tests
uv run ruff format --check app tests
uv run python -m pytest -q

# 浏览器验证使用本机 Chrome 和临时数据库，覆盖桌面与手机宽度。
$env:RUN_BROWSER = "1"
uv run --group browser python -m pytest -q
```

## 后续规划

- **工程资料扩展**：增加现场照片、更多 BIM 构件类型与图纸几何信息。
- **设计与模型审查**：核对场地约束和设计方案，识别模型属性缺失、图纸与技术规格不一致等问题。
- **造价与碳排分析**：对比方案和版本间的工程量、单价及材料隐含碳变化，标记缺少报价或碳因子的项目。
- **采购评估**：核验投标范围、报价、交期和技术资料，列出可比项及需要澄清的问题。
- **施工进度与质量检查**：比较计划进度和已核实的现场记录，将实测偏差关联到施工区域、构件和任务。
- **设施运维**：结合设备台账、监测数据、维修记录和运维手册，提出故障排查建议并起草工单。

## 协作示例

设计团队提议更换幕墙材料时，造价、碳排和采购智能体分别核算成本变化、比较材料隐含碳、核对供应商交期。系统汇总各方结论，列明数据来源、计算假设和待确认事项，由项目负责人决定是否接受变更。

工程数值由可复核的计算程序得出，语言模型负责整理和说明结果。关键决策保留人工复核环节，并记录分析依据和审核过程。
