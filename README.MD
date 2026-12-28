# 智能建造多智能体协作平台

面向建筑设计、施工管理和设施运维团队。项目计划让不同专业的智能体围绕同一项工程问题核对资料、分析影响，并将有分歧或缺少依据的事项交给专业人员复核。

## 设计协调工作台

工作台支持工程资料管理、知识检索、问题关联、周报起草、设计变更协同审查和人工复核。FastAPI 提供页面与接口，LangGraph 组织专业分析，SQLite 保存业务记录和工作流检查点。原件保存在本机。服务版中，🚫 标出示例项目、演示账号和进度与质量等未接入的入口。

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

### 发起设计变更协作

1. 在 [协作任务](http://127.0.0.1:8010/#changes) 点击「发起协作」，填写任务名称、申请人、变更区域、原方案和拟变更方案。也可从设计协调中的问题或专业卡片发起。
2. 选择参与专业。展开表单录入工程参数，或导入 JSON、Excel 后核对。专业数据可以暂缺，系统会列出缺项。保存的草稿可再次编辑。
3. 在「关联项目资料」搜索原文或空间，选择片段并指定相关专业。检索结果须人工选取。原文用于追溯，工程参数需按真实资料填写。
4. 选择串行或并行执行，点击「启动协同分析」。每批次固定申请版本、区域台账、原文摘录、页码或空间编号、文件摘要及专业集合。关掉弹窗后可从任务列表返回。历史批次保留当时的输入和结论。
5. 在「待我复核」核对各专业意见、证据、权衡和操作记录。高风险、专业保留意见、冲突、缺证或低置信度进入专项复核，其余进入常规审批。两条路径都要人工签署。退回和专项复核通过时需说明理由。资料被换版、归档或原件校验失败时，请退回并重新选取依据。
6. 每个批次只接受一次决定，签署不修改台账、不向供应商下单、不下发施工指令。退回、完成或执行失败后可修订并重新分析。

| 专业 | 本次分析范围 |
| --- | --- |
| BIM 协调审查 | 精确匹配变更区域，列出已提出且未关闭的问题、关联空间。模型几何碰撞仍需另行检查 |
| 造价分析 | 按相同面积和计价口径比较两方案总价、差额与变化率，基准为零时省略比例 |
| 可持续性分析 | 对比同一核算边界的碳因子、使用寿命，核对产品专属环境产品声明（EPD）确认情况 |
| 采购评估 | 比较供应商交期、基准周期、产能确认状态和风险说明 |
| 规划风险 | 根据申报文件编号、影响说明及顾问确认情况提示待办 |
| 设施运维 | 根据维护和更换条件说明、运维复核状态提示待办 |

下面的虚构参数可另存为 JSON 导入，金额按每平方米单价填写，隐含碳按 kgCO₂e/m² 填写。导入会替换表单内的专业参数，确认保存前不写入申请。

```json
{
  "area": 200, "currency": "CNY", "price_a": 300, "price_b": 315,
  "rate_confirmed": false, "cost_source": "暂估清单",
  "carbon_a": 20, "carbon_b": 12, "life_a": 25, "life_b": 40,
  "carbon_scope": "原料与生产", "epd_confirmed": false,
  "base_weeks": 6,
  "suppliers": [{"name": "供方甲", "weeks": 9, "confirmed": true, "notes": "需核对排期"}],
  "planning_ref": "申报说明", "planning_note": "外立面颜色有变化", "planning_confirmed": false,
  "operations_note": "需核实维修吊装空间", "requires_fm_review": true
}
```

Excel 文件上限为 2 MiB。`inputs` 工作表以同名字段为表头，填写一行参数，不包含 `suppliers`。候选供应商另放在可选的 `suppliers` 表，每行一条，使用 `name`、`weeks`、`confirmed`、`notes`。请使用数值和布尔值，导入时拒绝公式。

### 代码分工与恢复

- `app/agents/` 保存设计协调及六个专业智能体。新增专业需实现 `Specialist`，在 `registry.py` 注册唯一标识和能力范围。界面按接口返回的可用专业生成入口。
- `app/tools/` 提供 PDF、IFC、表格解析和造价、碳排、交期计算，供不同业务复用。
- `app/workflows/` 保存协调流程、LangGraph 变更审查图和结构化分流规则。`app/changes/` 负责变更申请、接口、事务、审计与证据快照。
- 本机按单个服务进程运行。每批次使用独立的工作流线程和可回放的事件序号。启动时会继续上次中断的执行和已登记的签署，待审任务保持暂停。请勿同时启动多个服务实例操作同一项目库。
- 停服备份时同时保存项目数据库、同目录的 `<数据库文件名>.workflow.sqlite3` 检查点文件与原件目录。请将同一次备份成套恢复。缺失检查点时不能继续签署旧批次。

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

在 [接口文档](docs/api.md) 查看请求参数、响应结构和调用示例。需要调试时，启动本机服务并打开 `/docs`。以下路径均以 `/api/v1` 开头。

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
| GET | `/agents` | 可选审查专业、复核角色、能力和工具 |
| GET / POST | `/changes` | 任务列表、新增变更草稿 |
| GET / PATCH | `/changes/{id}` | 查看详情及批次、修订申请，可带 `revision` 校验版本 |
| POST | `/changes/parse-inputs` | 以表单字段 `file` 预览专业参数 JSON 或 Excel |
| POST | `/changes/{id}/inputs`、`/changes/{id}/documents` | 替换专业参数、替换片段数组（`chunk_id`、`excerpt_start`、可选 `agent`） |
| POST | `/changes/{id}/runs` | 提交 `{}` 按草稿设置运行，或传 `agents`、`parallel`、`revision`、`use_model`。返回 202 和批次编号 |
| GET | `/runs/{id}`、`/runs/{id}/report` | 执行状态、输入、报告、人工决定和审计快照 |
| GET | `/runs/{id}/findings`、`/runs/{id}/conflicts`、`/runs/{id}/audit` | 专业意见、分歧与缺证、事件列表 |
| GET | `/runs/{id}/events` | SSE 事件流，支持 `Last-Event-ID` 或 `after`，收到 `settled` 后读取最新结果 |
| POST | `/runs/{id}/review` | 以 `reviewer`、`reviewer_role`、`decision`（`approved` 或 `rejected`）、`comment` 恢复签署 |

### 模型与测试

默认由本地模板起草，性能跟踪关闭。所有外部服务默认关闭。请仅在允许发送相应项目资料时配置以下选项。

- 变更审查默认在本机计算。启用知识库模型后，还须在该批次勾选模型整理，才会向 `gpt-6-luna` 提交专业结论及建议，其中可能含报价、供应商和方案描述。模型输出单独展示，新增数字或调用异常时保留本地摘要。分流与复核均独立于模型。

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

### 开发与评测

在项目根目录执行以下命令。脚本会运行 pytest、读取最近三次提交，并测量六个专业智能体的本地执行时间。生成的单文件首页可离线打开，在工作台下方查看实测结果。

```powershell
uv run python -m scripts.report data/dashboard.html
```

如需覆盖浏览器用例，请先按上方测试说明安装浏览器依赖并设置 `RUN_BROWSER=1`。通过率按通过数除以通过、失败和错误数之和计算，跳过项单列。专业评测 v1 为每个专业分别检查资料齐全时的计算或依据、缺证时的人工复核分流。每个专业预热后交替运行两个样例，共 200 次，仅计入专业分析调用时间。外部模型、网络和持久化耗时另计。

发布前在干净分支生成快照。发布环境使用独立的 Python 和 `swanlab==0.10.7`，通过本机登录或 `SWANLAB_API_KEY` 鉴权。按私有配置设置 `DASH_WORKSPACE`、`DASH_PROJECT`、`DASH_PROJECT_ID`、`DASH_RUN`（短标识）、`DASH_RUN_ID`（完整标识）、`DASH_HTML_KEY` 和 `DASH_PREVIOUS_SHA256`（已核对的上一版云端文件摘要）。

```powershell
python scripts/publish_dashboard.py data/dashboard.html
```

仅在发布评测时同步。首页会展示分支名、最近提交标题和汇总值。脚本校验唯一的私有首页实验，在原 HTML 指标下一步写入快照与数值，再回读文件。网络中断后使用同一命令追加 `--verify` 核对版本。按时间查看各步即可比较不同版本的结果。

### 任务、模型与复核指标

在项目根目录用 PowerShell 创建本地标记，再启动工作台。每次发布沿用上面的评测和发布命令。运行时只在本机保存用量，发布时才上传累计数字和首页快照。

```powershell
New-Item -ItemType Directory -Force data | Out-Null
New-Item -ItemType File -Force data/swanlab.enabled | Out-Null
uv run python -m app.server
```

启用标记后，工作台将模型计量单独存入 `data/model_usage.sqlite3`。删除标记并重启即可停止采集。也可显式设置 `SWANLAB_METRICS_DB` 覆盖路径。服务与生成快照的命令须使用同一采集库和同一 `COORDINATION_DB`。计量库只保存耗时、响应标记、Token 数和估算金额。运行测试时脚本隔离这些环境变量。

- **Agent 任务成功率**按已结束分析批次中实际产出专业意见的任务数除以计划任务数。待签署和人工退回均保留分析结果。失败批次中缺失的专业计为未完成。另用两类资料分别运行串行和并行工作流，单列离线完成率与固定用例通过率。
- **模型响应耗时**覆盖周报导语、变更摘要、问答、图像识别和远程向量调用。P50 和 P95 仅使用收到可解析响应的请求，以毫秒记录。请求失败仍增加调用数。
- **Token 与成本**按供应商返回的有效输入和输出用量累计。服务启动前可设置 `SWANLAB_PRICES_USD` 为 JSON 对象，例如 `{"example":[1.0,2.0]}`。将示例键替换为实际模型名，两个数分别替换为每百万输入、输出 Token 的美元单价。无用量或无价格的请求不计入估算金额。展示计价覆盖次数，账单折扣和缓存分档需另行核对。
- **知识检索**使用独立临时库和固定的 12 页工程样本，实际导入、解析、检索并核对目标页。Hit@1 和 Hit@3 为前一名、前三名命中比例。MRR@3 为首次命中的倒数排名均值，未命中贡献零。三项原始值为 0 至 1。
- **人工复核驳回率**使用变更和周报已签署的驳回数除以已签署总数，同时记录分项计数。业务比率单位为百分数。分母为空时只上报样本数，保留历史数据点。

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
