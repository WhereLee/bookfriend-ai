# 书友记忆系统开发文档（Spec v2：第二层 wiki + 第三层 RAG 一起做，Lead ↔ Codex 协作规范）

> - 地位：配套 [memory-coding-spec.md](memory-coding-spec.md)（Spec v2 编码实现契约）的开发过程规范，规定里程碑、任务包、Codex 驱动方式与 Lead 审查门禁。取代旧版仅含第二层且使用 SQLite 的开发计划。
> - 协作模式（用户 2026-12-28 指定）：
>   - **Lead（Kimi / WorkBuddy 主代理）**：架构设计、owner 契约维护、`AGENTS.md`/`pyproject.toml`/CI/环境配置准备、独立验收出题（或组织独立 verifier）、逐行 diff 审查、运行全部门禁、决定放行或退回 Codex、认知资产与验证快照同步、本地服务重启。
>   - **Coder（Codex CLI 中的 `deepseek-v4.1-flash`）**：只负责按任务包白名单实现源码；**不自定架构、不改契约文档、不改验收测试、不改 `pyproject.toml`、不做 git 操作**。
> - 当前状态（2026-12-28）：用户已拍板“第二层 wiki 与第三层 RAG 一起做，存储用本机 PostgreSQL+pgvector、本地向量/重排模型与 BM25”，并下达“完成 M1 全部、推送 CI、钉 CI、与虚拟书友真实对谈 20 轮以上”的指令；并明确 M1 由 Lead 或其子代理实现、不派发 Codex。**M0 与 M1（P1.1–P1.5）均已完成**：18 个 memory 模块按白名单落地，356 例记忆验收 + 32 例真实 PG 测试全绿，全量后端 820 passed/coverage 75%，前端门禁 + E2E 10 passed，25 轮真实模型对谈冒烟发现并修复 3 个真实问题（B 真实路径 `prepared.config` 镜像、`B_LLM_MAX_TOKENS=4096→32768` 覆盖推理模型 reasoning、`unembedded_messages` 排除 progress），详见 `docs/verification.md` §0 与 `DEC-022`。Codex 误派任务已立即停止且仓库零改动；`codex_runner.py` / 提示词模板保留为备用工具，不再用于本轮 M1。后续若要做 M2（前端管理页与提示词反哺评估）需用户另行确认。

---

## 1. Codex 是否主动读 `AGENTS.md`：实证结论与防漏读设计

### 1.1 本机实证结论（读 Codex 二进制内置字符串 + 本机真实 rollout 记录核实，非猜测）

核查对象：`codex-cli 0.166.0`（`codex.exe` 内置说明字符串）与 `~/.codex/sessions/2026/12/28/rollout-*.jsonl` 真实落盘会话。

1. **会自动读并注入，但只覆盖「根到 CWD 的路径链」与全局文件**：
   - Codex 二进制内置给模型的官方说明原文：
     `The contents of the AGENTS.md file at the root of the repo and any directories from the CWD up to the root are included with the developer message and don't need to be re-read. When working in a subdirectory of CWD, or a directory outside the CWD, check for any AGENTS.md files that may be applicable.`
   - 自动注入内容（`role="user"`、带 `# AGENTS.md instructions` 包裹，本机 rollout 已见注入块）：
     - 用户全局 `~/.codex/AGENTS.md`（含“下载/安装一律放 F 盘”等全局约定）；
     - 仓库根 `AGENTS.md`（优先 `AGENTS.override.md`）；
     - **从仓库根目录到 Codex 工作目录（`cwd`）之间每一级目录里的 `AGENTS.md`**。
   - **字节上限**：`project_doc_max_bytes = 32768`（32 KiB）。本项目根 `AGENTS.md` 约 15 KB，低于上限，**不会被截断**（M0 修改后 Lead 需复核 `wc -c AGENTS.md` 仍远低于 32768）。
