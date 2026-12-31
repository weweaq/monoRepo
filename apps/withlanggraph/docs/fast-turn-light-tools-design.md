# 快速轮重构：轻量工具模式 + 自升级（设计待办文档）

> 状态：Draft v1（2026-12-30，待确认后实施）
> 范围：`apps/withlanggraph` QQ 对话链路（`state.py` / `tools/` / `middleware.py` / `context.py` / `frontends/qq.py`）
> 相关：`langTrack-tech.md`（QQ 对话链路）、`architecture-flow.mmd`（总图）
> 前置事实：2026-12-29 发生 DeepSeek DSML 原始标记泄漏到 QQ 的事故；工作区已有止血补丁（移除 tool-less `_fast_graph`、清理聊天与 companion 数据库中的 DSML 脏数据），本设计在其上继续演进。

---

## 0. 一句话

快速轮不再按字数/词表判定，也不再跳过 RAG；所有 QQ 轮次以**轻量工具集**启动，模型发现需要其他工具时调用结构化工具 `escalate_to_full`，在同一轮内解锁全量工具继续完成请求。

---

## 1. 背景与现状

### 1.1 事故回顾

2026-12-29 18:46 起，QQ 机器人连续 4 次把 DeepSeek 的原始 DSML 工具调用标记发到聊天里：

```text
<｜｜DSML｜｜ calls>
<｜｜DSML｜｜ invoke name="code_run">
...
</｜｜DSML｜｜ calls>
```

根因链：

1. 用户发「push吧」，`fast_reply_detect` 按「≤5 字 + 无中文意图词/内容词」判成快速轮。
2. 快速轮走 `_fast_graph()`，`tool_list=[]`，请求里没有任何工具定义。
3. 快速轮复用了同一份强调「用工具探测/调用工具」的 system prompt，并带着含历史 tool call 的完整会话。
4. `deepseek-flash` 决定调用 `code_run`，输出原生 DSML 标记；因为请求没有声明工具，API 不解析成 `tool_calls`，原样进入 `message.content`。
5. QQ 投递前只剥离 `<summary>`，DSML 整段发出。
6. 泄漏的 AI 消息写入 checkpoint 历史，后续「？」「咋了」继续被快速轮看到并模仿，形成连续泄漏。

### 1.2 当前工作区基线

止血补丁已做（尚未提交）：

- 删除 `_fast_graph()` / `_fast_graph_cache`，`_run_agent` 与 `_stream_agent` 统一使用 `self.graph`（全工具绑定）。
- 清理 `data/gacore_chat.db` 中 76 个历史 checkpoint（移除 124 条 DSML 消息）、22 条 writes、5 条纯 DSML writes；清理 `data/companion.db` 中 5 条事件 summary；备份位于 `data/backup/20261229-dsml-clean/`。
- 当前 `fast_reply` 仍保留，但只用于跳过 RAG 召回；`fast_reply_detect` 及其字数/词表判定仍在。

### 1.3 为什么放弃上一版修法

| 修法 | 问题 |
|---|---|
| 给 `fast_reply_detect` 加 `push`/`commit`/`清理` 等动作词 | 词表打补丁，无法覆盖所有场景（如「开工」），误判根因仍在 |
| 在快速轮 prompt 里写「严禁调用工具」 | prompt 不是硬约束；历史里已有工具调用示例时模型仍可能模仿 |
| 快速轮输出后剥离 DSML，空了回「嗯，我在。」 | 治标不治本；用户意图（如 push）没有执行，且仍依赖事后清洗 |
| 快速轮跳过 RAG 省成本 | 前提不成立：`bge-small` 是进程级懒加载缓存，只有首次加载贵，之后本地推理 + pgvector 查询很快 |

---

## 2. 目标与非目标

### 2.1 目标

- 保留快速轮的低开销意义：闲聊轮只携带小工具 schema，减少 token 与模型决策开销。
- 判定不依赖消息字数、白名单或词表，能够理解上下文意图（例如前文在讨论改代码，用户说「开工」）。
- 快速轮误判可自愈：模型发现能力不足时，用结构化工具调用升级到全量工具，同一轮内继续，不重跑用户消息、不重复历史。
- 所有轮次保持完整 RAG 召回、同一套 prompt、同一套记忆与发送链路。
- 不再出现原始 DSML 文本泄漏：请求始终带工具定义，升级也是正常 tool call。

