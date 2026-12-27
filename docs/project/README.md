# 项目认知系统（Project Knowledge）

本目录是 bookfriend-ai 的**项目认知基础设施**：把“代码里的事实”“人拍板的契约与决策”“按任务编译的上下文”和“变更后的更新/校验”连成一套闭环。目标是让新的开发 agent/维护者在**不读完整仓库**的情况下，拿到全局约束、准确定位细节、算清影响面，并在每次编码后把认知资产同步更新。

它不是运行时功能：`tools/project_knowledge/` 只依赖 Python 标准库，不被 `src/bookfriend/` 导入、不进入 Python 运行时依赖、不参与前端构建，也不需要安装新包或调用外部模型。

## 1. 目标与边界

系统回答五类问题：

1. **定位**：某行为由哪些模块、符号、路由、工具、事件负责。
2. **结构**：模块依赖方向、调用/引用、测试映射是什么。
3. **契约**：哪些行为是承诺，依据在哪份 owner 文档的哪一节，由哪些测试守着。
4. **决策**：为什么这样做、哪些取舍已被接受、影响哪些契约。
5. **影响**：改一处会牵动哪些模块、测试、契约与决策，以及提交前必须更新什么。

明确的非目标与边界：

- **不把 LLM 摘要当事实源**：结构事实由确定性静态提取得到；契约与决策由人维护并带出处；LLM 只负责阅读/推理。
- **不做运行时行为推断**：动态导入、反射、配置分支、真实模型/外部服务行为不在静态索引内；影响分析是“候选清单”，不是运行证明。
- **不替代验证**：契约登记必须指向真实测试；测试是否足够仍由验收/评审判断，索引不证明正确性。
- **不读取敏感数据**：索引输入仅限受控源码、测试、文档与注册表；`.env`、`data/`、`logs/`、会话、构建缓存和 `node_modules` 永不进入索引或生成物。
- **不新增运行时/前端依赖**：工具零第三方依赖；前端索引由 Python 静态解析 TS/TSX 声明、导入与词法引用（非类型检查器，精度边界见 §8）。

## 2. 分层结构

| 层 | 内容 | 位置 | 维护方式 |
|---|---|---|---|
| 事实层 | Python/TS 模块、符号、导入、调用/引用、路由、工具、事件来源常量、测试用例与测试映射 | `docs/project/generated/index.json`、`repo-map.md` | 工具从代码重生成，不手改 |
| 意图层 | 契约（owner 文档锚点 + 代码/测试映射）、决策记录、更新纪律 | `docs/project/contracts.json`、`decisions.json`、`docs/project/README.md` | 人维护；行为/契约/取舍变化时同步更新 |
| 查询与编译层 | CLI 查询、模块/符号/影响分析、L0–L3 任务上下文包 | `tools/project_knowledge/` | 代码维护；无状态读取事实层与意图层 |
| 保障层 | 注册表/锚点/链接校验、生成物新鲜度、测试与基准覆盖、CI `knowledge` 门禁 | `tools/project_knowledge/`、`.github/workflows/python-ci.yml` | `update` 本地刷新，`check` 本地/CI 校验 |

工作流闭环：**改代码/测试/文档 → 更新契约/决策/验证快照 → `update` 重建事实与地图 → `check` 全部校验 → 提交/CI**。

## 3. 产物与数据模型

生成物全部在 `docs/project/generated/`，**禁止手改**；`update` 以原子写方式重建，内容只由当前输入决定，不含时间戳、绝对路径或 git 提交号，Windows/Linux 输出一致（换行归一为 `\n`）。

- `index.json`：机器可读事实索引（见下）。
- `repo-map.md`：人/agent 可读的项目地图（规模、层间依赖、入口、测试概览、契约/决策索引、更新协议）。
- `manifest.json`：`sourceFingerprint`（输入源码/测试/注册表的内容指纹）与生成物 SHA-256。

`index.json` 结构（`schemaVersion=1`）：