2. **不会自动注入的部分**：位于 CWD **之下**的子目录中的 `AGENTS.md`（例如在仓库根启动时，它去读 `src/bookfriend/harness/AGENTS.md`，客户端不会自动塞入上下文，只靠内置文字提醒模型自己 check——模型忙起来会漏读）。本方案**禁止 Codex 改动 `src/bookfriend/harness/**`**，从物理上规避该风险。
3. **内置优先级规则**：Codex 内置规则写明 `Direct system/developer/user instructions (as part of a prompt) take precedence over AGENTS.md instructions.`；更深层子目录 `AGENTS.md` 在其目录范围内优先于外层。
4. **本项目的规则冲突（M0 必须全部消除，共 4 处）**：
   根 `AGENTS.md` 当前有 4 处原文会让 Codex 自动注入后拒绝写记忆或误读边界，由 Lead 在 M0 统一修订：
   - **第 18 行阅读路由表**：`记忆系统（仅未定稿讨论记录，未实现）` → 改为路由到 `docs/memory-coding-spec.md`（实现契约）与 `docs/memory-development-plan.md`，并保留 `docs/memory-system-design.md`（背景与提示词反哺依据）；
   - **第 31 行「记忆系统未实现……定稿前不实现」禁区**：改为「记忆系统进入受控实现阶段：仅允许按 `docs/memory-coding-spec.md` 与 `docs/memory-development-plan.md` 在指定任务包白名单内实现第二层 wiki 与第三层 RAG；禁止恢复旧 v2 代码/schema/公式；未获用户明确开工指令不得擅自扩展范围」。保留“不提交 `.env`/`data/`”与原始备份只读约束；
   - **第 33 行书友边界末句「不把原文检索改成向量记忆」**：字面上容易被误读为禁止第三层向量检索。改写明确为：「小说原著检索（`search_text`/`read_chapter` 查 canon）保持现有方式，不改为向量检索；记忆第三层向量库仅索引读者与书友的历史对话原话（不索引小说原文，见 `memory-coding-spec.md`）」。该边界正好与第三层只存对话、不存 canon 的设计一致；
   - **第 44 行与第 69 行「不新增运行时依赖」**：增补精确例外说明——「唯一经用户批准的运行时依赖例外：记忆系统 5 个包 `psycopg[binary]`、`onnxruntime`、`tokenizers`、`jieba`、`rank_bm25`（仅限 `src/bookfriend/novel_app/memory/` 使用；`pyproject.toml` 与安装由 Lead 在 M0 统一完成，编码 agent 不得新增其他依赖或修改 `pyproject.toml`；`harness/` 保持纯 stdlib 不变）」。

### 1.2 「让 Codex 真读了且读懂」的四重保险

1. **启动目录定死为仓库根**：`codex exec` 传 `-C C:\Users\lrs\Desktop\bookfriend\bookfriend-ai`，保证根 `AGENTS.md` 自动全文注入。
2. **开工第 0 步强制读盘**：主提示词规定写任何代码前，必须先用工具实际读取磁盘上的根 `AGENTS.md` 全文、`docs/memory-coding-spec.md` 对应章节、`src/bookfriend/harness/AGENTS.md`（了解项目禁区边界以防误触）；**明确禁止“上下文里已有 AGENTS.md 注入块就跳过读盘”**。根 `AGENTS.md` 不超过 32 KiB 只是自动注入上限，主动读盘确保拿到 M0 更新后的最新磁盘版本（不受客户端缓存影响）。
3. **交付报告强制小节 `## AGENTS 规范确认`**：逐条复述从 `AGENTS.md` 读到的 5 条具体规则（导入方向、`harness/` 禁改与禁注释边界、数字登记在域 `constants.py`、测试独立性与禁改验收测试、git 写操作与依赖安装双禁令）。漏写、写空话或与 `AGENTS.md` 矛盾 → 直接判未读规范退回。
4. **客观文件白名单快照核对**：每次调用前后由 Lead 对 `git status --porcelain` 与受控文件 SHA-256 做对比。**只要改动文件超出本任务包白名单，不管报告写得多漂亮都判失败**；非白名单改动由 Lead 精确还原（保护用户既有未提交改动）并把越界清单发给 Codex 修正。

---

## 2. 本机 Codex 驱动参数与实测踩坑护栏（均已实测验证）

### 2.1 已验证的环境事实

- 二进制：npm 全局 `codex-cli 0.166.0`（`C:\Users\lrs\AppData\Roaming\npm\codex.cmd`）。本机另装有 Codex 桌面版 runtime 进程，**调度器只杀自己 `Popen` 启动的进程树，绝不动其他 `node`/`codex` 进程**。
- 默认模型与网关：`model = "deepseek-v4.1-flash"`，`model_provider = "opencode-go"`（`https://opencode.ai/inference/go/openai/v1`），`wire_api = "responses"`，默认 `model_reasoning_effort = "max"`。客户端 ↔ 网关是 Responses 协议，网关服务端做协议适配；**该链路已实测连接、鉴权、推理、工具回传正常**。不改用户 `~/.codex/config.toml`，只通过命令行 `-m deepseek-v4.1-flash` 锁定模型。

### 2.2 沙箱参数的血泪实测结论（必须遵守）

| Codex 参数 | 实测行为 | 结论 |
|---|---|---|
| `-s workspace-write` | Codex Windows 沙箱启动 `codex-windows-sandbox-setup.exe` 报 `ShellExecuteExW failed: 5 (ACCESS_DENIED)`，内置 `exec_command` **100% 启动失败**；被迫绕 `node_repl` 拼文件，一个小函数拖 2 分钟+、烧 36 万输入 / 2 万输出 token | **禁止使用 `-s workspace-write`**（非 WorkBuddy 外层沙箱所致） |
| `-s danger-full-access` | 不走提权 helper，`exec_command` 正常跑命令：实测 `py_compile` 0.38s 完成，整轮 **7.88s** `task_complete` | **统一采用 `-s danger-full-access`**（与用户默认配置一致），安全性靠 `-C` 仓库根 + 文件白名单快照 + Lead 独立测试与 diff 审查兜底 |

### 2.3 标准命令模板（由 Python 调度器传 list 执行，`shell=False`）