### 2.2 非目标

- 本期不做前置小模型路由（`fast / full` 分类）；先以「所有 QQ 轮次从轻量模式启动 + 自升级」落地，路由作为后续可选优化。
- 不拆分第二套快速轮 prompt。
- 不改调度、主动消息、历史重跑等非 QQ 交互链路的默认全量工具行为。
- 不新增数据库表，不改变 RAG 存储结构。

---

## 3. 术语定义

| 术语 | 定义 |
|---|---|
| 快速轮 / 轻量工具模式 | 轮次开始时模型只能看到核心工具 + `escalate_to_full`；RAG、prompt、历史、发送链路与完整轮完全一致 |
| 完整轮 / 全量工具模式 | 模型可看到全部业务工具；`escalate_to_full` 对模型隐藏 |
| 升级 | 轻量模式下模型调用 `escalate_to_full`，中间件把 `light_tools` 置为 `False`，同一轮下一次模型调用看到全量工具 |
| 核心工具集 | 轻量模式下直接绑定的高频/轻量工具，见 §6.2 |

---

## 4. 决策记录（用户已拍板）

| 编号 | 决策 | 内容 |
|---|---|---|
| D-1 | 快速轮目标 | 省延迟和成本，但只通过缩小工具集实现，不再跳过 RAG |
| D-2 | RAG 召回 | 所有轮次都做；`embedding` 模型首次加载后进程内复用，不构成每轮瓶颈 |
| D-3 | 判定方式 | 先自升级，路由可后置；所有 QQ 轮次从轻量工具模式开始，模型需要时调用 `escalate_to_full` |
| D-4 | 核心工具集 | `get_time` + 记忆工具（`update_working_checkpoint` / `start_long_term_update` / `read_daily` / `edit_daily` / `search_daily`）+ `escalate_to_full` |
| D-5 | prompt 策略 | 同一套 prompt + 轻量模式追加说明，不维护第二套 prompt |
| D-6 | 工具过滤方式 | 单图注册全量工具，模型调用中间件按状态过滤本次请求的 `tools` |

---

## 5. 目标架构

```mermaid
flowchart TD
    A[QQ 收到消息] --> B[new_state: light_tools=True]
    B --> C[主图 self.graph: 注册全量工具]
    C --> D[build_system_prompt: 同一 prompt + 轻量模式说明]
    D --> E[全轮 RAG 召回 recall_context]
    E --> F[wrap_model_call: 过滤 tools]
    F -->|light_tools=True| G[核心工具 + escalate_to_full]
    F -->|light_tools=False| H[全部业务工具]
    G --> I{模型输出}
    I -->|闲聊| J[直接文本回复]
    I -->|调用核心工具| K[tools 节点执行]
    I -->|调用 escalate_to_full| L[after_model: light_tools=False]
    L --> K
    K --> M[下一次模型调用看到全量工具]
    M --> N[继续执行直到完成]
    J --> O[投递 QQ / 记录事件]
    N --> O
```

非 QQ 链路（`scheduler.py` / `proactive.py` / rerun 等）使用 `new_state` 默认 `light_tools=False`，直接进入全量工具模式，行为不变。

---

## 6. 详细设计

### 6.1 状态模型 `state.py`

新增字段：

```python
light_tools: bool  # True=轻量工具模式（核心工具+escalate）；False=全量工具模式
```

- `new_state(..., light_tools: bool = False)` 默认 `False`，保证非 QQ 链路默认全量工具。
- QQ `_run_agent` 构造状态时传 `light_tools=True`，所有 QQ 对话轮次从轻量模式开始。
- 升级时中间件写入 `{"light_tools": False}`，本轮后续模型调用持续使用全量工具。
- 下一轮 QQ 消息重新 `new_state(..., light_tools=True)`，轻量状态自动重置。
- 删除 `fast_reply` 字段及相关默认值、注释。

### 6.2 工具集 `tools/`

新增 `tools/escalate.py`（或等价位置）：

