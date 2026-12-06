# RecordHub 架构与协作规则

## 目标

RecordHub 将业务规则与 DeepSeek、MySQL、HTTP、文件系统、SQLite 和调度器隔离，使外部能力可以替换或单独测试，而不改动领域行为。

## 依赖方向

```text
API / CLI / Scheduler
        │
        ▼
   composition
    │       │
    ▼       ▼
internal   external
    ▲       │
    └───────┘
```

允许：

```text
external -> internal
composition -> internal
composition -> external
```

禁止：

```text
internal -> external
internal -> composition
external -> composition
```

## 三层职责

### `internal`

拥有业务模型、规则、状态转换、用例和端口。

- `kernel/`：仅放跨领域基础类型、时间、错误和 `AppointmentPlan`。
- `organization/`：人员、部门、任职关系和查询权限。
- `worklog/`：日志提交、快照、评价、最终评价、报告、查询和批改。
- `periodic_analysis/`：材料窗口、S04–S09 契约、确认、报告和任务状态。
- `prompt/`：提示词选择和结构化生成契约。
- `notification/`：通知请求、投递上下文和结果。

`internal` 可使用标准库和 Pydantic，但不得依赖外部框架、传输、存储或日志能力。业务状态不得通过 `global`、上下文变量或模块级可变对象隐式共享。

### `external`

实现 `internal` 端口并承载所有 I/O。

- `api/`：FastAPI 路由、DTO、Token 和错误映射。
- `cli/`：参数解析、命令分发和 JSON 输出。
- `persistence/`：MySQL 组织与工作流存储、原子 JSON 状态、缓存、名册和批改暂存；日志提交直写 MySQL，不再经本地暂存文件。
- `llm/`：DeepSeek 传输、提示词执行和结构化输出校验。
- `scheduler/`：APScheduler、SQLite 预约簿和重试派发。
- `observability/`：JSONL 日志、诊断、事故聚合和管理员告警。
- `http/`、`clock.py`：通用传输和系统时钟。

`external` 可以依赖 `internal`，不得依赖 `composition`。

### `composition`

负责配置和依赖组装，不承载业务决策。

- `settings.py`：环境变量和校验。
- `schedules.py`：日程 TOML 解析和校验。
- `checks.py`：`recordhub config check` 的配置检查。
- `runtime.py`：构造用例与适配器、后台生命周期、调度动作和事件处理器。
- `organization.py`：组织数据库建表入口。
- `entrypoint.py`：加载配置并启动 CLI。

## 代码定位

以下路径均相对 `src/recordhub/`。

| 修改内容 | 首选位置 |
| --- | --- |
| 组织、任职、权限 | `internal/organization/models.py`、`access.py` |
| 组织 MySQL 读写 | `external/persistence/mysql_organization.py` |
| 每日流程状态机 | `internal/worklog/service.py` |
| 评价单元与最终评价 | `internal/worklog/units.py`、`final_evaluation.py` |
| 每日快照 | `internal/worklog/snapshot.py` |
| 日志提交 | `internal/worklog/submission.py` |
| 日志查询 | `internal/worklog/query.py` |
| 人工批改 | `internal/worklog/review.py` |
| 日报内容 | `internal/worklog/reporting.py` |
| 每日/周期日程规则 | `internal/worklog/planning.py`、`internal/periodic_analysis/planning.py` |
| 周期材料 | `internal/periodic_analysis/materials.py` |
| S04–S09 输入输出契约 | `internal/periodic_analysis/skills.py` |
| 周期任务状态机 | `internal/periodic_analysis/service.py` |
| 周期报告文本 | `internal/periodic_analysis/reporting.py` |
| 日志/审核/分析落表 | `external/persistence/mysql_submissions.py`、`mysql_worklog_reviews.py`、`mysql_analysis.py` |
| 表结构 SQL | `external/persistence/organization_schema.sql`、`workflow_schema.sql` |
| HTTP 契约 | `external/api/app.py`、`dto.py`、`ops_auth.py` |
| CLI 契约 | `external/cli/commands.py` |
| 状态文件 | `external/persistence/file_state.py` 及同目录适配器 |
| 调度持久化 | `external/scheduler/appointments.py` |
| 告警与诊断 | `external/observability/` |

## 端口规范

端口由需要外部能力的业务模块拥有，并使用 `typing.Protocol`；外部适配器通过结构化类型满足端口，不要求显式继承。

| 端口文件 | 覆盖能力 |
| --- | --- |
| `internal/organization/ports.py` | 组织目录 |
| `internal/worklog/ports.py` | 状态、日志、评价、名册、报告、统计和提交 |
| `internal/periodic_analysis/ports.py` | 周期状态、材料、结果、文档、草稿和确认 |
| `internal/prompt/ports.py` | 提示词和结构化生成 |
| `internal/notification/ports.py` | 业务通知发送 |