```json
{
  "schemaVersion": 1,
  "generator": {"name": "project-knowledge", "version": 1},
  "sourceFingerprint": "<sha256>",
  "inputs": {"count": 0},
  "stats": {
    "pythonModules": 0, "frontendModules": 0, "modules": 0,
    "symbols": 0, "calls": 0, "routes": 0, "tools": 0,
    "tests": 0, "testCases": 0, "contracts": 0, "decisions": 0, "benchmarkCases": 0
  },
  "modules": [
    {"id": "py:bookfriend.local.runtime", "language": "python", "path": "src/bookfriend/local/runtime.py", "name": "bookfriend.local.runtime", "imports": ["py:..."], "lineCount": 0}
  ],
  "symbols": [
    {"id": "py:bookfriend.local.runtime:LocalRuntime.submit", "name": "submit", "qualified": "LocalRuntime.submit", "module": "py:bookfriend.local.runtime", "kind": "method", "path": "src/bookfriend/local/runtime.py", "line": 0, "endLine": 0}
  ],
  "calls": [
    {"from": "<symbol id>", "to": "<symbol id>", "line": 0, "source": "python-ast"}
  ],
  "routes": [
    {"method": "GET", "path": "/api/health", "handler": "health", "file": "src/bookfriend/local/server.py", "line": 0}
  ],
  "tools": [
    {"name": "list_books", "module": "bookfriend.novel_app.domain", "file": "src/bookfriend/novel_app/domain.py", "line": 0}
  ],
  "sourceKinds": [
    {"constant": "INTERNAL_USER_SOURCE_KINDS", "module": "bookfriend.harness.session.events", "path": "src/bookfriend/harness/session/events.py", "line": 0, "values": ["..."]}
  ],
  "tests": [
    {"path": "tests/acceptance/test_x.py", "language": "python", "kind": "acceptance", "cases": ["test_x"]},
    {"path": "frontend/tests/features/X.test.tsx", "language": "typescript", "kind": "unit", "cases": ["..."]},
    {"path": "frontend/e2e/integrity.spec.ts", "language": "typescript", "kind": "e2e", "cases": ["..."]}
  ],
  "testTargets": [
    {"test": "tests/test_local_http_sse.py", "module": "py:bookfriend.local.server"}
  ]
}
```

提取口径：

- **Python 模块/符号**：`src/bookfriend/**/*.py`；模块 ID `py:<dotted module>`；符号为顶层函数/类与类方法（`kind=function|class|method`），带 `line/endLine`。
- **前端模块/符号**：`frontend/src/**/*.{ts,tsx}`；模块 ID `ts:<repo-relative path>`；符号为顶层 `function/class/const/interface/type/enum`（含 `export` 与默认导出；`kind` 取声明类型），带 `line/endLine`。只做静态声明解析，不做类型推断。
- **导入**：解析 Python 绝对/相对导入与前端相对/`@/` 导入，只保留指向索引内模块的边；外部包（FastAPI/React 等）不计入模块依赖。
- **调用/引用**：Python 用 AST 在函数/方法体内解析对同模块顶层符号、导入符号、类方法与导入模块函数的调用；前端按导入/本地绑定在顶层符号行范围内做词法调用与 JSX 引用匹配。`calls` 是**静态候选边**（`source=python-ast` 或 `typescript-lexical`），不覆盖动态分派/类型重载/运行时注入。
- **路由**：扫描 Python 装饰器 `@<obj>.<get|post|put|patch|delete|options|head>("/path", ...)`，记录方法、路径、处理函数、文件、行号。
- **工具**：扫描 `ToolDefinition(name="...", ...)`（兼容 `ToolSpec`）调用。
- **事件来源常量**：扫描模块级 `*_SOURCE_KINDS` 字符串集合赋值（支持字面量集合、`frozenset(...)`、已有常量引用与集合 `|` 合并）。
- **测试**：Python 收集 `tests/**/test_*.py` 顶层 `test_*` 函数/`Test*` 方法（`unit`/`acceptance` 按目录）；前端收集 `frontend/tests/**/*.test.{ts,tsx}` 的 `it/test` 标题（`unit`）、`frontend/e2e/**/*.spec.ts` 的 `test` 标题（`e2e`），以及 `frontend/e2e/fixture_server.py` 这条测试支持文件（`language:"python", kind:"e2e", cases:[]`，不进模块/符号，仅作为测试清单条目与指纹输入；对应 README §8 的边界说明）。`testTargets` 记录测试文件直接导入的索引内模块（Python `bookfriend.*`、前端 `@/`/相对 `src`）。
- **输入范围**（决定 `sourceFingerprint` 与生成物）：`src/bookfriend/**/*.py`、`frontend/src/**/*.{ts,tsx}`、`tests/**/*.py`、`frontend/tests/**/*.{ts,tsx}`、`frontend/e2e/**/*.{ts,tsx,py}`、`docs/project/contracts.json`、`docs/project/decisions.json`、`docs/project/benchmark-cases.json`。其他文件（文档、CI、`tools/`、`frontend/e2e/fixture_server.py` 虽计入指纹但不产符号、运行配置、`data/`、`.env` 等）不进入事实索引；索引内容以指纹覆盖的输入为新鲜度依据。
- **指纹**：按仓库相对 POSIX 路径排序，对每个输入计算换行归一后的 UTF-8 内容 SHA-256，再整体 SHA-256；因此仅改换行/文件名大小写不会产生假变更。

