# RecordHub

基于 MySQL 与 DeepSeek 的团队工作日志、评价和周期分析服务。

RecordHub 通过网页录入日志和审核结果，定时生成 AI 评语、阶段进展和月度部门分析。业务记录写入 MySQL。云文档汇报与旧平台通知已暂停，企业微信通知待接入。

## 功能

### 每日日志评价

- 默认读取前一日日志，按组织关系确定评价人。
- 使用 S01 生成「肯定之处 / 改进之处」，写入 AI 评价表。
- 网页和兼容的 WorkBuddy API 提交人工评价，截止后未提交的单元使用已有 AI 结果定稿。
- 支持跨部门任职，并按部门分别确定评价范围和统计口径。

### 周期分析

周期分析默认关闭，需设置 `RECORDHUB_WORKFLOW2_ENABLED=true`。

| 编号 | 内容 | 材料范围 | 确认 |
| --- | --- | --- | --- |
| S04 | 阶段工作进展与困难 | 每 3 个完整自然日，仅日志原文 | 部长确认或修改 |
| S05 | 人员建议 | 上一自然月 | 部长确认或修改 |
| S06 | idea 清单 | 上一自然月 | 部长确认或修改 |
| S07 | 学生例会重点人员 | 上一自然月 | 部长确认或修改 |

阶段进展、人员建议、idea 清单和例会重点人员分别保存 AI 草稿和人工改稿。月度三项共用一次网页审核提交。较早的每日快照可用当日归档名册、MySQL 日志和评语重建。团队周度汇报暂停。

### WorkBuddy

对话入口（前缀 `/api/v1`）只有五个接口，共用一个 Token；每个请求都带姓名和手机号后四位，服务端按这两项认定同一个人。

- **认人**：`POST /workbuddy/verify` 返回这个人可提交的部门、能否批改、能否查询及可见范围，以及提交窗口和批改窗口的当前状态。
- **提交**：`POST /workbuddy/work-logs` 按部门逐条落库；响应给出本次写入了哪些部门（`submitted_department_ids`），以及今天已有内容、本次没覆盖的部门（`not_covered`）。
- **待批**：`POST /workbuddy/reviews/pending` 只列日志评价，窗口外也返回列表。
- **批改**：`POST /workbuddy/reviews` 提交「确认无误」或改写内容，直接写库。
- **查日志**：`POST /workbuddy/logs` 查本人或权限范围内的下级日志；范围用快捷枚举或起止日期表示，不限天数，按 50 条一页用明文 `offset` 翻页。

### 网页端

浏览器里填写日志、审核日志与报告，入口是 `recordhub serve` 的根路径。

- **登录**：姓名 + 手机号后四位；会话是签名的 HttpOnly cookie，30 天内不用重新登录。
- **填写日志**：每天 00:00–23:59 可提交和修改，提交时直接入库。多部门用户可单独提交某一部门，也可一次提交同一正文到全部可选部门。
- **审核**：骨干和部长在 07:00–22:30 之间确认或修改 AI 评语、阶段小结和月度报告；窗口外只能查看。
- **时间**：所有开放与截止时间由服务端按 `config/schedules.toml` 计算，页面不写死。

### 运维

- APScheduler 每日生成 `AppointmentPlan`，MySQL 预约簿派发到期任务并记录重试。
- 未交日志的提醒按「人 × 部门」判定：应交部门是有基层或骨干任职且在编的部门；跨部门的人只交了一个部门，仍会被提醒其余部门。部长没有可提交任职，不收日志提醒。
- JSONL 日志按日期、文件大小、目录容量和保留天数清理。
- 工作流执行状态和当日组织名册保存在本地，用于恢复任务与重建历史分析材料。

## 代码定位

完整依赖规则和组件契约见 [`ARCHITECTURE.md`](ARCHITECTURE.md)。