```python
@tool
def escalate_to_full() -> str:
    """升级为完整工具模式。

    当前处于轻量工具模式。当任务需要文件读写、执行代码、网页/浏览器、OCR、
    音乐、邮件、QQ 推送、LangTrack、新闻等未提供的工具时调用本工具；
    调用后继续完成用户请求。
    """
    return "已升级为完整工具模式，所有工具已解锁，请继续完成用户请求。"
```

核心工具集常量（建议放在 `tools/__init__.py`，避免多处硬编码）：

| 工具 | 放进核心集的原因 |
|---|---|
| `get_time` | 时间类短问题高频，系统 prompt 强制要求时间查询先调它 |
| `update_working_checkpoint` | 系统 prompt 要求重要节点更新工作记忆 |
| `start_long_term_update` | 长期记忆写入入口 |
| `read_daily` | 读取日报/历史记录 |
| `edit_daily` | 编辑日报/记录 |
| `search_daily` | 搜索历史日报 |
| `escalate_to_full` | 轻量模式专用升级入口 |

- 全量工具列表继续由 `build_tool_list` 构建，并包含 `escalate_to_full`（保证 tools 节点能执行它）。
- 中间件在全量模式下把 `escalate_to_full` 从模型可见工具中隐藏。
- 建议导出 `CORE_TOOL_NAMES` / `ESCALATE_TOOL_NAME` 常量，供中间件和 prompt 构造共用。

### 6.3 工具过滤与升级 `middleware.py`

新增中间件 `GAToolModeMiddleware`（或合并进现有中间件，但职责保持清晰）：

1. `wrap_model_call(request, handler)`
   - 读取 `request.state.get("light_tools")`。
   - 轻量模式：`tools = [t for t in request.tools if name(t) in CORE_TOOL_NAMES or name(t) == ESCALATE_TOOL_NAME]`。
   - 全量模式：`tools = [t for t in request.tools if name(t) != ESCALATE_TOOL_NAME]`。
   - 调用 `handler(request.override(tools=tools))`。
   - 工具项可能是 `BaseTool` 或 `dict`，按 `getattr(t, "name", None)` / `t.get("name")` 兼容。
2. 升级检测
   - 在 `GATurnLogicMiddleware.after_model` 中，检测 `response.tool_calls` 是否包含 `escalate_to_full`。
   - 命中时返回 `{"light_tools": False}`，并让默认路由继续把本轮 tool call 送到 tools 节点。
   - 需验证 create_agent 在 `after_model` 返回状态更新时仍按 tool_calls 路由；若框架行为不符，改为在 `wrap_tool_call` 或工具返回 `Command` 的方式更新状态。
3. 中间件顺序
   - `GAToolModeMiddleware.wrap_model_call` 与 `GAPromptMiddleware.wrap_model_call` 的嵌套顺序需确认，保证 prompt 注入和 tools 过滤都作用于同一次模型调用。
4. 防循环
   - `escalate_to_full` 在全量模式下对模型隐藏，升级后模型无法再次调用它。
   - 同一轮多次升级不会产生额外副作用（`light_tools` 已为 False）。

### 6.4 Prompt 与 RAG `context.py`

1. **恢复全轮 RAG**
   - 删除 `_rag_recall_block` 中 `if state.get("fast_reply"): return ""` 短路。
   - 删除 `build_system_prompt` 中 `fast_reply` 变量、日志及分支。
   - 可选优化（单独小任务，非必须）：`recall_context` 内 `nearby` 与 `nearby_episodic` 各自 `encode` 一次，可合并为一次编码后复用向量。
2. **轻量模式说明**
   - 在 `build_system_prompt` 末尾、时间锚点之前，当 `state.get("light_tools")` 为 True 时追加：
     - 当前处于轻量工具模式；
     - 当前可用工具列表（从 `CORE_TOOL_NAMES` + `ESCALATE_TOOL_NAME` 动态生成）；
     - 若用户请求需要其他工具（执行代码、读写文件、网页/浏览器、OCR、音乐、邮件、QQ 推送、LangTrack、新闻等），先调用 `escalate_to_full`，再继续完成请求；不要调用未列出的工具，也不要用文字假装完成需要工具的操作；
     - 普通闲聊直接用角色口吻回复，不需要升级。
   - 保持时间锚点仍在 prompt 最末尾，避免破坏现有时间守卫测试。