## 4. 注册表格式

### 4.1 契约 `docs/project/contracts.json`

```json
{
  "schemaVersion": 1,
  "contracts": [
    {
      "id": "ARCH-LAYERS",
      "title": "分层依赖方向",
      "owner": "架构",
      "doc": "docs/architecture.md",
      "heading": "1. 总览与依赖方向",
      "tags": ["architecture", "core", "layers"],
      "code": ["src/bookfriend/**/*.py"],
      "tests": ["tests/test_architecture_boundaries.py"]
    }
  ]
}
```

- `id`：大写字母/数字/连字符，唯一；`title/owner/doc/heading/tags/code/tests` 必填。`heading` 是对应 Markdown 文档中**去掉 `#` 与首尾空白后的精确标题文本**，必须唯一命中一个标题；该标题下的正文即契约内容（不复制进 JSON）。
- `code`：非空列表，仓库相对 POSIX 路径或通配模式（`*` 不跨 `/`，`**` 跨目录，`?` 单字符）；每个模式必须至少命中一个现有文件。
- `tests`：非空列表，同样的路径/模式语法；每个模式必须至少命中一个测试文件（`tests/**/test_*.py` 或 `frontend/tests/**`、`frontend/e2e/**`）。契约必须有真实测试锚点。
- `tags` 包含 `core` 的契约进入 L0 常驻宪法；**core 契约也可因任务相关度或显式 `--contract`/`--file` 同时进入 L1**（L0 是常驻全局摘要/入口，L1 是命中契约的详细条目；两者不互斥）。其余契约按任务相关度进入 L1。`owner` 为职责标签（非人员密钥）。
- 不保留“失效/已删除契约”：契约下线时删除条目，并在决策记录/验证快照说明。

### 4.2 决策 `docs/project/decisions.json`

```json
{
  "schemaVersion": 1,
  "decisions": [
    {
      "id": "DEC-001",
      "title": "……",
      "status": "accepted",
      "recordedOn": "2026-12-27",
      "context": "……",
      "decision": "……",
      "consequences": ["……"],
      "contracts": ["ARCH-LAYERS"],
      "code": ["src/bookfriend/**"],
      "tests": ["tests/test_architecture_boundaries.py"],
      "tags": ["architecture"],
      "supersedes": [],
      "supersededBy": null
    }
  ]
}
```

- `status` 为 `accepted` 或 `superseded`；`superseded` 必须有 `supersededBy`，且被取代方在 `supersedes` 中反向引用；`accepted` 的 `supersededBy` 必须为 `null`；引用链不得成环、不得指向不存在 ID。
- `contracts` 可空但必须都指向现有契约；`code`/`tests` 可空（纯流程/原则决策），非空时每个模式必须命中现有文件 / 测试。
- 决策记录只追加、不静默改写；改变决定时新建条目并标旧条 `superseded`。`recordedOn` 使用 `YYYY-MM-DD`，补录历史决定时写录入日期并在 `context` 注明“补录”。