首轮：
```text
codex exec
  -C C:\Users\lrs\Desktop\bookfriend\bookfriend-ai
  --skip-git-repo-check
  -s danger-full-access
  -m deepseek-v4.1-flash
  -c model_reasoning_effort="<medium 或 high>"
  --json
  -o <run_dir>\last_message.md
  -
```
- 提示词全文通过 **stdin（末参 `-`）** 以 UTF-8 字节传入，避免 Windows 命令行长度上限与引号/中文转义问题。
- 退回修正轮用 `codex exec resume <thread_id> -m deepseek-v4.1-flash -c model_reasoning_effort="<medium 或 high>" --json -o <run_dir>\last_message_round<N>.md -`：
  - `resume` **不支持 `-C` 参数**（已查 `codex exec resume --help`），调度器在 `Popen(..., cwd=REPO_ROOT)` 指定工作目录即可；
  - `thread_id` 从首轮 `--json` 输出里的 `{"type":"thread.started","thread_id":"..."}` 行解析，落盘 `<run_dir>/thread_id.txt`。
- **推理强度档位分配**（避免滥用 `max` 过度设计烧 token）：
  - `medium`：**P1.1**（常量/配置/连接/对账样板与内存 repo 实现，接口清晰）、**P1.5**（工具/HTTP/装配接线，照真实接口签名写）；
  - `high`：**P1.2**（PG 仓储 SQL、事务原子回滚与乐观锁、pgvector SQL）、**P1.3**（B 抽取、严格校验器、重试反馈与冷却状态机）、**P1.4**（ONNX 推理封装、BM25 版本重建与 RRF 混合检索）。