3. **同一条 prompt**
   - 不新增第二套 prompt 文件；仅追加轻量模式说明段。

### 6.5 QQ 链路 `frontends/qq.py`

- 删除 `fast_reply_detect`、`_FAST_REPLY_MAX_LEN`、`_FAST_REPLY_WHITELIST`、`_FAST_REPLY_INTENT_WORDS`、`_INTENT_WORDS`。
- 删除 `_fast_pending` 及 burst 合并里的 `fast` 与运算。
- `_enqueue_agent_turn`、`_run_agent`、`_stream_agent` 调用链移除 `fast` 参数。
- `_run_agent` 构造状态时传 `light_tools=True`。
- 更新相关注释与日志字段：不再叫 fast reply，改为 light tools mode。
- 保留既有的多消息合并、取消、投递、事件记账逻辑，不改变行为。

### 6.6 日志与可观测性

- 在模型请求日志（`llm_requests.jsonl`）中保留 `tools` 数量，便于对比轻量/全量模式。
- 在轮次日志中记录：
  - `light_tools_start=True`；
  - 是否发生升级、升级发生在第几轮模型调用；
  - 本轮实际绑定工具数量。
- 可选：`agent.tool_mode.escalated` 事件写入现有事件流（如不需要可不加，避免扩大改动面）。

### 6.7 兼容性

- 旧 checkpoint 状态中若没有 `light_tools` 字段，中间件用 `bool(state.get("light_tools", False))`，默认全量工具。
- 调度、主动消息、rerun 等 `new_state` 调用不传 `light_tools`，默认 `False`，行为与现在一致。
- 会话历史中可能包含此前全量工具的 `tool_calls` 与 `ToolMessage`；轻量模式请求的 `tools` 只声明核心工具，需在实机验证 DeepSeek/智谱网关对「历史含未声明工具调用」的兼容性。若网关报错或模型频繁误调，需在构造模型请求时评估历史裁剪策略（另立任务）。

### 6.8 边界与失败处理

- 模型在轻量模式尝试调用未声明的业务工具：由于请求 tools 中没有该工具，理论上模型应调用 `escalate_to_full`；若仍出现未知 tool call，需记录日志并验证 tools 节点行为，必要时把未知调用转成升级提示（不在 prompt 层做硬约束）。
- RAG 失败继续沿用现有 best-effort 行为，不影响轮次主流程。
- 模型调用 `escalate_to_full` 后直接输出文本结束：属于模型选择，本轮正常结束；下一轮重新从轻量模式开始。
- 升级调用本身失败（工具执行异常）：返回错误 ToolMessage，本轮按现有工具错误处理，不影响后续轮次。

---

## 7. 实施待办清单

> 状态标记：⬜ 未开始 ｜ 🔄 进行中 ｜ ✅ 已完成

### P0 代码改造

- [ ] ⬜ **T1 状态字段**：`state.py` 新增 `light_tools: bool = False`，`new_state` 增加参数；删除 `fast_reply`。
- [ ] ⬜ **T2 升级工具**：新增 `tools/escalate.py::escalate_to_full`，在 `tools/__init__.py` 注册并导出 `CORE_TOOL_NAMES` / `ESCALATE_TOOL_NAME`。
- [ ] ⬜ **T3 工具过滤中间件**：`middleware.py` 新增按 `light_tools` 过滤 `request.tools` 的 `wrap_model_call`；在 `after_model` 检测 `escalate_to_full` 并写入 `{"light_tools": False}`。
- [ ] ⬜ **T4 Prompt 与 RAG**：`context.py` 删除 `fast_reply` 短路与日志；轻量模式追加说明（动态列出核心工具）；确认时间锚点仍在末尾。
- [ ] ⬜ **T5 QQ 链路清理**：`qq.py` 删除 `fast_reply_detect` 及所有字数/词表常量、`_fast_pending`、`fast` 参数传递；`_run_agent` 统一传 `light_tools=True`。
- [ ] ⬜ **T6 中间件接线**：确认 `GAToolModeMiddleware` 已加入 `build_graph` 的 middleware 列表，顺序与 `GAPromptMiddleware` / `GATurnLogicMiddleware` 正确配合。

### P1 测试