### 4.3 理解基准 `docs/project/benchmark-cases.json`

```json
{
  "schemaVersion": 1,
  "cases": [
    {
      "id": "BENCH-EVAL-ERROR",
      "task": "修复评测 run_case 把模型错误误报为 timeout 的问题",
      "expect": {
        "contracts": ["NOVEL-EVAL"],
        "decisions": ["DEC-003"],
        "files": ["src/bookfriend/novel_app/eval.py"],
        "tests": ["tests/acceptance/test_eval_case_contracts.py"]
      }
    }
  ]
}
```

- 每个 case 的 `task` 只给自然语言任务，不附文件/契约提示；`benchmark` 仅用 `context --task` 编译结果做**确定性检索覆盖**评测：`expect.contracts` 必须在 L1 契约、`decisions` 在 L1 决策、`files`/`tests` 在 L2 列表，缺失即失败。期望的 ID 与路径必须事先存在。
- 基准衡量的是“上下文编译器能否只凭任务描述捞到正确契约/决策/文件/测试”，不是模型答题正确率；真实模型效果仍需人工评测。每次新增高频流程/重要契约时补 case。

## 5. 查询与上下文编译

命令统一从仓库根运行（也可用 `--repo <path>` 指向另一份仓库；`--repo` 放在子命令前）：

```bash
python -m tools.project_knowledge update                 # 重建生成物并全量校验（提交前必跑）
python -m tools.project_knowledge check [--json]         # 只读校验：注册表/锚点/链接/基准/生成物新鲜度
python -m tools.project_knowledge overview [--json]      # 规模、模块层次、入口、契约/决策概览、新鲜度
python -m tools.project_knowledge find <query> [--kind file|symbol|contract|decision|test] [--json]
python -m tools.project_knowledge module <path-or-module> [--json]
python -m tools.project_knowledge symbol <query> [--json]
python -m tools.project_knowledge impact <path-or-symbol>... [--json]
python -m tools.project_knowledge impact --changed [--json]
python -m tools.project_knowledge contracts [--json]      # 或 contract <id>
python -m tools.project_knowledge contract <id> [--json]
python -m tools.project_knowledge decisions [--json]      # 或 decision <id>
python -m tools.project_knowledge decision <id> [--json]
python -m tools.project_knowledge context --task "<任务>" [--file PATH]... [--contract ID]... [--json] [--output PATH]
python -m tools.project_knowledge benchmark [--json]
```