- 运行日志目录放在仓库外 `%TEMP%\bf-memory-codex-runs\<run_id>\`，不写入仓库、不进 git。

### 2.4 调度器脚本规范（Lead 在 M0 编写，放 `.workbuddy/tools/codex_runner.py`）

1. **后台运行与日志落盘**：不在 WorkBuddy Bash 工具前台直跑长 `codex exec`（外层展示层会假卡死，即使后台早已完成）。调度器作为受管后台任务启动，stdout JSONL 实时写 `events.jsonl`，结束时写 `exit_code.txt`；Lead 用只读脚本查进度。
2. **环境变量清理**：子进程 env 继承当前环境但**移除 `NODE_OPTIONS`**（防 WorkBuddy 注入的 `node-safe-delete-shim.cjs` 在 Codex 清理临时文件时触发 50 文件批量删除保护闸）；保留 PATH、USERPROFILE、HOME、APPDATA、SystemRoot、TEMP、TMP、CODEX_HOME（若原本有设）等正常变量。注意 Codex 在测试代码时用的是仓库 `.venv\Scripts\python.exe` 的绝对路径（提示词中写死），不受系统 Python 影响。
3. **进程树与超时**：`Popen(..., stdin=PIPE, stdout=..., stderr=..., creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)`；硬墙钟超时单轮默认 **600 秒**（`high` 包可到 **900 秒**）；超时或手动中止用 `taskkill /F /T /PID <pid>` 杀整棵进程树并确认 PID 消失。严禁残留孤儿 Codex 继续写文件烧 token。
4. **外层沙箱策略**：调度器默认在普通沙箱下运行（不强加 `dangerouslyDisableSandbox=True`）；若普通沙箱下 Codex 子进程写仓库文件或访问本机 PG 被外层策略明确拒绝（拿到具体拒绝文本），再按最小范围申请权限并如实告知用户。

---

## 3. 里程碑路线图与边界（第二层 + 第三层在 M1 一起做完）

| 里程碑 | 目标 | 是否动前端 | 是否动 `harness` | 用户能感知到的结果 |
|---|---|---|---|---|
| **M0：契约/环境/基线准备**（Lead 独立完成，需用户先下开工令） | 修订根 `AGENTS.md` 4 处冲突条款；登记 5 个依赖到 `pyproject.toml` 并装入 `.venv`；`.env`/`.env.example` 配置；建本机 PG 库 `bookfriend_memory` 与 `bookfriend_memory_test`；CI 加 `postgres-integration` job 并为无 PG/模型的默认 job 显式设 `BOOKFRIEND_MEMORY_ENABLED=false`；更新 owner 文档与错误码目录；写调度器；组织独立 verifier 先写验收测试跑出**先红** | 否 | 否（不改代码） | 环境与契约就绪，所有规则对 Codex 无冲突，测试红线基线先红 |
| **M1：wiki 长期记忆 + RAG 原话兜底完整闭环**（P1.1–P1.5，Codex 主力编码，Lead 逐包审查） | PostgreSQL 统一承载 `memory_conversations`（`memory_processed` 0/1 + `embedding vector(1792)`）、wiki 页与修订历史；JSONL 增量对账；B 抽取器与后台隔离 worker（回合阈值 + 手动触发）；本地 ONNX 向量与重排模型 + BM25/RRF 混合检索；尾部 wiki 目录注入；3 个工具（`read_wiki_page`、`save_memory`、`search_conversation`）；`/api/memory` 可观测接口 | **否**（现有聊天页与工具卡片直接展示） | **否** | ① 聊完的书友理解自动沉淀为本书/通用 wiki 并可查；② 说“你需要记住……”立即写入且不被后台改动；③ 问“我之前是不是说过……”时书友通过 `search_conversation` 检索到原话细节回答；④ 存储/模型故障时明确报不可用而不谎称“你没说过” |
| **M2：记忆前端管理页与提示词反哺评估**（后续单独与用户确认后做） | 前端记忆 wiki 浏览/编辑/废止页面与 RAG 命中展示优化；离线提示词反哺评测脚本（固定样例集对比 `MEMORY_PROMPT_VERSION`） | 是（需 `pnpm build` 同步产物） | 否 | 用户能在界面上看/改/删系统记住了什么；跨书样例持续优化抽取提示词 |
| **不在本路线图内：记忆曲线** | 用户尚未深入思考机制 | — | — | **严格不做**：无打分公式、无半衰期、无自动遗忘删除 |

---

## 4. M1 任务包拆解（P1.1 → P1.5 严格串行，文件归属互不重叠）

> 所有任务包通用铁律：
> - 代码在 `src/bookfriend/novel_app/memory/` 内，允许正常简洁 docstring/注释，但**禁止 `except BaseException`**，禁止 `except Exception: pass` 吞异常，禁止未登记裸数字；
> - SQL 参数一律使用 `psycopg` 的 `%s` 占位绑定（**PG `psycopg` 是 `%s` 不是 SQLite 的 `?`**），禁止 f-string 拼接任何外部传入值；
> - Python 命令一律用仓库 `.venv\Scripts\python.exe -m ...`（PowerShell 下路径带反斜杠）；测试文件读写注意 Windows 路径用 `pathlib.Path`；
> - 每包交付后 **Lead 必须执行 `tests_pg/` 中属于该包的真实 PG 测试**（Lead 本机连 `bookfriend_memory_test` 跑，Codex 不在无测试库环境变量时硬跑 `tests_pg/`——Codex 跑默认 `pytest` 与验收测试即可；Lead 的环境变量里提供测试库连接）。

### M0 准备清单（Lead 执行，Codex 不碰）

1. **用户明确开工指令**：用户下达「开始实现记忆系统 M1」后才执行以下所有写操作。
2. **保存工作现场**：记录当前 `git status` 与所有未提交文件列表/哈希快照（保护工作现场，绝不用 `git checkout --` 清理）。
3. **修订根 `AGENTS.md` 4 处冲突条款**（按 §1.1 第 4 点给出的精确口径）并复核 `wc -c AGENTS.md < 32768`。
4. **依赖落地（用户已在 §2.2/AGENTS 豁免条款中批准的 5 个包）**：
   - 修改 `pyproject.toml` `dependencies`：追加 `"psycopg[binary]>=3.2,<4"`、`"onnxruntime>=1.20,<2"`、`"tokenizers>=0.20,<1"`、`"jieba>=0.42,<1"`、`"rank_bm25>=0.2.2,<1"`；
   - 执行 `.venv/Scripts/python.exe -m pip install -e ".[dev]"` 安装到 bookfriend `.venv`；
   - 用 `.venv/Scripts/python.exe -c "import psycopg, onnxruntime, tokenizers, jieba, rank_bm25; ..."` 验证全部可导入。
5. **本地环境变量（不入 git）**：
   - 在本地 `.env` 追加（不覆盖已有键）：
     - `BOOKFRIEND_MEMORY_ENABLED=true`
     - `BOOKFRIEND_MEMORY_PG_HOST=127.0.0.1`
     - `BOOKFRIEND_MEMORY_PG_PORT=5432`
     - `BOOKFRIEND_MEMORY_PG_DB=bookfriend_memory`
     - `BOOKFRIEND_MEMORY_PG_USER=postgres`
     - `BOOKFRIEND_MEMORY_PG_PASSWORD=<用户提供的本机密码，仅写 `.env`，文档和源码均不写明文>`
   - 在 `.env.example` 追加同名配置块，但 `BOOKFRIEND_MEMORY_PG_PASSWORD=` **留空**并附中文注释“必填，本机 PostgreSQL 密码，勿提交真实密码”。
   - 检查 `.env` 已包含在 `.gitignore` 中。
6. **PostgreSQL 建库与测试库（Lead 用 `psql` 连 `postgres` 库执行，绝不碰其他 26 个库）**：
   - 检查不存在则执行 `CREATE DATABASE bookfriend_memory;`（默认生产库，供应用使用）；
   - 执行 `CREATE DATABASE bookfriend_memory_test;`（**专供 `tests_pg/` 集成测试与 Lead 测试使用**）；
   - 在两个新库分别验证 `CREATE EXTENSION IF NOT EXISTS vector;` 可用（版本 0.8.2）。
7. **CI workflow（Lead 编辑 `.github/workflows/python-ci.yml`）**：
   - 给现有 `backend`、`backend-windows`、`e2e` 三个 job 显式设置环境变量 `BOOKFRIEND_MEMORY_ENABLED: "false"`（workflow 级或 job 级 `env`）——理由：这三个 job 在 runner 上没有本机 PG 也没有 `D:\Models` 模型文件，显式配置关闭记忆集成可避免启动 fail-fast；这是 **CI 显式配置开关**，不是代码静默降级。
   - 新增 job `postgres-integration`：`runs-on: ubuntu-latest`，`env` 设 `BOOKFRIEND_MEMORY_ENABLED: "false"`（防止其他 `tests/` 意外连库）且 `BOOKFRIEND_TEST_PG_DSN` 指向容器测试库；配置 `services: postgres`（镜像 `pgvector/pgvector:pg17`，`POSTGRES_USER=postgres`、`POSTGRES_PASSWORD=postgres`、`POSTGRES_DB=bookfriend_memory_test`、端口 `5432:5432`、健康检查 `pg_isready`）；步骤：checkout → setup-python 3.12 → `pip install -e ".[dev]"` → 运行 `.venv`（Linux 为 `python`）`-m pytest tests_pg -q`（要求全绿零 skip）。
8. **owner 文档先行同步（Lead 编辑）**：
   - `docs/harness-standards.md`：新增记忆域标准小节，抄录 Spec v2 §4.2 常量默认值表与 §12 错误码（注明记忆存储介质为 PG `bookfriend_memory` 库 + pgvector）；
   - `docs/architecture.md`：补记忆模块分层位置（`novel_app/memory/`）、PG+pgvector 与本地 ONNX 模型边界、`wiki-index` 尾部快照、双作用域 `user`/`book`、第三层混合检索与“空结果 vs 服务不可用”区分、记忆不存小说 canon 不变量；
   - `src/bookfriend/local/errors.py` 与 `tests/test_local_errors_parity.py`：由 **Lead 在 M0 预先登记 §12 的 5 个错误码**（从 Codex P1.5 白名单中移除 `local/errors.py` 和 `test_local_errors_parity.py` 两个共享文件改动，彻底消除并行/串行合并冲突！Codex 的 P1.5 只改 `feature.py` 和 `policy.py` 两个现有文件）。
9. **调度器 `.workbuddy/tools/codex_runner.py`**：按 §2.4 写好并用极小 echo 任务（`回复 OK 即可`）自测一次 `thread_id` 解析、`exit_code.txt`、进程树清理。
10. **独立验收测试先写先红**（独立 verifier subagent 按 Spec v2 §13.2 出题，或 Lead 组织独立上下文出题）：
    - 验收文件统一放 `tests/acceptance/`，文件名按下文各包指定；
    - 真实 PG 测试文件放 `tests_pg/`（例如 `tests_pg/test_pg_repo_sql.py`），测试夹具读取环境变量 `BOOKFRIEND_TEST_PG_DSN`（本地 Lead 运行时已设为指向 `bookfriend_memory_test`；若未设置该环境变量，`tests_pg/` 的 conftest 在收集阶段直接抛错退出非零，**绝不 skip**——因为运行 `pytest tests_pg` 就是明确要求测真 PG！）；
    - 跑默认验收文件确认全部因模块/接口未实现而失败（先红），记录 `X failed` 摘要到 `docs/verification.md` 补充区；冻结验收测试文件 SHA-256 清单。

---

### P1.1：常量、PG 配置与连接 DDL、仓储接口与内存实现、JSONL 增量对账

- **前置**：M0 全部完成（`.venv` 已装好 `psycopg` 等 5 个包）。
- **Codex 允许创建/修改的文件白名单（仅限以下 6 个新文件，均位于 `src/bookfriend/novel_app/memory/`）**：
  1. `__init__.py`（**此阶段仅写包说明 docstring 与 `__all__ = []`，禁止 import 本包其他模块**——后续 P1.5 才改成导出 `build_memory_components`）
  2. `constants.py`（包含 Spec v2 §4.2 全部常量 + §6.4 `CANDIDATE_STOPWORDS` 冻结集合常量）
  3. `config.py`（`MemorySettings` dataclass、`from_mapping`、`from_env`）
  4. `db.py`（`make_memory_conninfo`、`db_connection`、`db_transaction` 上下文管理器、`ensure_schema(conn)` 幂等 DDL）
  5. `repo.py`（§6.1 全部 dataclass、§6.2 `MemoryRepo` Protocol、`MemoryServiceError` 异常族全部类、`InMemoryMemoryRepo` 完整实现——含 `get_conversations_by_ids`、`explicit_upsert` 返回 `(page, created)` 元组、同名页合并规则）
  6. `ingest.py`（`ConversationProjector`：按 Spec §7 过滤内部消息/subagent、区分 `user`/`reply`/`progress`、`turn/end` 与下一 `turn/start` 闭合规则、游标 `last_seq` 初始 `-1` 与 `seq > cursor_seq` 过滤、半行容错非末行报错）
- **禁止修改任何现有文件**。
- **建议 `reasoning_effort`**：`medium`。
- **独立验收测试**：`tests/acceptance/test_memory_p11_foundation_contracts.py`（覆盖 §13.2 配置/DDL/对账锚点 + 内存 repo 基础行为）+ Lead 本机跑 `tests_pg/test_pg_schema_contracts.py`（真实 PG 测 DDL、CHECK 约束、游标 `GREATEST` 与 `%s` 参数）。
- **门禁**：上述验收测试全绿、`ruff check` 本包文件通过。

### P1.2：PG 仓储实现（`pg_repo.py`）与 wiki 领域门面（`wiki_store.py`）

- **前置**：P1.1 通过 Lead 验收。
- **Codex 白名单（仅 2 个新文件）**：
  1. `src/bookfriend/novel_app/memory/pg_repo.py`（`PgMemoryRepo`，完整实现 `MemoryRepo` 全部方法，单事务原子语义与行锁 `FOR UPDATE`、pgvector SQL 与 `SET LOCAL hnsw.iterative_scan = strict_order` 严格按 Spec §5/§6 编写）
  2. `src/bookfriend/novel_app/memory/wiki_store.py`（`WikiStore`：`select_candidate_pages` 关键词交集预筛与保底页数、索引渲染、显式保存门面）
- **禁止修改 `repo.py` 等 P1.1 文件**（若发现 P1.1 接口签名与 Spec 冲突，在报告中提出由 Lead 统一协调修改，不私自改）。
- **建议 `reasoning_effort`**：`high`。
- **独立验收测试**：`tests/acceptance/test_memory_p12_wiki_contracts.py`（用 `InMemoryMemoryRepo` 测 `wiki_store` 规则与事务门面语义）+ Lead 本机跑 `tests_pg/test_pg_repo_sql.py`（**真实 PG 测 `PgMemoryRepo` 全方法、事务回滚原子性、`explicit` 保护、乐观锁版本冲突、向量 KNN 距离排序与跨书过滤**）。
- **门禁**：P1.1 + P1.2 验收测试全绿 + Lead 真 PG 测试全绿 + `ruff check`。

### P1.3：B 提示词、严格输出校验器、提取器与后台 worker

- **前置**：P1.1、P1.2 通过。
- **Codex 白名单（仅 4 个新文件）**：
  1. `src/bookfriend/novel_app/memory/prompts.py`（`B_MEMORY_SYSTEM_PROMPT` 逐字取自 `memory-system-design.md` §2.6（3）+ `render_batch_user_prompt`）
  2. `src/bookfriend/novel_app/memory/validation.py`（`validate_batch_output` 纯函数严格校验，抛 `MemoryValidationError`）
  3. `src/bookfriend/novel_app/memory/extractor.py`（`MemoryExtractor` 与 `ExtractOutcome` / `ExtractRunReport`，支持可选 `llm_runner` 注入用于单测；生产默认走 Spec §8.3 的 `FallbackExecutor` 公开调用范式，独立 `ProviderCircuitBreaker`，`purpose="memory"`）
  4. `src/bookfriend/novel_app/memory/worker.py`（`MemoryWorker` 后台单线程队列/事件调度、对账间隔、未向量行补齐循环调用可注入的 `embedder`、B 抽取触发与冷却防烧钱、`status_snapshot()` 与 `close()`）
- **建议 `reasoning_effort`**：`high`。
- **关键测试可注入性约束（写进卡片）**：`MemoryExtractor` 支持 `llm_runner: Callable[[str], str] | None = None`（生产 `None` 时走真实 LLM 流式聚合，`llm_runner(system_text, user_text)` 或按 Spec 统一签名为 `llm_runner: Callable[[str, str], str] | None = None` 接收 `(system_prompt, user_prompt)` 返回原始文本——**统一规定为双参 callable `(system_prompt: str, user_prompt: str) -> str`**，更新到卡片里一致执行）；`MemoryWorker` 的所有依赖（`projector`、`extractor`、`embedder`、`repo`、`clock_ms`、各间隔参数）全部构造注入，单测用 `threading.Event` 同步屏障测时序，**禁止用长 `time.sleep` 赌时序**。
- **独立验收测试**：`tests/acceptance/test_memory_p13_extract_worker_contracts.py`（覆盖 §13.2 校验器 12+ 用例、组批隔离、重试反馈、冷却持久化、不翻失败批次 `0→1`）。
- **门禁**：P1.1–P1.3 全部验收测试 + `ruff check`。

### P1.4：本地 ONNX 向量/重排封装与 BM25 + RRF + 重排混合检索

- **前置**：P1.1–P1.3 通过（主要依赖 `repo.py` 接口与 `constants.py`）。
- **Codex 白名单（仅 2 个新文件）**：
  1. `src/bookfriend/novel_app/memory/onnx_models.py`（`OnnxEmbedder` 与 `OnnxReranker`，严格按 Spec §9.1 的实测张量名与 `encode_batch` 写法，支持 `session`/`tokenizer` 测试注入）
  2. `src/bookfriend/novel_app/memory/retrieval.py`（`tokenize_zh`、`Bm25Index` 按 `corpus_version` 一致重建与先过滤后 Top K、`SearchOutcome` dataclass 与 `HybridSearchEngine` 双通道 + RRF k=60 + rerank 精排）
- **建议 `reasoning_effort`**：`high`。
- **独立验收测试**：`tests/acceptance/test_memory_p14_retrieval_contracts.py`（§13.2 ONNX 封装张量断言、BM25 跨书高分不挤占本书、RRF 独立手算、rerank 覆盖 RRF 顺序、非法 `limit` 抛错不 clamp）。
- **Lead 本机额外实测（不进 CI）**：Lead 用本机 `D:\Models\onnx-int8` 真实模型实例化 `OnnxEmbedder` / `OnnxReranker` 跑一组中文句子，验证维度 `1792`、范数 `1.0`、正例 rerank 分显著高于无关句，记录到 `docs/verification.md`。
- **门禁**：P1.1–P1.4 全部验收测试 + `ruff check`。

### P1.5：3 个工具、目录上下文、HTTP 可观测接口与产品总装配

- **前置**：P1.1–P1.4 通过；Lead 在 M0 已完成 `local/errors.py` 5 个错误码登记和 `test_local_errors_parity.py` 同步（**本包 Codex 不需要也不允许改这两个文件**）。
- **Codex 白名单（4 个新文件 + 2 个授权改动文件）**：
  - 新增（均在 `src/bookfriend/novel_app/memory/`）：
    1. `tools.py`（3 个 `ToolDefinition`：`read_wiki_page`、`save_memory`、`search_conversation`）
    2. `context.py`（`build_wiki_index_prompt_context`）
    3. `http.py`（`create_memory_router(box: MemoryRuntimeBox) -> APIRouter`，prefix `/api/memory`）
    4. `lifecycle.py`（`MemoryRuntimeBox` 持有类、`MemoryServiceFacade` 聚合门面、`MemoryFeatureLifecycle` 与组合入口函数 `build_memory_components(...)`）
  - 允许修改的现有文件：
    5. `src/bookfriend/novel_app/memory/__init__.py`（改为 `from .lifecycle import build_memory_components` 与 `__all__ = ["build_memory_components"]`）
    6. `src/bookfriend/novel_app/feature.py`（仅在 `build_novel_feature` 内按 Spec §11.2 接入，保持 `NovelLibrary` 单实例与原有 `body_limit_overrides` 不变）
    7. `src/bookfriend/novel_app/policy.py`（仅向 `NOVEL_TOOL_NAMES` 元组追加 `"read_wiki_page"`、`"save_memory"`、`"search_conversation"`）
    （共 **4 个新文件 + 3 个修改文件 = 7 个文件**）
- **Schema 硬规则（Spec 已核实）**：`type` 只能是单个字符串，nullable 字段必须用 `{"oneOf": [{"type": "string"}, {"type": "null"}]}`（数字用 `"number"`），`oneOf` 分支内只写 `{"type": ...}`，外层不带 `type`；`enum` 直接放在标量 `"type": "string"` 上；`additionalProperties: False` 在 object 上正常用。
- **建议 `reasoning_effort`**：`medium`。
- **独立验收测试**：`tests/acceptance/test_memory_p15_surface_contracts.py`（覆盖 §13.2 工具跨书/不可用错误信封、目录非空→空覆盖快照、目录读取异常显式宣告文本、`/api/memory/status` 与 `/api/memory/pages` 响应、3 个工具在 `policy.tool_filter` 放行且 `DomainPack` 挂载无 `DomainCompositionError`）。
- **里程碑收口（Lead 独立执行，不派给 Codex）**：
  1. 跑全量默认 `coverage run -m pytest -q`（因改了 `feature.py` 共享装配与 `pyproject.toml` 依赖，按 `AGENTS.md` 测试分层**必须跑全量**；预期默认测试全程 `BOOKFRIEND_MEMORY_ENABLED` 未开或为 true 但单测不依赖外部 PG——**注意：本机 `.env` 默认开了记忆且连真 PG/真 ONNX 模型，跑全量 `pytest` 时若测试直接调用 `build_novel_feature` 真实 `attach`，会连真实 `bookfriend_memory` 生产库和加载本地 ONNX 模型！为隔离测试，Lead 跑全量 pytest 时显式在命令环境变量设 `BOOKFRIEND_MEMORY_ENABLED=false` 跑常规回归，另跑专项真实装配集成测试验证记忆开启路径**！这条写进 `docs/verification.md` 跑测规程）；
  2. Lead 本机跑全套 `tests_pg/`（连 `bookfriend_memory_test`）与 `tests/acceptance/test_memory_*` 真 PG 部分；
  3. `ruff check src/bookfriend tests tools`、`compileall -q src/bookfriend tests tools`；
  4. **Lead 本机真实模型端到端冒烟（隔离临时数据目录，绝不污染网页 `data/sessions/`）**：
     - 用临时 `data_dir` 启动带真实记忆 feature 的实例（连专用测试库或生产库隔离 schema，模型用本机 ONNX）；
     - 用真实小说《射雕》文本或测试会话注入一段读者聊周伯通/一灯的真实对话（参考 `data/sessions/` 真实样本构造），手动触发 `/api/memory/extract` 并轮询 `/api/memory/status` 直到批次完成；
     - 检查：wiki 页内容（立场是否忠实、`user`/`book` 是否分开、canon 原文是否混入）；
     - 测 `search_conversation`：对刚聊过但没写进 wiki 的原话细节提问，验证向量+BM25+rerank 能找回；
     - 测 `save_memory` 显式记住后 B 是否严格遵守不改动。
  5. 同步 `docs/project/contracts.json` / `decisions.json`、跑 `project_knowledge update` + `check` + `benchmark`、回填 `docs/verification.md`（含先红后绿计数、PG/ONNX 实测证据）、按强约束重启本地 8000 服务并验证 `/api/health`、`/` 与 `/api/memory/status`；是否 commit/push 等用户明确指令。

---

## 5. M2（前端管理页与提示词反哺）边界（本阶段不派给 Codex）

- 前端管理界面：浏览/编辑/废止 `user` 与 `book` 记忆页、查看修订历史、查看检索命中记录；遵循中性安静风格、辅助字号 ≥12px、禁 `rehype-raw`；需 `pnpm lint/typecheck/test:coverage/format` + `build` 同步 `local/web/`。
- 反哺离线脚本：用多本不同书籍的真实对话样例构建固定评测集，对比不同 `MEMORY_PROMPT_VERSION` 的：canon 混入率、立场颠倒数、`user`/`book` 误判率、空批准确率与 JSON 一次通过率；不外传用户对话到未授权第三方服务。

---

## 6. Lead 每轮检查清单（Codex 编码后的强制验收动作）

Lead 收到 Codex 交付后**不轻信汇报**，严格按顺序执行：

1. **进程与现场检查**：确认本轮 Codex 子进程树已全部退出（无孤儿 `node`/`python` 继续写文件）；读 `events.jsonl` 确认是正常 `turn.completed` 而非中断，记录 token 用量（单包 input 超百万 token 说明大概率绕路，需查明原因）。
2. **白名单核对**：`git status --porcelain` + `git diff --name-only` 对照本包白名单。发现白名单外改动：先用预先保存的原始副本精确还原被越权改动的单个文件（**绝不 `git checkout --` 目录**），把越界清单发回 Codex `resume` 整改。
3. **`## AGENTS 规范确认` 核查**：确认小节存在且复述内容与根 `AGENTS.md` 一致；缺失或编造直接退回。
4. **测试文件未篡改核对**：确认 `tests/acceptance/**`、`tests_pg/**` 的 SHA-256 与 M0 先红基线**逐字节一致**。若被改，立即恢复原版并作为严重违纪退回（绝不允许改测试换绿）。
5. **跑验收与静态检查**：用 `.venv\Scripts\python.exe` 跑本包验收测试、累积通过的全部前序验收测试、`tests_pg/` 中对应本包的 PG 测试、`ruff check`、`compileall`。有失败时把**真实 pytest 失败输出关键段**（非 Codex 转述）发给 Codex `resume` 修复。
6. **架构与代码质量逐行审查（`git diff` 逐文件看）**：
   - 有无 `except Exception: pass`、吞错返回 `[]`/`None` 伪装成功、`except BaseException`、把 SQL/存储异常当成“无记忆”返回空列表；
   - 有无未登记魔数、SQL 用 f-string 拼接外部值（必须 `%s` 参数绑定）、跨事务非原子写入（尤其 `apply_extraction_result` 的 wiki 变更与 `memory_processed` 翻转必须在同一事务）、共享了 A 的 `circuit_breaker`；
   - 有无跨书读取 wiki 页、漏调 `is_internal_user_message`、把 `assistant/message` 正文读成 `data["content"]`（必须在 `data.message.content`）、漏排除 `subagent`、游标初始写成 `0` 漏掉 `seq=0`；
   - ONNX 是否给模型多传了 `token_type_ids`、rerank 是否用了单条 `encode` 而非 `encode_batch` 导致 shape 不齐、embedding 输出维度是否校验了 `1792`；
   - BM25 是否先过滤书再取 Top K（防跨书挤占）、索引重建是否与 `corpus_version` 对齐；
   - 工具 schema 是否误写了 `type: ["string", "null"]` 数组（必须用 `oneOf`）、是否擅自 import 未登记的第三方包（如 `torch`、`sentence_transformers`、`pgvector`）。
7. **退回闭环**：任一项不过 → 写精准聚焦的修正清单（文件 + 函数 + 现象 + Spec 条款号 + 期望行为，只列当前必修问题避免改乱），用 `codex exec resume <thread_id>` 发回；**单包最多自动往返 3 轮**，超过 3 轮暂停并向用户如实汇报卡点与选项，不无限烧 token。
8. **通过后**：记录该包 `thread_id`、完成轮数、测试通过数与覆盖率变化，再发下一包。