新增端口时：

1. 先在对应 `internal` 模块定义业务所需最小接口。
2. 在 `composition/runtime.py` 注入具体适配器。
3. 在 `external` 中实现，不把 SDK、HTTP 或存储类型泄漏回端口。

## 状态与外部引用

- 内部状态可以保存业务编号等不透明外部引用。
- 内部模型不得保存第三方 SDK 对象、HTTP 响应或传输专用 payload。
- 适配器负责业务键与外部记录的映射；需要幂等写入时使用稳定业务键。
- JSON 状态必须通过 `FileStateStore` 的原子替换写入。
- 旧状态不迁移；检测到旧目录标记或不支持的 schema 时拒绝启动。

## 调度

- `internal/*/planning.py` 只生成 `AppointmentPlan`，不直接访问调度器。
- `composition/runtime.py` 将业务动作映射到用例。
- `external/scheduler/appointments.py` 持久化 `action`、`payload`、`due_at`、`lane`、`expires_at`、状态、尝试次数和错误。
- `external/scheduler/apscheduler.py` 每日建计划、每分钟派发到期任务。
- 重试和过期由外部预约簿显式记录；不得把调度状态隐藏在提示词服务或全局上下文中。

## 通知与告警

- 内部代码只创建 `NotificationRequest`，并消费 `DeliveryResult`。收件人用 `receive_account`（企微主体）+ `receive_id`（成员 userid）寻址。
- `DeliveryContext` 显式区分 automatic、manual 和 capture 模式。
- 企业微信适配器在 `external/wecom/`：`client.py` 管多主体 access_token 与文本消息，`delivery.py` 负责幂等台账、历史抑制和结果不明状态；未配置任何主体时运行时注入 `PausedNotifications`。
- 管理员告警由 `external/observability/alerts.py` 和 `incidents.py` 单独处理，负责事故聚合、安静时段、持久化 outbox、重试和可选 AI 分析；消息通道是 `AdminAlertMessenger`（走 `RECORDHUB_WECOM_ADMIN_ACCOUNT/_USERID` 指定的主体与收件人）。
- 通知重试不得由提示词服务或隐式全局状态承担。

## 周期分析组件规范

- S04、S05–S07、S08–S09 分别由 `stage`、`monthly`、`weekly` 任务驱动。
- S04 只使用日志原文；其余技能按契约使用评价和资源材料。
- S04 与月度结果写入部门分析表并等待确认；周度结果汇总为团队结果，不走部长确认。
- S10 只负责将 S08/S09 部门结果汇总为团队结果，不是独立日程。
- Skill 只接收已准备好的材料，不自行查询或筛选记录。
- 输出必须通过 Pydantic 模型和语义校验后才能进入后续状态。

## 自动化约束

`tests/architecture/test_dependency_rules.py` 与 `tests/architecture/test_no_feishu.py` 当前自动检查：

- 三层目录存在。
- `internal` 不导入 `recordhub.external`、`recordhub.composition`。
- `internal` 不导入 `apscheduler`、`contextvars`、`fastapi`、`http`、`logging`、`os`、`pathlib`、`requests`、`sqlite3`、`starlette`、`urllib`。
- `internal` 不使用 `global`、`open()`、`eval()`、`exec()`。
- `external` 不导入 `recordhub.composition`。
- 包内 import 图无环。
- 旧 `data/`、`llm/`、`schema/`、`service/`、`tool/`、`config/__init__.py`、`src/workflow1/`、`src/workflow2/` 和根目录 `main.py` 不再存在。
- 全仓库（源码与配置）无飞书引用：`lark-oapi`、`feishu.cn`、`FEISHU_*`、`external/feishu/`、`config/tables*.toml`。

协作规则仍禁止模块级可变业务状态，但当前测试没有通用检测该规则；代码审查需人工确认。

运行：

```powershell
python -m unittest tests.architecture.test_dependency_rules tests.architecture.test_no_feishu -v
```

## 变更检查清单

- 业务规则或状态变化：先改 `internal`，并补充对应单元测试。
- 新外部能力：先定义端口，再实现 `external` 适配器，最后在 `composition` 注入。
- 路由或命令变化：同步 `external/api/app.py`、`external/cli/commands.py` 和 README。
- 配置变化：同步 `composition/settings.py`、`.env.example` 和 README。
- 表字段或日程变化：同步 `config/*.toml`、解析校验和适配器测试。
- 提交前运行完整测试，并确认架构测试通过。