- 退出码：0 成功；1 校验/新鲜度/基准失败或查询目标不存在/多义（人类输出或 JSON errors）；2 命令行用法错误。`--json` 时 stdout 只有合法 JSON。**所有 `--json` 失败输出统一信封** `{"schemaVersion":1,"ok":false,"errors":[{"code":str,"message":str}]}`（`check`/`benchmark`/`update` 可同时带各自 summary/暖字段；错误 code 用 `registry`/`links`/`freshness`/`benchmark`/`index`/`query`/`usage` 分类，usage 由 argparse 在 stderr 输出并 exit 2）。
- 新鲜度语义：`check` 在生成物 stale/缺失时 exit 1（生成物缺失/过期错误码 `freshness`）；`overview`/`context`/`impact` 在索引存在但 stale（源码/注册表变化未 update）时**仍返回结果并 exit 0**，在 `freshness.warnings` 与 `warnings` 中明确提示；生成物/索引缺失或不可读时 `overview`/`context`/`impact`/`find`/`module`/`symbol` exit 1，错误码 `index`。`find`/`module`/`symbol`/`contract`/`decision` 查询无结果/未知 ID 错误码 `query`、exit 1；多义时 `symbol` 额外输出 `matches`（同错误信封或含 matches 字段均可，至少保证 code=`query` 可读）。
- `module`/`symbol`/`contract`/`decision` 接受路径、模块名或 ID；多义时输出候选并以 1 退出。`impact` 目标可为路径或符号查询；`--changed` 取 `git diff HEAD`（暂存+未暂存）与未跟踪未忽略文件，去重排序。
- `impact` JSON 至少含：`targets`、`changedFiles`、`directDependents`、`transitiveDependents`、`affectedModules`（后三者均模块 ID 列表）、`symbols`、`contracts`、`decisions`、`tests`（`{path, reason}` 列表）、`routes`、`tools`、`freshness`、`reminders`。契约匹配 changed/affected 文件（code 或 tests 模式）；决策匹配相关契约或 code/tests；测试 = 相关契约的 tests 展开 + 直接导入受影响模块的 testTargets。`reminders` 固定提醒更新契约/决策/测试/验证快照并跑 `update`/`check`。
- `context` 输出 L0–L3（Markdown 默认；`--json` 给结构化包）：

  ```json
  {
    "schemaVersion": 1,
    "task": "...",
    "freshness": {"indexFresh": true, "generatedFresh": true, "warnings": []},
    "l0": {"contracts": [{"id": "...", "title": "...", "doc": "...", "heading": "..."}], "rules": ["..."]},
    "l1": {
      "contracts": [{"id": "...", "title": "...", "doc": "...", "heading": "...", "reason": "..."}],
      "decisions": [{"id": "...", "title": "...", "status": "accepted", "reason": "..."}],
      "modules": [{"id": "...", "reason": "..."}]
    },
    "l2": {
      "files": [{"path": "...", "reason": "..."}],
      "symbols": [{"id": "...", "qualified": "...", "path": "...", "line": 0, "reason": "..."}],
      "tests": [{"path": "...", "reason": "..."}],
      "commands": ["..."]
    },
    "l3": {"links": [{"label": "...", "target": "..."}]},
    "warnings": ["..."]
  }
  ```

  - **L0 全局宪法**：`core` 契约、固定规则（每次编码后更新相关契约/决策/测试/验证并运行 `update`/`check`、不提交 `.env`/`data/`/日志、自动测试不调真实付费 LLM、构建产物不手改）、以及新鲜度提示。
  - **L1 相关子系统**：按任务文本（ASCII 词 + 中文二元组）对契约 `id/title/heading/tags/code 文件名` 与决策字段打分取前若干；**core 契约同样参与词面选取**；并自动带出匹配契约关联的 accepted 决策及显式 `--contract`；`--file` 会带入对应模块/文件相关契约。`--file`、`--contract` 可重复。
  - **L2 任务切片**：匹配契约的 code/tests 展开、`--file` 指定文件、任务命中的符号、依赖的测试映射；附建议验证命令与固定更新命令。
  - **L3 下钻入口**：`repo-map.md`、`index.json`、契约/决策 JSON、相关文档/源文件路径。
  - 索引缺失时报错退出 1；索引/生成物过期或工作树脏时在 `freshness.warnings`、Markdown 顶部与 `warnings` 显著提示，不假装新鲜（仍返回结果供定位）。`--output` 把与 stdout 完全一致的渲染结果写到指定路径（仍同时打印到 stdout；建议放仓库外，避免无意提交）。
  - 匹配是确定性的词面检索，不理解同义词/隐式业务语义；任务描述应带模块/功能/行为关键词；缺乏命中时返回警告并给 `overview`/`repo-map.md` 入口，不编造。agent 拿到包后仍须阅读链接的精确代码/文档并用测试验证。

### 5.1 各命令 JSON 最小约定

除上面已给出结构的 `check` / `impact` / `context` / `benchmark` 外，其余命令的 `--json` 至少包含以下字段（可增加字段；stdout 只有合法 JSON）：

