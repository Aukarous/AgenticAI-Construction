# 筑序 AI 工作台接口文档

[返回使用说明](../README.MD) · [台账与周报](#台账与周报) · [资料与检索](#资料与检索) · [变更与复核](#变更与复核) · [错误处理](#错误处理)

本页可直接在 GitHub 阅读。要发送请求，请先按[启动说明](../README.MD#设计协调工作台)在本机运行服务。默认端口为 `8010`，交互调试页位于 `/docs`，机器可读的 OpenAPI 描述位于 `/openapi.json`。服务尚未接入账号认证，仅供本机可信环境使用。

## 第一次调用

在 PowerShell 中检查服务能否读取数据库，再列出可参与审查的专业。这两次请求都不会写入业务数据。

```powershell
$api = "http://127.0.0.1:8010/api/v1"
Invoke-RestMethod "$api/health"
Invoke-RestMethod "$api/agents" | Select-Object key, name, role
```

使用默认演示库时，健康检查返回以下结果。

```json
{"status":"ok","demo":true}
```

下表中的路径均相对于 `/api/v1`。将花括号中的参数替换为实际编号。除文件、表单和事件流外，请求体与响应使用 JSON。日期格式为 `YYYY-MM-DD`。

| 方法 | 路径 | 成功状态 | 请求与返回 |
| --- | --- | --- | --- |
| GET | `/health` | 200 | 返回 `status` 和 `demo`。支持一键重启时，响应头包含 `X-Workbench-Instance` |
| POST | `/service/restart` | 202 | 仅限本机同源工作台。请求头须携带当前实例的 `X-Workbench-Instance`。收到 `restarting` 后等待新实例就绪 |

## 台账与周报

[字段定义](../app/schemas.py) · [台账格式和状态取值](../README.MD#台账格式)

| 方法 | 路径 | 成功状态 | 请求与返回 |
| --- | --- | --- | --- |
| GET | `/issues` | 200 | 全部问题，含已关闭记录 |
| GET | `/rfis` | 200 | 全部信息请求 |
| POST | `/coordination/import` | 201 | 发送含 `issues` 或 `rfis` 数组的对象，共 1 至 1,000 条。返回两类新增条数，编号冲突时整批回滚 |
| POST | `/coordination/import/excel` | 201 | 请求体直接发送 XLSX 原始字节，最大 2 MiB。使用 `issues` 或 `rfis` 工作表 |
| GET | `/coordination/statistics` | 200 | 查询参数 `as_of` 可省略。返回各专业与区域分组、逾期问题及待答复记录 |
| POST | `/coordination/reports` | 201 | 提交 `{}` 使用当天日期，或指定 `as_of` 和可选的任务描述 `request`。返回新报告 |
| GET | `/coordination/reports` | 200 | 按生成顺序倒序返回报告索引 |
| GET | `/coordination/reports/{report_id}` | 200 | 返回当时的统计快照、结论 `result`、复核 `review` 和审计记录 `audit` |
| GET | `/coordination/reports/{report_id}/citations` | 200 | 返回生成周报时保存的引用，含原件版本和摘录 |
| POST | `/coordination/reports/{report_id}/review` | 200 | 提交 `reviewer`、`decision` 和可选的 `comment`。退回时必须写明原因 |

例如，先通过 `GET /coordination/statistics?as_of=2026-12-22` 查看统计，再将下列请求体发给 `POST /coordination/reports`。第二步会创建一份待复核报告，响应中的整数 `id` 即 `report_id`。

```json
{"as_of":"2026-12-22"}
```

周报复核的 `decision` 可填 `approved` 或 `rejected`。每份报告仅能复核一次，复核不会改变台账状态。

## 资料与检索

[字段定义](../app/knowledge/schemas.py) · [上传与核验流程](../README.MD#从项目资料到周报依据)

上传响应中的 `document_id` 代表整份资料，`id` 代表这一次上传的版本，`revision` 是填写的业务版本号。关联问题或变更时，请使用检索结果中的 `chunk_id`。

| 方法 | 路径 | 成功状态 | 请求与返回 |
| --- | --- | --- | --- |
| POST | `/documents/upload` | 201 | 使用 `multipart/form-data` 上传 `file` 和元数据，返回版本及核验结果 |
| POST | `/documents/{document_id}/versions` | 201 | 使用相同表单为已有资料追加版本，沿用资料编号 |
| GET | `/documents` | 200 | 每份资料的最新登记版本，`current` 表示该版本是否在用 |
| GET | `/documents/{document_id}` | 200 | 优先返回在用版本，尚未发布时返回最新登记版本 |
| GET | `/documents/{document_id}/versions` | 200 | 全部版本及各自的核验结果 |
| GET | `/document-versions/{version_id}/readiness` | 200 | 查看 `ready`、`current`、`problems` 和版本元数据 |
| PATCH | `/document-versions/{version_id}` | 200 | 发送完整元数据，`date` 必填，已登记的非空 `revision` 须原样保留 |
| POST | `/document-versions/{version_id}/parse` | 200 | 重新解析原件。查询参数 `vision` 默认关闭 |
| GET | `/document-versions/{version_id}/chunks` | 200 | 读取片段，查询参数 `offset` 默认 0，`limit` 默认 50，范围 1 至 200 |
| PATCH | `/document-versions/{version_id}/chunks/{chunk_id}` | 200 | 提交人工核对文字，资料转为草稿并重新核验 |
| POST | `/document-versions/{version_id}/chunks/{chunk_id}/recognize` | 200 | 只识别指定扫描页，识别期间版本变化时拒绝覆盖 |
| GET | `/document-versions/{version_id}/preview` | 200 | 内联预览 PDF，下载 IFC 或 JSON 原件 |
| GET | `/knowledge/statistics` | 200 | 返回资料、版本、片段数量和模型配置状态 |
| POST | `/knowledge/reindex` | 200 | 重建本地全文索引。查询参数 `vectors=true` 同时重建已配置的语义索引 |
| POST | `/knowledge/search` | 200 | 返回命中数组，各项包含 `chunk_id`、`excerpt`、`excerpt_start`、来源和排序分数 |
| POST | `/knowledge/ask` | 200 | 返回 `answer`、`citations`、`method`。问答可额外传入 `use_model`，默认关闭 |
| GET | `/issues/{issue_id}/documents` | 200 | 返回已关联片段，包含尚未解除的失效关联 |
| POST | `/issues/{issue_id}/documents` | 201 | 提交 `{"chunk_id":1,"excerpt_start":0}` 关联选定片段，返回引用 |
| DELETE | `/issues/{issue_id}/documents/{chunk_id}` | 200 | 解除当前关联，保留历史周报的引用快照 |

上传支持 PDF、IFC 和空间清单 JSON，单个文件上限为 32 MiB。表单除 `file` 外可填写 `code`、`revision`、`discipline`、`stage`、`date`、`owner`、`source`、`status` 和 `vision`。默认登记为 `Draft`。只有核验通过且在用的 `Approved` 或 `For Coordination` 版本可被检索。

以下请求体可用于检索或问答。查询无匹配时，检索返回空数组。排序分数只用于比较本次查询的命中项。

```json
{"query":"车库净高","top_k":5,"mode":"keyword"}
```

`top_k` 可取 1 至 30。检索模式支持 `keyword`、`tfidf`、`hybrid`、`vector` 和 `semantic`。后两种分别为语义检索和语义混合检索。可按 `discipline`、`status_in`、`kind`、`document_id` 筛选。使用外部模型前请确认[模型配置和数据发送范围](../README.MD#模型与测试)。

模型管理提供 `GET /models/status`、`GET /models/qdrant/status`，以及 `POST /models/text/test`、`POST /models/vision/test`、`POST /models/embedding/test`。远程模型测试使用虚构样例，可能产生费用。`guidance` 提示当前输入的处理条件，`probe` 标识固定样例测试的服务类型。业务调用另外核验来源、分级、岗位和版本。每次模型测试在 `GET /governance/calls` 中独立显示目标和结果。

## 变更与复核

[字段定义](../app/changes/schemas.py) · [专业参数示例](../README.MD#发起设计变更协作)

### 核对一笔变更的造价

以下写入示例使用虚构数据，请在演示库中操作。

1. 向 `POST /changes` 提交申请。响应中的整数 `id` 是申请编号 `change_id`，`revision` 是当前修订号。

```json
{
  "title": "入口遮阳板换材",
  "zone": "A 座",
  "requested_by": "陈工",
  "option_a": "铝板",
  "option_b": "复合板",
  "specialists": ["cost"],
  "inputs": {
    "area": 200, "currency": "CNY", "price_a": 300, "price_b": 315,
    "rate_confirmed": false, "cost_source": "暂估清单"
  }
}
```

2. 向 `POST /changes/{change_id}/runs` 提交 `{}`，按申请中的专业配置执行。服务返回 `202` 和批次快照，取其中的字符串 `id` 作为 `run_id`。
3. 用 `GET /runs/{run_id}` 读取进度。分析结束后，查看 `findings.cost.metrics`。本例按 200 平方米计算，每平方米增加 15 元，总价增加 3,000 元。下列字段中的金额和百分比以字符串返回。

```json
{"original":"60000.00","proposed":"63000.00","delta":"3000.00","percent":"5.0"}
```

4. 本例缺少正式报价，批次进入 `pending`。核对 `findings.cost.missing` 和 `assessment.reasons` 后，复核人可通过 `POST /runs/{run_id}/review` 退回补证。

```json
{"reviewer":"钱工","reviewer_role":"商务负责人","decision":"rejected","comment":"请补充正式报价。"}
```

### 申请与执行

| 方法 | 路径 | 成功状态 | 请求与返回 |
| --- | --- | --- | --- |
| GET | `/agents` | 200 | 返回专业标识 `key`、名称、复核角色、能力、工具和可用状态 |
| GET | `/changes` | 200 | 查询申请列表和当前批次 |
| POST | `/changes` | 201 | 必填 `title`、`zone`、`requested_by`、`option_a`、`option_b`。两方案须不同 |
| GET | `/changes/{change_id}` | 200 | 返回修订号、申请内容、当前批次和历史批次索引 |
| PATCH | `/changes/{change_id}` | 200 | 提交要修改的申请字段。合并后重新校验 |
| POST | `/changes/parse-inputs` | 200 | 用 `multipart/form-data` 的 `file` 上传 JSON 或 XLSX，最大 2 MiB。只预览解析结果 |
| POST | `/changes/{change_id}/inputs` | 200 | 提交专业参数对象，整体替换草稿参数 |
| POST | `/changes/{change_id}/documents` | 200 | 提交完整数组，如 `[{"chunk_id":1,"excerpt_start":0,"agent":"cost"}]`。省略 `agent` 表示共享 |
| POST | `/changes/{change_id}/runs` | 202 | 请求体至少为 `{}`。可指定 `agents`、`parallel`、`revision`、`use_model`。返回批次，后台执行分析 |

更新申请、替换专业参数或关联资料时，将修订号放在查询参数中，例如 `?revision=1`。启动批次时，将修订号放在 JSON 请求体中。发生版本冲突后请重新读取申请，核对差异后再提交。

### 批次与签署

| 方法 | 路径 | 成功状态 | 请求与返回 |
| --- | --- | --- | --- |
| GET | `/runs/{run_id}` | 200 | 返回 `status`、输入快照 `context`、专业意见 `findings`、评估 `assessment`、决定 `decision`、`audit` 和 `error` |
| GET | `/runs/{run_id}/report` | 200 | 返回同一批次的完整快照 |
| GET | `/runs/{run_id}/findings` | 200 | 按专业标识返回已经完成的意见 |
| GET | `/runs/{run_id}/conflicts` | 200 | 返回 `conflicts`、`missing_evidence` 和 `reasons`。评估尚未生成时返回 409 |
| GET | `/runs/{run_id}/audit` | 200 | 返回事件编号、操作、操作人、说明和发生时间 |
| GET | `/runs/{run_id}/events` | 200 | 返回 `text/event-stream` 事件流。断线后从查询参数 `after` 和请求头 `Last-Event-ID` 的较大值之后继续 |
| POST | `/runs/{run_id}/review` | 200 | 提交 `reviewer`、`decision`、可选的 `reviewer_role` 和 `comment`。每批次只接受一次决定 |

收到 `settled` 事件后请重新读取批次。此时可能仍在等待人工复核。专项复核 `pending` 和常规审批 `ready` 均需签署。退回 `rejected` 和专项复核通过 `approved` 均须提供非空意见。签署只记录决定，不会下发施工指令。

## 错误处理

服务将错误信息放在响应的 `detail` 字段中。业务错误通常返回文字，字段校验失败可能返回包含字段位置和原因的数组。

| 状态码 | 处理方式 |
| --- | --- |
| 403 | 核对操作范围。重启仅允许本机同源工作台发起 |
| 404 | 核对资料、申请、报告或批次编号 |
| 409 | 重新读取当前版本或状态，检查重复编号、失效依据或已签署的批次 |
| 413 | 核对文件大小及所用上传接口 |
| 422 | 依据 `detail` 修正请求字段、日期、专业参数或复核意见 |

## 工程审查与项目授权

接口统一使用 `/api/v1` 前缀。指定数据库建立首位管理员后，工作台通过登录接口取得会话 Cookie。接口从会话读取身份。可用 `X-Data-Level` 声明输入等级，默认 internal。服务端按资料和任务核定实际级别。工作台生成周报时同步发送当前选定的输入等级，受限时保留本地模板并记录拦截。

| 方法 | 相对路径 | 用途 |
| --- | --- | --- |
| GET | `/checks/options`、`/checks/template` | 读取规则和字段选项、下载独立的属性表模板 |
| GET / POST | `/checks/rules` | 读取全部规则或按名称追加版本 |
| GET | `/checks/versions/{id}/candidates` | 按 parameter、query 和 semantic 检索 PDF 候选 |
| POST | `/checks/versions/{id}/suggest` | 指定 chunk_id 与 parameter，申请生成待核对的原文候选 |
| POST / GET | `/checks/runs` | 提交版本、规则、对象及人工摘录，或列出历史任务 |
| GET | `/checks/runs/{id}` | 查询状态、资料快照及核验覆盖情况 |
| GET | `/checks/runs/{id}/events`、`facts`、`findings`、`export` | 分别查阅进度、参数、发现和导出报告。事件支持 after，参数支持 offset |
| POST | `/checks/runs/{id}/retry` | 重试失败任务，保留原执行记录 |
| POST | `/checks/findings/{id}/review`、`link` | 登记复核意见，或关联 change_id、issue_id 其中一个 |
| POST | `/governance/login`、`logout` | 登录或注销 |
| GET | `/governance/me`、`sources`、`calls`、`events` | 取得会话、资料分级、本人模型调用记录和审计记录 |
| GET / POST | `/governance/members` | 管理员查阅或新增成员 |
| POST | `/governance/members/{name}/disable` | 停用成员并注销全部会话 |
| PATCH | `/document-versions/{id}/classification` | 提交 level 和 reason，后续调用自动检查新等级 |
| GET | `/models/status` | 查看模型启用状态、目标服务主机和内部资料外发策略 |

提交审查示例使用已核验的版本 12 和规则 1。返回 202 后用返回的 id 查询执行状态。原件缺失、版本过期或证据不匹配时查看任务错误，修正输入后重新发起。

```json
{"versions":[12],"rules":[1],"objects":["D-01"],"facts":[]}
```

复查时提交原任务编号 parent 和更新后的版本编号。复核关闭时提供 action、reason 和关联复查编号 child。

模型配置并启用后直接调用。服务端逐次检查会话、业务权限、资料等级和版本。个人调用记录按时间倒序返回最近 200 条，包含用途、目标服务、来源版本和结果。


## 现场版本与核算

路径沿用 `/api/v1`。现场字段、单位和取值范围可从 `GET /progress/options` 读取。所有请求采用当前项目会话。

| 请求 | 行为 |
|---|---|
| `GET /progress`、`GET /progress/versions/{key}` | 查询目录及冻结版本，编号在同一项目库内有效 |
| `GET /progress/template`、`POST /progress/import` | 模板与文件预览，CSV 用 `kind=plans` 或 `kind=actuals`，上传字段为 `file` |
| `POST /progress/snapshots` | 提交 `name`、`plans`、`actuals`，同一表重复活动、区域和日期时整批拒绝 |
| `POST /progress/comparisons` | 以 `plan_id`、`actual_id` 和 `cutoff` 核对，`variance_pp` 为空表示待核实 |
| `POST /progress/scenarios` | 按 `comparison_id`、活动和区域保存一套班组比选，可关联采购包 |
| `GET /field/slabs/{version}`、`POST /field/mappings` | 按资料版本读取楼板，以 `version_id` 和 `links` 固定活动范围 |
| `POST /field/captures/uploads` | 提交文件总字节数 `total`，取得上传令牌 |
| `GET /field/captures/uploads/{token}`、`PUT /field/captures/uploads/{token}?offset=0` | 查询偏移量或发送最多 4 MiB 的二进制块，返回下一偏移量 `offset`，传完返回摘要 |
| `POST /field/captures` | 以令牌和配准元数据生成只读采集记录 |
| `POST /field/runs` | 提交 `mapping_id`、`capture_id`、`rules` 和可选 `engine`，接收 202。复测在相同条件下增加 `parent` 原任务号 |
| `GET /field/runs/{key}`、`/events`、`/elements` | 查询任务、事件及构件偏差。可用 `summary=true` 缩小结果，事件用 `after`，构件用 `zone`、`guid`、`status`、`offset` 和 `limit` |
| `GET /field/issues`、`GET /field/issues/{key}`、`GET /field/issues/{key}/export` | 查看草稿、确认及整改历史，下载包含构件定位和相机的协同问题 JSON |
| `POST /field/issues/{key}/review` | 登记现场确认、补扫或驳回，重复确认沿用原编号 |
| `POST /field/tickets/{key}/repairs`、`/recheck`、`/close` | 登记整改、复测和关闭。复测与关闭须明确传入复测任务编号和依据 |
| `POST /field/reports`、`GET /field/reports/{key}` | 用 `comparison_id` 和 `as_of` 冻结联合报告，历史依据独立于后续登记 |
| `GET /field/reports/{key}/latest`、`/export?format=xlsx` | 获取后续现场动态或下载冻结报告。改用 `format=json` 可取得结构化报告 |

设计变更与协调周报均接受 `report_refs`、`issue_refs` 两个编号数组。引用现场问题须已有现场结论与工单，变更须与所在区域相符。依据超过统计日或项目模型已变更时，请先核查有效范围。