- [ ] ⬜ **T7 状态与构造测试**：`new_state` 默认 `light_tools=False`；传 `light_tools=True` 正确落库。
- [ ] ⬜ **T8 工具过滤单测**：轻量模式仅见核心工具 + `escalate_to_full`；全量模式不见 `escalate_to_full`、见全部业务工具。
- [ ] ⬜ **T9 升级流程测试**：模拟模型先调用 `escalate_to_full`，断言状态变为 `light_tools=False`、同一轮下一次模型调用收到全量工具、最终回复正常，且用户消息不重复。
- [ ] ⬜ **T10 RAG 测试**：轻量模式同样触发 `recall_context`；删除/改写原 `test_fast_reply_skips_vector_recall`。
- [ ] ⬜ **T11 QQ 测试更新**：删除 `fast_reply_detect` 相关参数化测试；burst 合并测试去掉 `fast` 参数；端到端测试覆盖「在干嘛」「现在几点」「开工」三类。
- [ ] ⬜ **T12 非 QQ 回归**：调度/主动消息/rerun 构造的状态默认 `light_tools=False`，模型请求带全量工具。

### P2 文档与上线

- [ ] ⬜ **T13 文档同步**：更新 `docs/langTrack-tech.md`（快速轮章节、状态字段、工具过滤/升级链路）、`docs/architecture-flow.mmd` 相关节点。
- [ ] ⬜ **T14 静态检查**：`ruff check` 修改文件；`pytest` 跑 `test_qq.py`、`test_context.py`、`test_middleware.py`、`test_companion_events.py` 及相关工具测试。
- [ ] ⬜ **T15 实机验证**：
  - 「在干嘛」→ 轻量模式直接回复，无升级，`llm_requests.jsonl` 中 tools 数明显小于全量；
  - 「现在几点」→ 轻量模式调用 `get_time` 正常回复；
  - 「开工」/「帮我改下某文件」→ 调用 `escalate_to_full`，同一轮切全量工具并完成任务；
  - 检查聊天记录无 DSML 残留、历史无重复用户消息；
  - 检查非 QQ 定时任务行为未变。
- [ ] ⬜ **T16 重启生效**：通过 dev-console `/api/restart` 重启 gacore，确认 pid 变化、日志出现新版本启动记录、心跳正常。
- [ ] ⬜ **T17 回滚预案**：保留本次改动前的 DB 备份（`data/backup/20261229-dsml-clean/`）；若升级链路异常，可回退到「全量工具 + 无 fast 模式」基线。

---

## 8. 验收标准

1. QQ 任意消息不再出现 `<｜｜DSML｜｜ ...>` 原始标记。
2. 闲聊轮请求中模型可见工具数 = 核心工具数 + 1（`escalate_to_full`），且 RAG 召回正常执行。
3. 任务轮（含「开工」这类依赖上下文的短指令）能够通过升级在同一轮完成，不需要用户重发。
4. 用户消息在会话历史中只出现一次；升级不产生重复轮次、不产生空回复。
5. 调度、主动消息、rerun 等非 QQ 链路仍默认全量工具，行为无回归。
6. 相关单测、回归测试、ruff 全部通过；实机验证记录齐全。

---

## 9. 风险与后续

| 风险/后续 | 说明 | 处理 |
|---|---|---|
| 任务轮多一次升级模型调用 | 每条任务消息先走轻量模式，模型需先调 `escalate_to_full`，增加一次模型往返延迟 | 后续可加前置小模型上下文路由，让明显任务直接进全量模式；本期不做 |
| 历史含全量工具调用 + 轻量 tools 声明 | 部分 OpenAI 兼容网关可能对历史中未声明的工具调用敏感 | 实机验证；如遇报错再评估历史裁剪或兼容处理 |
| 核心工具集是否够用 | 闲聊轮若频繁需要记忆工具之外的能力，会频繁升级，失去快速轮意义 | 上线后观察升级率与工具调用分布，再调整 `CORE_TOOL_NAMES` |
| 模型在轻量模式输出未知工具调用 | 依赖模型遵守工具列表并调用 `escalate_to_full` | 记录日志并验证 tools 节点行为；必要时在中间件把未知调用转成升级 |
| RAG 双表重复 encode | `recall_context` 内两张表各自编码一次 query | 可作为后续小优化合并为一次 encode |