- `overview --json`：`{"schemaVersion":1,"stats":{…与 index.stats 相同键…},"freshness":{"indexFresh":bool,"generatedFresh":bool,"warnings":[str]},"warnings":[str]}`（可另含 `modulesByLayer`、`entrypoints` 等）。
- `find --json`：`{"schemaVersion":1,"query":str,"kind":str,"results":[{"kind":"file|symbol|module|contract|decision|test","id":str,"path":str?,"title":str?}]}`；`id` 分别是路径/符号 id/模块 id/契约或决策 ID/测试路径；`--kind` 过滤有效。
- `module --json`：`{"schemaVersion":1,"module":{…模块记录…},"importedBy":[模块 id],"symbols":[…],"routes":[…],"tools":[…],"tests":[{"path":str,"reason":str}],"contracts":[契约 id],"decisions":[决策 id],"freshness":{…}}`。
- `symbol --json`：唯一命中时 `{"schemaVersion":1,"symbol":{…符号记录…},"callers":[{"id":str,"qualified":str,"path":str,"line":int}],"callees":[…],"tests":[{"path":str,"reason":str}],"contracts":[契约 id],"decisions":[决策 id],"freshness":{…}}`；无命中退出 1；多义时输出 `{"schemaVersion":1,"matches":[…]}` 并退出 1（可优先精确 qualified 唯一命中）。`module` 无命中/多义同样退出 1。
- `contracts --json` / `contract <id> --json`：前者 `{"schemaVersion":1,"contracts":[{id,title,owner,doc,heading,tags,code,tests}...]}`；后者 `{"schemaVersion":1,"contract":{…原条目…},"section":{"doc":str,"heading":str,"line":int,"text":str},"codeFiles":[path],"testFiles":[path],"decisions":[决策 id]}`；未知 ID 退出 1。
- `decisions --json` / `decision <id> --json`：前者 `{"schemaVersion":1,"decisions":[…原条目…]}`；后者 `{"schemaVersion":1,"decision":{…}}`；未知 ID 退出 1。
- `benchmark --json`：`{"schemaVersion":1,"ok":bool,"passed":int,"total":int,"cases":[{"id":str,"passed":bool,"missing":{"contracts":[id],"decisions":[id],"files":[path],"tests":[path]}}]}`；全部通过退出 0，任一缺失退出 1。
- `impact --json`：`contracts`/`decisions` 为 ID 字符串列表；`symbols` 为符号记录列表；`routes`/`tools` 为索引条目列表；`tests` 为 `{"path","reason"}` 列表；`targets`/`changedFiles`/`directDependents`/`transitiveDependents`/`affectedModules` 为字符串列表；`freshness` 同 overview；`reminders` 为字符串列表。
- `update --json`：`{"schemaVersion":1,"ok":bool,"written":[相对路径],"unchanged":[相对路径],"errors":[{"code","message"}]}`；校验失败时 `ok=false`、exit 1 且不写入。

`--output` 写出的字节与同参数 stdout 相同（UTF-8、尾部换行）；`--output` 不抑制 stdout。

## 6. 更新纪律：每次编码之后

**每次改动代码、测试、契约、决策或影响生成物的配置后，必须完成下面 4 步，缺一不可：**

1. **相关更新**：行为/接口/边界变化 → 更新对应 owner 文档与 `contracts.json`（新增或调整契约锚点/代码/测试）；取舍变化 → 追加 `decisions.json`（旧条 `superseded`）；测试/验证变化 → 更新测试用例与 `docs/verification.md`；新增/调整重要任务 → 更新 `benchmark-cases.json`。文档/契约若引用新标题，先改文档再刷新注册表。
2. **刷新事实层**：运行 `python -m tools.project_knowledge update`，它会重建 `index.json`/`repo-map.md`/`manifest.json` 并立即做全量校验；不要手改生成物。
3. **校验**：运行 `python -m tools.project_knowledge check`，再按改动面运行相关测试（`pytest`、`pnpm test`/`pnpm lint` 等）；失败即修到绿，不通过删/弱化断言换绿。CI `knowledge` job 会运行 `check`。
4. **提交前**：`git status` 确认生成物已纳入本次变更且没有 `.env`/`data/`/日志/临时上下文包；`git diff --check` 通过。若只改了文档/注册表，`update` 仍必须跑（生成物可能随契约/决策变化）；若只改了工具自身，也按本流程补测试/文档/快照并刷新生成物（如影响输入）。