| 关注点 | 入口 |
| --- | --- |
| 进程入口、配置检查 | `src/recordhub/composition/entrypoint.py` |
| 环境配置 | `src/recordhub/composition/settings.py` |
| 日程配置 | `src/recordhub/composition/schedules.py` |
| 依赖组装、后台生命周期 | `src/recordhub/composition/runtime.py` |
| HTTP 路由、Token、错误映射 | `src/recordhub/external/api/app.py`、`src/recordhub/external/api/ops_auth.py` |
| 网页端路由、会话 cookie、静态资源 | `src/recordhub/external/web/` |
| 网页端登录与今日待办 | `src/recordhub/internal/web/` |
| CLI 参数和命令分发 | `src/recordhub/external/cli/commands.py` |
| 每日评价 | `src/recordhub/internal/worklog/service.py` |
| 日志提交、查询、批改 | `src/recordhub/internal/worklog/submission.py`、`src/recordhub/internal/worklog/query.py`、`src/recordhub/internal/worklog/review.py` |
| 周期分析 | `src/recordhub/internal/periodic_analysis/service.py` |
| S04–S09 契约 | `src/recordhub/internal/periodic_analysis/skills.py` |
| 本地状态 | `src/recordhub/external/persistence/` |
| 调度、告警 | `src/recordhub/external/scheduler/`、`src/recordhub/external/observability/` |
| 架构测试 | `tests/architecture/test_dependency_rules.py`、`tests/architecture/test_no_feishu.py` |

## 运行要求

- Python 3.11+
- MySQL 8.0.19+ 和已准备好的组织数据
- DeepSeek API Key
- 可访问 DeepSeek 的网络

## 安装

PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e .
Copy-Item .env.example .env
```

核心配置：

| 变量 | 用途 |
| --- | --- |
| `DEEPSEEK_API_KEY` | DeepSeek API Key |
| `RECORDHUB_STATE_DIR` | 本地状态目录；可选，默认 `data/state-v2` |
| `RECORDHUB_MYSQL_HOST` / `_PORT` / `_USER` / `_PASSWORD` / `_DATABASE` | 组织与工作流数据库 |

按需配置 `RECORDHUB_ADMIN_TOKEN`、`RECORDHUB_WORKBUDDY_TOKEN` 和 `RECORDHUB_OPS_TOKEN` + `RECORDHUB_OPS_PASSWORD`；网页端另需 `RECORDHUB_WEB_SESSION_SECRET` 作为会话 cookie 的签名密钥。完整变量说明见 `.env.example`。

配置文件：

- `config/schedules.toml`：时区、任务时间、提交窗口和确认截止时间。
- `prompts/S01.txt`、`S04.txt`–`S10.txt`：运行时提示词。

## CLI

```text
recordhub config check
recordhub serve --host 0.0.0.0 --port 8100

recordhub worklog run --date YYYY-MM-DD
recordhub worklog resume --date YYYY-MM-DD
recordhub worklog statistics --date YYYY-MM-DD
recordhub worklog finalize --date YYYY-MM-DD
recordhub worklog write-evaluations --date YYYY-MM-DD
recordhub workbuddy flush --date YYYY-MM-DD

recordhub analysis run --kind stage --date YYYY-MM-DD
recordhub analysis resume --run-id <run_id>
recordhub analysis retry --kind all

recordhub cache refresh --cache organization
recordhub diagnostics export --event-id <event_id>
recordhub diagnostics export --execution-id <execution_id>