`impact --changed` 可在编码前/后快速列出受影响模块、测试、契约、决策与固定提醒；它是索引，不代替人工判断。CI、独立验收与 `check` 负责机械一致性，是否“语义上写全了契约/决策”仍由作者与评审负责。

## 7. 校验、CI 与基准

`check`（`update` 构建后也调用同一套）检查：

- **注册表**：schemaVersion/字段类型/唯一 ID；契约锚点在文档中唯一存在；code/tests 模式至少命中一个文件（tests 必须命中测试文件）；决策引用、状态、日期、取代关系自洽；基准期望引用存在。
- **文档本地链接**：`README.md`、`AGENTS.md`、`docs/**/*.md`、`frontend/README.md`、`src/bookfriend/harness/AGENTS.md` 中的相对 Markdown 链接目标存在（忽略外部 URL、页内锚点、代码块/行内代码示例）。
- **生成物新鲜度**：在内存中重新生成并与 `docs/project/generated/` 逐字节（换行归一）比较；缺失或不一致报错并提示运行 `update`。
- **基准**：`benchmark` 所有 case 必须通过（`check` 自动运行）。
- **状态输出**：人类输出逐条错误并以非零退出；`--json` 输出 `{ok, errors:[{code,message}], summary, freshness}`。错误码至少区分 `registry`、`links`、`freshness`、`benchmark`、`index`、`query`、`usage`。

CI 新增 `knowledge` job（与 backend/frontend/e2e 并列）：checkout → setup Python 3.12 → `python -m tools.project_knowledge check`。`backend`/`backend-windows` 的 ruff/compileall 覆盖 `tools/`；pytest 包含项目认知验收测试（纯 Python，无 Node/网络依赖）。远端结果与本地全量测试计数仍只记录在 [../verification.md](../verification.md)。

## 8. 已知边界与取舍

- **静态索引，不是程序分析器**：Python 调用边基于名字/导入解析，动态分派、`getattr`、字符串反射、别名重绑定会漏边；前端是声明/导入/词法引用级（非 TS 类型检查器/调用图），HOC/动态组件/重导出链可能漏。用于定位与影响候选，不用于证明无影响。
- **为什么不用 TypeScript 编译器/外部索引**：需要 Node 依赖或额外安装/服务，且会让验收测试依赖环境；当前前端规模下静态 Python 解析足够覆盖文件/声明/导入/测试映射。若未来代码规模/动态模式显著增长，可评估接入 TS compiler/SCIP 作为可选增强，但必须保持事实可由 CI 重现且不进入运行时依赖。
- **契约与决策靠人维护**：`check` 能验证锚点、文件、测试、引用存在与生成物新鲜，却不能判断“新行为是否应该有一条契约/决策”或“测试断言是否足够强”；靠更新纪律、独立验收与评审。没有真实测试的契约无法登记（tests 非空），但测试可能存在空洞覆盖。
- **测试映射基于直接导入**：辅助模块/全局 setup/动态导入不会自动关联；跨层 E2E 通过契约 `tests` 显式登记。`testTargets` 是影响分析的加速线索，不是覆盖率证明。
- **文档链接检查跳过代码块/行内代码**：用 Markdown 链接语法近似，非完整 Markdown 渲染器；HTML 链接、参考式链接、图片/外链不在保证范围。
- **不索引生成物/依赖/数据**：`src/bookfriend/local/web`、`frontend/node_modules`、`data/`、`.env`、日志、测试报告和缓存不进入事实层；`frontend/e2e/fixture_server.py` 的测试钩子只作为测试文件存在于指纹/测试清单，不进入模块符号。
- **基准不是模型考试**：它只验证任务词面能否召回正确契约/决策/文件/测试；真实模型的理解/推理质量仍需独立评测（且自动测试不调用付费 LLM）。
- **成本**：全量索引是本仓库级别的静态扫描（毫秒到秒级）；`update` 会重新读写三个生成物，CI 只跑只读 `check`。工具不缓存外部数据，避免陈旧缓存。