recordhub database init
```

当前启用的分析类型为 `stage` 和 `monthly`。

提交已直写 MySQL，`recordhub workbuddy flush` 没有待刷内容，仅保留兼容。

首次启动 MySQL 工作流前，使用 `recordhub database init` 初始化表。升级旧日志暂存表时会核查每条记录的人员和部门引用。遇到缺少所属部门或无效编号的暂存记录，先按原提交范围核对，保留原记录。既有组织编号直接沿用。

## 组织架构存储

组织架构（人员、部门、任职、骨干带教）的**事实源是本地 MySQL**。

| 表 | 编号 | 存什么 |
| --- | --- | --- |
| `org_department` | `D01` | 部门、部长 |
| `org_person` | `P001` | 人员、组织职务（团队负责人/管理员）、手机号、企微主体与成员账号、主部门 |
| `org_membership` | `M001` | 任职：一个人在某个部门的角色；跨部门即多行 |
| `org_backbone_assignment` | `A001` | 骨干表：某个骨干审哪些同学的日志 |

`org_person.open_id` 是旧飞书 OpenID 历史列：运行时不再读写，等企业微信账号绑定完成后再迁移删除。

派生而不落库的部分：`Person.role`（组织职务优先，否则主部门任职的角色）、
`Membership.leader_id`（基层看骨干表、骨干看部长、部长看团队负责人）、
部门骨干名单（视图 `v_department_backbone`）。

首次部署：

```bash
recordhub database init              # 建表，可重复执行
```

成功结果写入 stdout；日志和错误写入 stderr。参数错误退出码为 `2`，配置或业务失败为 `1`，成功为 `0`。

## HTTP API

管理、运维和 WorkBuddy 路由定义在 `src/recordhub/external/api/app.py`，网页端路由在 `src/recordhub/external/web/routes.py`，前缀都是 `/api/v1`。

| 路由组 | 路由 |
| --- | --- |
| 健康检查 | `GET /health/live`、`GET /health/ready` |
| 每日流程 | `POST /admin/worklogs/{date}/run`、`POST /admin/worklogs/{date}/resume`、`POST /admin/worklogs/{date}/statistics`、`POST /admin/worklogs/{date}/finalize`、`POST /admin/worklogs/{date}/final-evaluations` |
| 批改合并与问题 | `POST /admin/worklogs/{date}/reviews/merge`、`GET /admin/worklogs/{date}/issues` |
| 通知 | `POST /admin/notifications/send`、`GET /admin/notifications/{date}` |
| 组织 | `GET/POST /admin/organization/persons`、`PUT/DELETE /admin/organization/persons/{person_id}`、`POST /admin/organization/refresh` |
| 周期分析 | `POST /admin/analysis/{kind}/{date}`、`POST /admin/analysis/runs/{run_id}/resume`、`GET /admin/analysis/runs/{run_id}`、`POST /admin/analysis/retry` |
| 运维每日流程 | `POST /ops/worklogs/{date}/run`、`POST /ops/worklogs/{date}/resume`、`POST /ops/worklogs/{date}/statistics`、`POST /ops/worklogs/{date}/finalize`、`POST /ops/worklogs/{date}/final-evaluations` |
| 运维批改合并与问题 | `POST /ops/worklogs/{date}/reviews/merge`、`GET /ops/worklogs/{date}/issues` |
| 运维通知 | `POST /ops/notifications/send`、`GET /ops/notifications/{date}` |
| 运维组织 | `GET/POST /ops/organization/persons`、`PUT/DELETE /ops/organization/persons/{person_id}`、`POST /ops/organization/refresh` |
| 运维周期分析 | `POST /ops/analysis/{kind}/{date}`、`POST /ops/analysis/runs/{run_id}/resume`、`GET /ops/analysis/runs/{run_id}`、`POST /ops/analysis/retry` |
| WorkBuddy 认人 | `POST /workbuddy/verify` |
| WorkBuddy 提交 | `POST /workbuddy/work-logs` |
| WorkBuddy 待批 | `POST /workbuddy/reviews/pending` |
| WorkBuddy 批改 | `POST /workbuddy/reviews` |
| WorkBuddy 查日志 | `POST /workbuddy/logs` |
| 网页端 | `POST /web/session`、`DELETE /web/session`、`GET /web/today`、`POST /web/work-logs`、`POST /web/reviews` |

`/ops/*` 与 `/admin/*` 一一对应，处理逻辑相同，只是鉴权换成双因子；`/admin/*` 保留给脚本和 curl。

批改与提交一样直写 MySQL，没有待合并的本地暂存；`reviews/merge` 端点仍然保留，合并数恒为 0。

管理员路由使用 `RECORDHUB_ADMIN_TOKEN`；WorkBuddy 五个路由共用 `RECORDHUB_WORKBUDDY_TOKEN`；运维路由需要两道凭据：`Authorization: Bearer <RECORDHUB_OPS_TOKEN>` 和请求头 `X-Ops-Password`（`RECORDHUB_OPS_PASSWORD`）。运维密码连续输错 5 次锁 10 分钟，锁只存在进程内，重启即清零。

网页端路由不收 Token：登录者从签名 cookie 认出，`person_id` 一律取自 cookie，不接受请求体或查询参数。前端页面在 `/`，静态资源在 `/static/*`。

应用显式处理的领域错误、FastAPI HTTP 错误、参数校验错误和未预期异常使用统一结构，包含 `error.code`、`error.message`、`error.details` 和 `error.request_id`；响应头同时返回 `X-Request-ID`。

## 状态与日志

`RECORDHUB_STATE_DIR` 可能包含：

| 路径 | 内容 |
| --- | --- |
| `worklog/<date>.json` | 每日运行、快照和通知状态 |
| `cache/*.json` | 组织等缓存 |
| `periodic_analysis/<run_id>.json` | 周期任务状态 |
| `periodic_activation.json` | 周期分析首次启用日期 |
| `rosters/<date>.json` | 历史组织名册 |
| `appointments.sqlite3` | 调度预约和重试状态 |
| `admin_alerts.sqlite3` | 管理员事故、分析和投递台账 |

建议新部署使用新的空目录。状态存储不会迁移旧数据；检测到 `workflow1/`、`workflow2/` 等旧标记或不支持的 schema 时会拒绝启动，不会自动删除。

日志提交和人工批改都直接写入 MySQL（分别是 `worklog_submission` 和 `worklog_review_submission` 表），状态目录不再保留提交暂存和批改暂存。

运行日志位于 `RECORDHUB_LOG_DIR`，默认 `logs/`。

## 当前实现边界

- `GET /api/v1/health/ready` 只返回静态 `ready`。`recordhub config check` 会检查必需变量，但不会调用完整的 `AppSettings.validate()`；完整校验在构造应用时执行。
- 企业微信通知在 `.env` 的 `DEFAULT` 和 `CORP_B` 配置块分别填写智能机器人 API 长连接模式的 `BOT_ID` 和 `BOT_SECRET`。人员通过 `org_person.wecom_account` 选择 `default` 或 `corp-b`，通过 `wecom_userid` 指定所在企业的成员账号。日志、阶段和月度待审提醒按 `config/schedules.toml` 的 `notify_at` 调度，云文档汇报保持暂停。管理员告警单独配置 `RECORDHUB_WECOM_ADMIN_USERID`。
- `RECORDHUB_STALE_INCOMPLETE_ALERT_DAYS` 和 `RECORDHUB_STALE_INCOMPLETE_PURGE_DAYS` 已有设置及状态存储方法，但尚未接入调度动作；当前不会自动告警或清理超期未完成状态。

## 测试

```powershell
python -m unittest discover -s tests -v
```

测试覆盖领域规则、状态存储、调度、API、CLI、LLM 适配器、架构依赖规则和「无飞书残留」守护，不访问真实数据库或 DeepSeek。

## 部署与安全

- 必须单进程运行，不要使用多个 uvicorn worker，也不要同时启动两个实例。
- 网页端登录只校验姓名和手机号后四位，安全性弱：只在公司内网或 VPN 后开放；公网暴露前需要加失败限流。
- 建议由 systemd 或宝塔托管 `recordhub serve`，由反向代理负责 HTTPS。
- 修改 `config/schedules.toml` 后重启服务。
- 升级前备份 `.env`、状态目录和日志。
- `.env`、状态、日志和含 Token 的交付文档不得提交。
- 大模型只接收业务所需文本；告警资料按数据而非指令处理。
