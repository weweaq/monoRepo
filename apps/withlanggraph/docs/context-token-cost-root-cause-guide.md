# gacore 上下文 Token 成本根因分析与治理指南

- 分析日期：2026-12-31
- 修订：2026-12-31 续讨论补充「缓存分层（轮内/跨轮）」「裁剪与缓存冲突」「优先级修订」「补充优化项」
- 分析对象：`apps/withlanggraph` 交互聊天链路（QQ / 群聊 / 主动任务共用核心 graph）
- 数据来源：`logs/2026-12-31/llm_requests.jsonl`（截至 12:23 的 119 次 DeepSeek 调用）、`logs/2026-12-31/app.jsonl`、`memory/qq_chat_log.jsonl`、`data/qq_user_threads.json`、`data/gacore_chat.db`
- 状态：**分析结论，未改动运行代码**；本文作为后续修复与验收的指导文档

---

## 0. 结论摘要

2026-12-31 上午 DeepSeek 账单约 ¥12.09，本地日志对应 119 次调用、**6,698,398 input tokens / 42,594 output tokens**，其中 **cache_read 仅 787,072 tokens（11.75%）**。费用几乎全部来自反复发送的超长输入上下文，而不是输出长文。

根因不是单点，而是 **五个问题叠加（另有一个治理缺口 R6）**：

| 级别 | 根因 | 直接后果 |
|---|---|---|
| P0 | 历史滑动窗口裁剪没有接入 `GAPromptMiddleware` | 183 条消息、17.8 万字符工具结果每轮全量重发 |
| P0 | 群聊 thread 按 `user_id` 建，私聊和群聊共用同一 thread | 私聊 + 群聊历史混在一起，`/new` 还清不掉群聊对应的 owner thread |
| P0 | 每次工具调用都重建动态 system prompt（时间戳、RAG 召回抖动） | 前缀缓存几乎全失效，约 88% 输入按 cache miss 计费 |
| P1 | 工具结果无预算，且 34 个工具全部常驻 | `code_run`、`bili_history`、`health_summary` 等大结果永久留在历史里 |
| P1 | 单轮最多 40 次模型调用，防循环提示阈值 100 永远触发不到 | 一次提问可连续触发 19～31 次工具循环 |
| P1/P2 | 会话存储与成本治理缺口（checkpoint 膨胀、无轮次级预算/告警） | `gacore_chat.db` 约 288MB；异常时不能自动降级或阻断 |

核心量化事实：**峰值单次请求 106,701 input tokens，其中 tool 消息 177,851 字符，占全部消息字符的 84.4%；用户真实输入仅 1,045 字符（0.5%）。**

### 0.1 续讨论修订：缓存未命中是第一优先级

固定 token 量的前提下，按 DeepSeek 官方价格（`deepseek-flash` / V4.1-Flash-1214，高峰时段：缓存命中输入 0.04 元/百万 tokens、未命中输入 2 元/百万 tokens、输出 8 元/百万 tokens；空闲时段减半）计算，**命中价约为未命中的 1/50，而不是此前口算的 1/10**。以今天的 6,698,398 input tokens / 42,594 output tokens（其中 787,072 命中、5,910,948 未命中）估算：

| 缓存命中率（token 量不变） | 估算输入+输出成本 | 相对当前 |
|---|---:|---:|
| 当前 11.75% | 约 ¥12.2（账单 ¥12.09） | — |
| 80% | 约 ¥3.23 | 约 -73% |
| 90% | 约 ¥1.92 | 约 -84% |
| 95% | 约 ¥1.27 | 约 -90% |
| 100%（理论极限） | 约 ¥0.61 | 约 -95% |

> 该价格来自 DeepSeek API Docs「模型 & 价格」（2026-12-31 查询）：<https://api-docs.deepseek.com/zh-cn/quick_start/pricing.md>；上下文缓存规则见 <https://api-docs.deepseek.com/zh-cn/guides/kv_cache/>。缓存未命中在当前成本中占绝对主导，命中率每提升一点收益都远大于此前按 10 倍价差估算的结果。

因此：

1. **缓存命中是最大的单价杠杆，优先修 R3**（同一用户轮内冻结 prompt、稳定前缀、动态后置）。
2. **但不能只修缓存**：即使全部命中，10 万 tokens 的长上下文仍有延迟、限流、上下文窗口和缓存失效风险，且缓存 token 依然收费；R1/R4 的裁剪与工具预算负责降低「量」。
3. **缓存与裁剪必须联合设计**：从消息列表头部删除旧轮次会改变前缀，导致历史段缓存失效；不能一边从头部滑动裁剪、一边假设历史段还能命中缓存。详见 R3 的「缓存分层」。
4. 本轮修订后的优先级：**R3 缓存稳定性 → R1 裁剪（按缓存友好布局）+ R4 工具预算 → R2 thread 隔离 → 循环上限/checkpoint/成本观测**。

---

## 1. 现象与证据

### 1.1 当日总账（日志快照）

| 指标 | 数值 |
|---|---:|
| 模型调用次数 | 119 |
| 输入 tokens | 6,698,398 |
| 输出 tokens | 42,594 |
| cache_read tokens | 787,072 |
| 缓存命中率 | 11.75% |
| 平均单次输入 | 约 56,289 tokens |
| 峰值单次输入 | 106,701 tokens |

按账单反推，成本几乎全部来自未缓存输入（约 591 万 token 按 cache miss 计费），输出 token 占比不到 1%。

### 1.2 关键请求构成

首次对话请求（09:22:52）：

| 项目 | 字符数 |
|---|---:|
| system prompt | 23,969 |
| 34 个 tool schema JSON | 18,873 |
| 用户消息 | 74 |
| input tokens | 21,860 |

> 即使只有 1 条用户消息，系统提示 + 34 个工具定义也已经接近 2.2 万 input tokens。首条 system 较大是因为跨日 rollover 一次性注入；后续调用 system 约 8k～9k 字符，加上工具 schema 约 1.9 万字符，固定基线仍在约 2.8 万字符量级（约 1.2 万～1.5 万 tokens）。

峰值请求（11:24:55，session `89cc26a8`）：

| 项目 | 字符数 | 说明 |
|---|---:|---|
| system | 9,154 | 含日报/事实卡/RAG/时间锚点等动态注入 |
| 34 个 tool schema JSON | 19,209 | 每轮固定发送 |
| human（全部历史用户消息） | 1,045 | 占比 0.5% |
| ai（全部历史 AI 回复） | 3,361 | 占比 1.6% |
| tool（历史工具结果） | 177,851 | **占比 84.4%** |
| 消息总数 | 183 条 | 其中 76 次 tool call |
| input tokens | 106,701 | cache_read 只有 5,376 |

### 1.3 时间线与会话拆解

| 时间段 | 会话 | 调用数 | input tokens | 占比 | 主要现象 |
|---|---|---:|---:|---:|---|
| 00:10～09:34 | `06fb0a78` | 45 | 1,683,403 | 25.1% | 09:22 私聊提问后连续工具循环，2→80 条消息，2.2万→4.97万 tokens |
| 10:32～11:05 | `10662a53` | 61 | 3,997,206 | 59.7% | 群聊继续叠加同一 thread；10:44 一次查询连续 12 轮、11:03 一次查询连续 19 轮，最终 169 条消息 / 10.36万 tokens |
| 11:15～12:23 | `89cc26a8` | 12 | 969,881 | 14.5% | 重启后恢复历史：另一成员群聊 thread 46→50 条；owner 混合 thread 169→185 条，峰值 183 条消息 / 10.67万 tokens（含 11:23/12:23 两次 2 消息候选生成调用） |
| 10:00 | `cf9a0fbd` | 1 | 47,908 | 0.7% | 单次后台/任务调用 |

关键观察：

1. **进程重启不清空上下文**：11:12 重启 gacore 后，owner 混合 thread 从 169 条继续到 171→185 条，另一名成员的群聊 thread 从 46 条继续到 48→50 条；说明 LangGraph checkpoint 中的历史每次都被完整恢复并继续增长。
2. **同一条 thread 同时承接私聊和群聊**：session `10662a53` 的请求中同时出现 09:22 私聊「想问你–1/2」、09:28 群聊「我家1704的电费多少」、10:30 群聊「看看昨天电费」以及后续大量工具结果。
3. **`gacore_chat.db` 已增长到约 288 MB**（11:27 快照），是历史 checkpoint 长期累积的旁证；虽然 DB 大小本身不直接计费，但说明上下文没有回收机制。
4. **峰值请求的 token 增长几乎全部发生在工具调用阶段**：10:32 第一轮约 4.9 万，11:03 后每轮工具调用把 input 推到 7.3万→9.5万→10.36万；11:24 又推到 10.67万。

### 1.4 工具结果体量排行（当日去重后的 100 次工具结果）

| 工具 | 调用数 | 结果总字符数 | 备注 |
|---|---:|---:|---|
| `code_run` | 58 | 119,342 | 单次输出上限 20,000 字符/流，全部原样留在历史 |
| `bili_history` | 4 | 74,326 | 单次约 1.2万～2.4万字符；工具允许 `limit<=100` |
| `langTrack_stats` | 2 | 36,794 | 单次约 1.8万字符 |
| `health_summary` | 1 | 18,085 | 返回完整健康数据多个区块 |
| `electricity_summary` | 2 | 12,796 | 返回月度/缴费/日历史等明细数组 |
| `read_daily` | 6 | 8,866 | 日报文本原文 |
| `web_scan` | 2 | 5,567 | |
| 其他 | 25 | 约 11,386 | `search_daily` / `browser_history` / `file_read` / `qq_push` 等 |

这些结果只要落入 `state.messages`，后续每次模型调用都会再次发送；当前链路没有任何单条结果截断或旧轮次淘汰。

---

## 2. 根因分析

### R1（P0）滑动窗口裁剪没有接入 middleware，实际走的是全量历史

#### 代码事实

- 历史实现仍在 [context.py](../src/gacore/context.py)：
  - `_KEEP_ROUNDS = 6`、`trim_messages()`：按 `HumanMessage` 为轮次边界，只保留最近 6 轮（含配对 AI/Tool 消息）。
  - `fold_history()` + `build_turn_prompt()`：旧轮次折叠成摘要放进 system prompt，消息列表只保留裁剪后的窗口。
- 但在线运行路径已经改为 `create_agent` + middleware（[graph.py](../src/gacore/graph.py) `_build_core_agent()`），实际执行的是 [middleware.py](../src/gacore/middleware.py) 的 `GAPromptMiddleware._inject_prompt()`：

```python
state = request.state
prompt = build_system_prompt(state, self.cfg)
return request.override(system_message=SystemMessage(content=prompt))
```

- 该方法没有调用 `trim_messages()`，也没有调用 `fold_history()`；`create_agent` 默认把 `state.messages` 全量交给模型。
- [ARCHITECTURE.md](../ARCHITECTURE.md) 的「delta → full-history 迁移」甚至明确写了：全量重发历史会带来更高 token 成本，当时把它当作学习项目的取舍。
- [ROADMAP.md](./ROADMAP.md) 却又把「上下文滑动窗口只投最近 6 轮」标记为已完成，对应的测试 `tests/test_context.py` 仍然只测试 `build_turn_prompt()`；生产路径 `GAPromptMiddleware` 没有对应断言，所以测试全绿但实际失效。

#### 后果

- 183 条消息、17.8 万字符工具结果全部进入每次请求。
- 工具调用循环中每多一轮，后续每一轮都要重发前面所有工具结果，形成 `O(n²)` 的 token 放大。
- 用户消息只有 1,045 字符，却被当作 10.67 万 tokens 请求的一部分反复计费。

#### 修复要点

1. 在 `GAPromptMiddleware._inject_prompt()` 中同时 override `messages`：
   ```python
   window = trim_messages(request.messages)
   dropped = request.messages[: len(request.messages) - len(window)]
   prompt = build_system_prompt(state, self.cfg)
   if dropped:
       folded = stamp_history_lines(fold_history(dropped))
       prompt += f"\n\n{EARLIER_HEADER}\n" + "\n".join(folded)
   return request.override(
       system_message=SystemMessage(content=prompt),
       messages=window,
   )
   ```
   `ModelRequest.override` 已确认支持 `messages` 与 `system_message` 字段。
2. 只裁剪**送给模型的消息**，不要删除 checkpoint（保留可恢复性）；折叠摘要仅覆盖被裁掉的旧轮次，严禁对窗口内消息再折叠一次，避免重复表达。
3. `trim_messages()` 从最近的 `HumanMessage` 边界开始截取，天然保留一轮内所有 AI/Tool 配对；补充回归测试断言：无孤儿 `ToolMessage`、最近一次 `HumanMessage` 必在、当前进行中的工具循环不被截断。
4. 注意：工具窗口只按「用户轮次」裁剪还不够。单轮内 19 次工具调用仍会让当前窗口膨胀到 10 万 tokens；必须同时配合 R4 的工具结果预算和循环上限。

---

### R2（P0）群聊 thread 复用个人 thread，私聊和群聊历史串线

#### 代码事实

- [qq.py](../src/gacore/frontends/qq.py) 中 thread 与 chat 标识的用法不一致：

  1. 消息入口：
     ```python
     chat_id = group_openid if is_group else user_id
     user_id = member_openid if is_group else user_openid
     ```
  2. 执行 agent 时：
     ```python
     thread_id = self._thread_for(user_id)       # 群聊也用发送者 member_openid
     ```
  3. `_thread_for()` 用 `user_id` 作为 `_user_threads` 的 key；持久化文件 `data/qq_user_threads.json` 只有两个成员的 user openid，没有群 openid：
     ```json
     {
       "5270431C...": "qq-5270431C...-ba440be5",
       "6EC47C75...": "qq-6EC47C75...-186637de"
     }
     ```
  4. 私聊和群聊的 resume 查找、`/new` 清理却使用 `chat_id`：
     - 入口 resume：`thread_id = _user_threads.get(chat_id)`
     - `/new`：`old_thread = _user_threads.pop(chat_id, None)`
     - 群聊时 `chat_id = group_openid`，与 `_thread_for(user_id)` 写入的 key 不一致。

#### 后果

1. **owner 的私聊 thread 和群聊 thread 是同一个**：私聊上下文、私聊工具结果会直接进入群聊模型请求，既推高 token，也有隐私串线风险（模型可能在群里引用私聊内容）。
2. **群聊中的其他成员各自拥有不同 thread**：当前不是「一个群一个上下文」，而是「每个成员在群里说话都走自己的单人上下文」，群成员之间互相看不到前文。
3. **`/new` 在群里无法清掉 owner 的 thread**：因为 pop 的是 `group_openid`，实际存的是 `user_id`。
4. **群聊消息不会触发跨日 rollover**：`memory_owner = legacy_memory_allowed(..., is_group=True)` 恒为 False，于是 `_maybe_rollover(user_id)` 不执行；owner 在群里发言会继续无限沿用旧的私人 thread。
5. 日志正是上述问题的直接证据：同一条客服线程同时有 09:22 私聊、09:28 群聊和 10:30 群聊消息，消息数从 2 持续涨到 185，跨进程重启仍从 checkpoint 恢复。

#### 修复要点

1. 统一 thread key 生成函数，例如：
   - 私聊：`f"user:{user_id}"`
   - 群聊：`f"group:{chat_id}"`（`chat_id` 即 `group_openid`；产品上决定群聊共享一个群上下文，推荐）
   - 若产品希望群内按成员隔离，也必须使用 `f"group:{chat_id}:member:{user_id}"`，**绝不能等于私聊 key**。
2. 所有访问点统一走同一 helper：
   - `_run_agent()` 新建/获取 thread
   - 入口 resume 的 `_user_threads.get(...)`
   - `/new` 清理
   - `_resume_agent()` / 图片批处理路径中的 `_thread_for(...)`
   - 持久化 `qq_user_threads.json` 的读写与迁移
3. 迁移策略：
   - 旧文件里裸 `user_id` key 迁移为 `user:{user_id}`；
   - 群聊不要复用已有混合历史，首次使用新建 `group:{group_openid}` thread；
   - 旧 thread/checkpoint 保留，不批量删除；需要干净私聊可以在私聊发 `/new`。
4. 跨日 rollover 保持「仅 owner C2C」语义，不要自动把私人日报注入群聊；群聊如需要跨日摘要，走独立、可审计的群上下文策略。

---

### R3（P0）每次工具调用都重建动态 system prompt，前缀缓存几乎全失效

#### 代码事实

`GAPromptMiddleware.wrap_model_call()` 在 **每一次模型调用** 都执行 `build_system_prompt(state, cfg)`，而一次用户消息可能对应 12～31 次工具调用。`build_system_prompt()` 内部包含多个动态块：

1. **带秒时间戳**（[context.py](../src/gacore/context.py) 末尾）：
   ```python
   _now_str = _now_dt.strftime("%Y-%m-%d %H:%M:%S")
   prompt += f"\n\n【当前真实时间】{_now_str} ..."
   ```
   日志对比（第 46→47 次相邻调用）：
   - system 长度同为 8,737 字符；
   - 从第 8,449 字符开始不同；
   - 差异为 `10:32:11` → `10:32:12`。
   因为 system 是请求最前面的消息，时间戳一变，后面整段历史都不满足前缀缓存条件。
2. **RAG 召回每次重新执行且结果不稳定**（`_rag_recall_block(state)`）：
   - 每次模型调用都按最近一条用户消息查向量库，召回 `[长期画像·语义]` 和 `[某天发生·情景]`；
   - 日志中第 47→48 次在字符 6,952 处召回条目从 2026-09-07 变成 2026-10-03；第 49→50 次又从 2026-10-03 变成 2026-08-20；
   - 同样的用户消息，工具循环中每次召回结果/顺序可能变化，system prompt 再次不稳定。
3. 还有 `fact_card.build()` + `write_fact_card_detail()`（每次调用重建并落盘）、日报摘要、companion mood/state 等注入，都会参与 system 前缀。

#### 后果

- 日志显示 cache_read 长期只有 4,096～5,376 tokens，正好约等于时间戳之前那一段 system 前缀；system 之后的历史消息和工具结果全部按 cache miss 计费。
- 全天 6,698,398 input tokens，只有 787,072 命中缓存，命中率 11.75%。
- 另外：`_with_message_timestamp(text)` 已经在每条用户消息前注入 `[本条消息真实时间 ...]` 作为权威时钟，system 中再放每秒变化的时间锚点属于重复且破坏缓存的设计。

#### 官方机制确认（DeepSeek 上下文硬盘缓存）

DeepSeek 官方文档确认这是业界通用的 prompt / context caching 做法，并非自创：

1. 上下文硬盘缓存默认开启；后续请求只要与之前请求在**前缀上完整匹配到已落盘的缓存前缀单元**，重复部分就按缓存命中计费。
2. 缓存前缀单元会在这些位置产生：每次请求的**用户输入结束位置**、**模型输出结束位置**、系统检测到的**公共前缀**、以及长上下文中间按固定 token 间隔落盘的位置。
3. 官方「例一：多轮对话」正是跨轮缓存的依据：第一轮 `system + user1`，第二轮追加 `assistant1 + user2`，只要第一轮前缀完整不变，第二轮即可命中第一轮的缓存前缀单元。
4. 工具调用循环同理：模型输出（tool_call）结束位置会形成缓存前缀单元，下一轮请求若保留同样的 system / 历史 / 上一条 tool_call，再追加 tool result，就能命中前面的部分；一旦 system 顶部的时间戳或 RAG 变化，前缀单元不再匹配，后续全部按未命中计费。
5. 官方说明缓存是尽力而为、缓存构建耗时秒级、闲置后自动清理（几小时到几天）；同时提供 `prompt_cache_hit_tokens` / `prompt_cache_miss_tokens` 指标。因此修复重点是让前缀保持稳定可匹配，并用实测命中率验证，而不是假设 100% 命中。

行业对照（2026-12-31 官方文档）：

- **OpenAI**：prompt caching 默认开启，复用「提示开头不变的 tokens」；文档明确「Cache reuse requires the entire rendered prefix to match」，即前缀中任何改动之后的缓存条目都不能匹配；静态共享内容放开头、可变内容放后面是官方建议用法，缓存折扣最高可到 95%。
- **Anthropic**：按 `tools → system → messages` 的顺序构造缓存前缀，可用 `cache_control` 设在静态块末尾；官方专门提醒把 `cache_control` 放在保持不变的最后一个块，如果把时间戳/每次请求不同的内容放进断点块，前缀 hash 永远对不上，每轮都会只写不读。默认 5 分钟 TTL，可扩展 1 小时；写入缓存比普通输入更贵（5m 写 1.25x、1h 写 2x），所以不是「写越多越好」，而是尽量命中已写前缀。

结论：**「前缀完全匹配才命中 + 动态内容放尾部 + 同一轮冻结 prompt」是业界标准做法**；我们的问题在于把每秒变化的时间戳和每次抖动的 RAG 放进了 prompt 最前面的 system，导致缓存系统性失效。

#### 缓存分层：轮内缓存 vs 跨轮缓存

这里把一个用户消息及其触发的所有工具调用称为一个「用户轮」。

- **轮内缓存（第一阶段，必须优先）**
  - 同一用户轮内第 2、3、… 次模型调用，会把基础 system、工具定义、历史消息、本轮用户消息和此前的工具调用结果作为前缀。
  - 只要本轮动态上下文冻结，前面的内容字节不变，新增的只有上一条 AI tool_call 和 Tool result；其余前缀可以命中缓存。
  - 今天日志里的大量调用正是这种形态：09:22 一轮连续 31 次、10:44 一轮连续 12 次、11:03 一轮连续 19 次。轮内缓存是最大、最直接的降本来源。
- **跨轮缓存（第二阶段）**
  - 用户发出下一条消息时，新请求会携带上一轮留下的 system、工具定义和历史消息；如果这些前缀与上一轮最后一次请求相同，则新用户轮的**第一次**模型调用也能命中缓存，只有新追加的用户消息等少数 token 按 miss 计费。
  - 没有跨轮缓存时，每条新用户消息的首个请求都会把携带的几万 token 历史重新按 miss 计费；在保留 6 轮窗口、连续多轮对话的场景下尤其明显。
  - 跨轮缓存依赖「稳定前缀 + append-only / 受控压缩」，不是免费开启的；如果从消息列表头部 `trim` 删除旧轮次，消息前缀在第一个 message 处就变了，后面的历史都无法再命中，最多只剩 system + tools 的稳定前缀能命中。
- **为什么轮内缓存优先、跨轮缓存第二阶段**
  - 轮内缓存只需要把动态 prompt 按轮冻结、移除每调用秒级时间戳、RAG 每轮只算一次，改动小、收益覆盖大部分调用。
  - 跨轮缓存涉及历史窗口策略与压缩时机；可以先做「静态 system + tools 稳定前缀」拿到部分跨轮收益，再评估是否需要 append-only 历史 + 尾部动态块 + 显式压缩点。
- **缓存友好布局**

```text
[稳定前缀：静态 system + 角色卡 + 工具定义（跨轮字节不变）]
[历史消息区：窗口裁剪或受控压缩后的历史消息]
[本轮动态上下文：时间 / RAG / 日报 / 事实卡（按轮冻结，放到尾部）]
[本轮用户消息 + 工具调用循环（append-only 追加）]
```

  注意：若从历史区头部删除消息，历史段前缀会失效一次；执行压缩/裁剪的时机应显式设计并接受这次缓存重建，不能「一边从头裁剪，一边期待历史段继续命中」。

#### 修复要点

1. **动态上下文按「用户轮」冻结，而不是按「模型调用」重建**：
   - 以最近一条 `HumanMessage` 的 id/内容 + thread 作为 turn key，在进程内缓存本次轮次的动态块（RAG、日报摘要、事实卡、mood、时间等）；
   - 同一轮内的多次工具调用复用同一字符串；用户发下一条消息才失效重建；
   - 重启后首次重建可接受。
2. **静态前缀与动态块分离**：
   - 静态基础 system、角色卡和工具定义保持字节稳定；动态背景放到历史消息之后或独立尾部消息；
   - 最小改动方案（先止血）：至少保证同一用户轮内 system 完全不变，移除每秒变化的 system 时间戳（保留用户消息时间 + `get_time` 工具即可）；
   - 周期提示（`periodic_hints` 依赖 `current_turn`）不要为了刷新提示而破坏 system 缓存：把提示作为尾部的临时消息 / 在循环控制层处理，基础 system 保持冻结。
3. **RAG 召回每轮只执行一次**：在用户轮开始时召回，按固定查询、固定排序（`ORDER BY dist, chunk_key` 之类确定性次序）写入本轮提示缓存；不要在每个工具调用里重新查 embedding/向量库，也不要把召回结果抖动带进前缀。
4. **缓存命中观测要区分轮内/跨轮**：
   - 日志已含 `input_token_details.cache_read`，除了看全天命中率，还要看「同一轮内第 2 次及以后调用」的 `cache_read` 是否随前一次请求的 token 量增长；
   - 另看「新用户轮首调用」是否命中稳定 system+tools 前缀（若实现跨轮布局，再观察历史段是否命中）。

---

### R4（P1）工具结果没有上下文预算、工具面过宽、循环上限过松

#### 4.1 工具结果无预算

- `code_run`：[tools/code_run.py](../src/gacore/tools/code_run.py) 中 `_MAX_OUTPUT_CHARS = 20000`，`stdout`/`stderr` 各自最多 20k 字符；当日 58 次调用产生 119,342 字符结果，且全部进入 checkpoint。
- `bili_history`：[tools/bili_history.py](../src/gacore/tools/bili_history.py) 允许 `limit` 1～100，返回完整 entry 列表；当日 4 次共 74,326 字符。
- `health_summary`（18,085 字符）、`electricity_summary`（12,796 字符）、`langTrack_stats`（36,794 字符）返回大量明细数组/周历史；模型一次拉全，后续每轮重发。
- 没有任何机制在 ToolMessage 进入模型前做二次裁剪；即使是旧轮次的工具输出，也会由 R1 缺失继续留在窗口内。

#### 工具体量建议

| 工具 | 现状问题 | 建议 |
|---|---|---|
| `code_run` | 20k 字符/流上限；模型把它当通用读文件/探索工具 | 合并 stdout+stderr 硬上限 3k～5k 字符；超限写文件并返回路径/尾部；限制 `code_run` 仅用于必要计算/执行，读代码优先 `file_read` |
| `bili_history` | 一次最多 100 条、单次 2.4 万字符 | 默认返回 top N 摘要（如 10 条）+ 汇总统计；完整列表按需分页/落盘；上限不超过 30 条 |
| `health_summary` | 一次返回全量多区块 | 默认 compact 摘要；详细活动/睡眠/心率按日或按类型下钻 |
| `electricity_summary` | 返回月度、缴费、日历史全数组 | 默认返回最新/本月/近 7 天摘要；历史明细单独按需取 |
| `langTrack_stats` | 单次 1.8 万字符 | 返回紧凑统计卡；按 track/日期下钻 |
| `read_daily` | 原文整篇进入历史 | 按日期检索/摘要，限制单次字符 |

通用保护：

- 在 middleware 发送模型前，对所有 `ToolMessage` 内容做统一硬上限（例如 4,000 字符，保留头尾 + 截断标记 + 原始 artifact 路径）；或由各工具自行返回摘要 + `artifact_path`。
- 完整结果落盘到 `logs/tool_results/` 或已有日志目录，模型需要细节时再读指定片段，避免原始数据永久占据上下文。
- **预算应以 token 计量，而不只是字符数**：字符上限是工具侧的低成本保护；middleware 侧需按模型 tokenizer/估算器统计本轮上下文 token，超预算时按优先级裁剪（先旧工具结果 → 再低优先级明细 → 保留最新用户消息、当前轮工具配对和稳定前缀）。

#### 4.2 34 个工具常驻、schema 固定占约 1.9 万字符

- [tools/__init__.py](../src/gacore/tools/__init__.py) 的 `TOOL_NAMES` 共 34 个工具，每次请求绑定完整列表；`ModelRequest.override` 支持 `tools` 字段，可以按场景裁剪。
- `qq.py` 的 `fast_reply` 注释也明确写了「Tools stay bound on every turn」，即闲聊短句也带全部工具。
- 建议：
  - 群聊 / `guest` 场景使用白名单工具集（至少移除 `code_run`、`file_write`、`file_patch`、`web_execute_js`、`send_email` 等高风险/高输出工具；视需要保留电费/健康/查询类）；
  - 闲聊 `fast_reply` 绑定轻量工具集；
  - 完整工具集只给 owner 私聊的复杂任务；
  - 也可用 `request.override(tools=...)` 在 middleware 层按 `state.memory_scope` / `state.fast_reply` / 后续增加的 `channel` 字段动态选择。

#### 4.3 单轮调用上限与防循环提示脱节

- `config.py` 默认 `DEFAULT_MAX_TURNS=40`；`.env` 也配置为 `DEFAULT_MAX_TURNS=40`。
- `GATurnLogicMiddleware.before_model()` 按 `current_turn > max_turns` 终止；`current_turn` 是**模型调用次数**，不是用户轮次，所以一次用户消息最多可触发 40 次模型调用。
- `context.py::periodic_hints()` 只有在 `turn > 100` 才加 `_ANTI_LOOP_HINT`，而 `max_turns=40` 根本到不了 100，防循环提示永远不会出现。
- 当日真实出现了 12 轮、19 轮工具循环（10:44、11:03），单轮 10 万 token 就是循环叠加出来的。

建议：

1. 给聊天链路设置**单轮工具轮次软上限/硬上限**（例如 8～12 轮；到 6 轮注入强提示要求收束，到硬上限强制输出中文总结并停止）。
2. 修复 `periodic_hints()` 阈值（如从第 6/10 轮开始提示），不要在 100 轮才提示。
3. 增加重复工具调用检测：同一工具 + 相同参数在短窗口内重复调用时拦截并提示模型换策略。
4. `ask_user` / 长任务场景可保留较高上限，但要和普通闲聊分开配置。

---

### R5（P2）可观测性与文档漂移

1. **文档/测试与运行时不一致**：
   - `context.py` 中 `build_turn_prompt()` 仍保留并继续被 `tests/test_context.py` 测试；
   - middleware 测试只断言 system prompt 与单条消息，缺少「多轮历史请求实际发给 LLM 的 messages 数量/字符上限」断言；
   - `ROADMAP.md` 已标记滑动窗口完成，`ARCHITECTURE.md` 又写着全量历史重发是取舍，两者冲突。
2. **缺少按轮次成本汇总**：
   - `llm_requests.jsonl` 记录了请求消息和 token usage，可以离线分析，但没有实时聚合到每用户轮次/每线程的指标，异常时不能第一时间发现；
   - 建议新增按用户轮次统计日志（`turn_id`、model_calls、tool_calls、input/output/cache tokens、peak_message_chars、tool_top_sizes），或定期从 `llm_requests.jsonl` 生成日报/告警。
3. **没有阈值保护**：
   - 单次 input > 30k tokens、单用户轮次 model calls > 10、单日花费 > 阈值时应有 warning/告警或自动降级（切断长上下文/禁用重型工具）。

---

### R6（P1/P2）会话存储与成本治理缺口

1. **checkpoint 膨胀与清理**
   - `data/gacore_chat.db` 已达约 288MB；`request.override(messages=...)` 只裁剪发给模型的消息，不会缩小 checkpoint。
   - 进程重启后仍会从 checkpoint 恢复同一 thread；若没有清理/归档，旧线程会持续变大。
   - 建议：配合 R2 修正 thread key 后，提供按 thread 的 `/new` 清理、旧 thread 归档/保留策略（TTL 或大小阈值）、后台压缩/归档任务；群聊若采用共享群 thread，要同时设计并发锁与静默取消语义，避免多人同时触发同一 thread 状态竞争。
2. **成本观测与预算护栏**
   - 目前只有 `llm_requests.jsonl` 事后分析；应在用户轮级别聚合 `model_calls`、`tool_calls`、`input/output/cache tokens`、峰值消息字符数/工具体积，并记录轮内/跨轮命中情况。
   - 设置告警与自动降级阈值（例如单轮调用次数、单次 input token、单日估算费用）；Phoenix 已接入可用于查看 trace 和输入输出，它负责可观测性，不能替代运行时预算拦截。
3. **任务路由（按需评估）**
   - 闲聊、群聊、后台 proactive、日报生成、KG 抽取可以有不同的模型/上下文/工具预算策略；至少先把群聊与 `fast_reply` 的限制做实，再评估是否为后台任务单独配置更便宜的模型或独立开关。

---

## 3. 推荐修复顺序与验收标准

### 阶段 P0：先止血（按缓存优先调整顺序）

1. **冻结每用户轮的动态 prompt、消除时间戳缓存破坏（R3，第一优先）**
   - 同一轮工具循环复用同一份动态块；
   - RAG 每轮召回一次并固定排序；
   - 移除 system 内每秒变化的时间戳（用户消息已有 `[本条消息真实时间]` + `get_time` 工具）；
   - 稳定基础 system/角色卡/工具定义前缀，将动态背景块放到历史消息之后或独立尾部消息；
   - 先保证**轮内缓存**生效，再按 R3 的布局逐步评估跨轮缓存。
2. **恢复历史窗口裁剪，并显式选择缓存策略（R1）**
   - 修改 `GAPromptMiddleware._inject_prompt()`：`request.override(messages=trim_messages(request.messages), system_message=...)`，并对被丢弃的旧轮次追加 `fold_history()` 摘要；
   - 保持 checkpoint 不变；确认无重复折叠/无孤儿 `ToolMessage`；
   - 明确：从历史头部裁剪会让历史段前缀失效，只能依赖稳定 system+tools 前缀的跨轮命中；不要把「滑动裁剪」和「跨轮历史缓存」当成同时自动成立；
   - 若后续要拿历史段跨轮命中，再按 R3 设计「append-only 历史 + 尾部动态块 + 显式压缩点」。
3. **拆分私聊 / 群聊 thread（R2）**
   - 统一 thread key（`user:{openid}` / `group:{group_openid}`）；
   - 覆盖 `_run_agent`、resume、`/new`、`_resume_agent`、图片路径及 `qq_user_threads.json` 迁移。

**阶段验收指标（建议）**：

- 对同一条 183 条消息/17.8 万字符工具历史重放，单次请求峰值 input 从 10.67 万降到 **≤ 2.5 万～3 万 tokens**（取决于窗口 6 轮与工具压缩效果）；
- 同一用户轮内连续两次模型调用的动态/system prompt 字节级一致，且第 2 次请求的 `cache_read` 能覆盖前一次请求的绝大多数 tokens；
- 新用户轮首个请求至少能命中稳定的 system+tools 前缀（若跨轮布局落地，再验证历史段命中）；
- 同场景全天 cache_read 占比从 11.75% 提升到 **≥ 50%**（以修复后日志实测为准，区分轮内/跨轮统计）；
- 群聊与私聊消息不再出现在同一 thread；群里 `/new` 能清掉群 thread；私聊 thread 不被群聊污染。

### 阶段 P1：控制工具面、循环与存储

1. 工具输出预算：`code_run`、`bili_history`、`health_summary`、`electricity_summary`、`langTrack_stats` 返回 compact 摘要；完整数据落盘/按需下钻；middleware 侧统一 ToolMessage 硬上限 + token 预算兜底。
2. 场景化工具白名单（群聊/guest/fast reply 与 owner full chat 分离），减少每轮约 1.9 万字符工具 schema 的固定开销。
3. 单轮工具轮次软/硬上限、重复调用拦截、修复 `periodic_hints` 阈值。
4. checkpoint/thread 生命周期治理（R6）：`/new`、旧 thread 归档/清理、数据库体积阈值和群聊共享 thread 并发语义。

**验收指标**：

- 单次工具结果 >4,000 字符的比例接近 0（或有 artifact 引用 + 摘要）；
- 单用户轮次模型调用次数中位数/最大值显著下降（目标：普通聊天 ≤ 6～8 轮，复杂任务 ≤ 12 轮并明确告知用户）；
- 群聊请求工具 schema 字符数下降 50% 以上；
- 连续两次相同工具+相同参数调用被拦截。

### 阶段 P2：可观测性与回归防漂移

1. 新增按用户轮次的成本聚合日志与阈值告警（区分轮内缓存命中与跨轮稳定前缀命中）；
2. 设置预算护栏：单次 input token、单用户轮次调用数、单日估算费用告警/自动降级；Phoenix 看板用于排查 trace，不代替运行时拦截；
3. 增加 middleware 级集成测试（不是只测死代码 `build_turn_prompt`）；
4. 更新 `ARCHITECTURE.md` / `ROADMAP.md` / `langTrack-tech.md`，统一「缓存分层、滑动窗口、历史折叠、缓存前缀、thread 隔离」的现行事实；
5. 对 `tests/test_tools_qq_push.py`、`tests/test_context.py`、`tests/test_middleware.py`、QQ thread 相关测试全量回归。

---

## 4. 关键测试建议

| 测试点 | 建议断言 |
|---|---|
| middleware 裁剪 | 构造 20 轮 + 多工具调用历史，`GAPromptMiddleware` 实际传给 fake LLM 的 messages 只含最近 6 轮，且首条为 `HumanMessage`，没有孤立 `ToolMessage` |
| 折叠摘要 | 被裁掉的旧轮次进入 `=== Earlier context ===`，窗口内消息不重复出现；历史时间戳带 `[历史@时间戳]` |
| 轮内缓存稳定性 | 同一用户消息触发的多次模型调用，动态/system 块字节级一致；第 2 次请求 `cache_read` 能覆盖前一次请求的绝大多数 tokens（用 fake provider/capture request 断言） |
| 跨轮稳定前缀 | 新用户消息到来时，静态 system + 工具定义保持字节一致；若采用滑动裁剪，测试应明确历史段前缀会变化，不错误期待历史缓存命中；动态块位于历史之后/尾部 |
| 缓存破坏回归 | 校验 system 内不再包含秒级变化时间；RAG 召回在同一 turn 内只调用一次；轮内不重复重建 fact card |
| thread 隔离 | owner 私聊 thread != owner 群聊 thread；群成员 A/B 按产品策略共享/隔离；`/new` 清理键一致 |
| checkpoint 保留与治理 | 裁剪只发生在模型请求层；图 checkpoint 仍保留完整历史，`/new` 才删除；旧 thread 归档/清理和数据库体积阈值有测试 |
| 工具输出预算 | 超大 stdout/JSON 被截断或转 artifact，模型收到的 ToolMessage 字符数不超上限；超出本轮 token 预算时按约定优先级裁剪 |
| 循环保护 | 模拟连续重复工具调用，超过软/硬上限触发收束/拒绝，不再继续重发全上下文 |

---

## 5. 风险与注意事项

1. **不要直接在状态层删除历史消息**：会破坏 LangGraph checkpoint 恢复、`ask_user` resume、图片 interrupt/resume 以及跨日 rollover；只在 `request.override(messages=...)` 层裁剪。
2. **不要把当前轮工具循环裁掉**：`trim_messages` 必须保留最后一个 `HumanMessage` 之后的全部工具调用/结果，否则 ToolNode 配对会出错。
3. **不要简单改 system 为固定字符串**：日报/关键背景/RAG 仍有业务价值；正确做法是「按用户轮冻结 + 动态后置 + 确定性召回」，而不是删除能力。
4. **迁移 thread 时保留旧数据**：旧 owner 混合 thread 不再用于群聊；私聊可以继续使用或 `/new` 开新会话；不要静默删除用户历史 checkpoint。
5. **注意副作用**：`build_system_prompt()` 当前每次调用会写 fact card detail（`write_fact_card_detail`），按轮冻结后同时能消除重复写盘；修改时需检查该副作用路径。
6. **缓存命中不是免费，也不是万能**：命中 token 仍按折扣价计费；只修缓存不裁剪，峰值 10 万 tokens 仍会带来延迟、限流和上下文窗口风险；只裁剪不修缓存，单价仍按未命中计费。两者必须组合推进。
7. **裁剪与跨轮缓存冲突**：从消息列表头部删除旧轮次会使历史段前缀失效；这是产品取舍而不是可以同时自动成立的效果。优先保证轮内缓存；跨轮历史缓存需要 append-only 历史 + 尾部动态块 + 显式压缩点，压缩时接受一次缓存重建。不要把「滑动窗口」和「历史段跨轮命中」写进同一份必达验收项。

---

## 6. 代码索引

| 文件 | 相关位置 / 作用 |
|---|---|
| `src/gacore/middleware.py` | `GAPromptMiddleware`（308～371）、`_inject_prompt()`（361～371）、`GATurnLogicMiddleware`（374～452） |
| `src/gacore/context.py` | `trim_messages`（183～200）、`fold_history`（446～468）、`build_turn_prompt`（500～515）、`build_system_prompt`（284～443）、时间锚点（407～434）、`periodic_hints`（480～497） |
| `src/gacore/graph.py` | `DEFAULT_RECURSION_LIMIT=200`（46）、`_build_core_agent`（337～366）、`create_agent` 与 middleware 链（346～366） |
| `src/gacore/config.py` | `_DEFAULT_MAX_TURNS=40`、`DEFAULT_MAX_TURNS` 解析（13、36～44、154） |
| `src/gacore/frontends/qq.py` | `_thread_for`（2310～2320）、`_run_agent`（2462～2517）、入口 resume（1658～1680）、`/new`（2193～2213）、`memory_owner`/rollover（1573～1585）、`_with_message_timestamp`（818～829） |
| `src/gacore/tools/__init__.py` | `TOOL_NAMES` / `build_tool_list`（45～117） |
| `src/gacore/tools/code_run.py` | `_MAX_OUTPUT_CHARS=20000`（23）、`_truncate`（60～64） |
| `src/gacore/tools/bili_history.py` | `bili_history(limit=30, ...)`（146）、`limit` 上限 100 |
| `src/gacore/tools/huawei_health.py` / `sgcc_power.py` / `langTrack_tools.py` | 返回大块明细数据的工具 |
| `docs/ARCHITECTURE.md` | 「delta → full-history 迁移」章节（92～115） |
| `docs/ROADMAP.md` | 滑动窗口记录（982～996） |
| `tests/test_context.py` | `build_turn_prompt` 单测（未覆盖生产 middleware 路径） |

---

## 7. 附：本次分析的复现命令

PowerShell 5 可直接运行（读取当日日志并汇总 token）：

```powershell
@'
import json, collections
p = r"apps/withlanggraph/logs/2026-12-31/llm_requests.jsonl"
rows = [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]
tot = collections.Counter()
for r in rows:
    u = r.get("response", {}).get("usage") or {}
    tot["input"] += u.get("input_tokens", 0) or 0
    tot["output"] += u.get("output_tokens", 0) or 0
    tot["cache"] += (u.get("input_token_details") or {}).get("cache_read", 0) or 0
print(len(rows), dict(tot))
'@ | & "D:\AAAmyPrj\github\myrepos\mono\.venv\Scripts\python.exe" -
```

> 说明：日志中 `session` 是进程级 session id（重启会变化），判断是否同一对话请以消息历史（同一条 checkpoint thread）为准。

---

## 8. 补充：峰值工具结果归因与治理方案调研（2026-12-31）

### 8.1 峰值请求里的 17.8 万字符由谁贡献

对 11:24:55 的峰值请求（183 条消息、106,701 input tokens）逐条统计 `ToolMessage`：

| 工具 | 条数 | 字符数 | 占 tool 字符比例 |
|---|---:|---:|---:|
| `code_run` | 53 | 98,924 | 55.6% |
| `health_summary` | 1 | 18,085 | 10.2% |
| `langTrack_stats` | 1 | 17,841 | 10.0% |
| `electricity_summary` | 2 | 12,796 | 7.2% |
| `bili_history` | 1 | 12,006 | 6.8% |
| `read_daily` | 4 | 6,890 | 3.9% |
| `web_scan` | 2 | 5,567 | 3.1% |
| `file_read` | 1 | 2,711 | 1.5% |
| `search_daily` | 5 | 2,246 | 1.3% |
| 其他 | 6 | 785 | 0.4% |
| **合计** | **76** | **177,851** | 100% |

结论：

1. 前 5 个工具占全部 tool 字符的 **89.8%**，占全部消息字符（191,411）的约 **83%**。
2. 不是单次工具返回十几万，而是 **53 条历史 `code_run` 结果**在同一 thread 里累积（平均 1,866 字符/条，最大 21,839 字符/条），再加 4 个数据工具的完整明细 JSON。
3. 工具 schema 约 19,209 字符，34 个工具每次请求常驻。
4. **35.4 万**是“118 次调用 × 平均 3 万上下文 × 10% 未命中”的**全天累计**示例，不是单次请求；单次真实峰值是 **10.67 万 tokens**。

### 8.2 社区方案与可复用工具

#### 框架内置（优先，mono 当前 `langchain 1.4.0` 已安装）

- `ContextEditingMiddleware` + `ClearToolUsesEdit`：超阈值时清理旧 tool result（对齐 Anthropic `clear_tool_uses_20250919`），参数含 `trigger`、`keep`、`clear_at_least`、`exclude_tools`。
- `SummarizationMiddleware`：超阈值后将旧历史摘要化。
- `ToolCallLimitMiddleware` / `ModelCallLimitMiddleware`：限制单工具 / 整个 run 的调用次数与轮次。
- `LLMToolSelectorMiddleware`：按需选取工具，减少 34 个工具 schema 的常驻负担。
- 注意：清理旧消息会改写历史前缀，与 DeepSeek prefix cache 冲突；只能在明确的压缩边界使用，日常仍应在**工具源头**截断。

#### GitHub 参考项目

| 项目 | 说明 | 建议 |
|---|---|---|
| `langchain-ai/deepagents` | LangChain 官方 agent harness；大工具结果转存文件系统、工具参数瘦身、上下文超限时摘要压缩 | 参考/借鉴其 context engineering 实现；成熟度最高 |
| `chopratejas/headroom` | 本地压缩 tool 输出、日志、文件、RAG 片段；库 / 代理 / MCP；声称 JSON 类可省 60~95% | 可评估，需验证关键事实/JSON 保真 |
| `microsoft/LLMLingua` | 小模型 prompt token 压缩，最高约 20x | 适合长自然语言；不建议直接压账单/健康等精确结构化数据 |
| `verve-sh/ctxl` | 大输出转 SQLite，返回 handle，按需 search/slice | 思路参考；项目较新 |
| `Taha-azizi/contextpress` | 确定性上下文压缩，强调 cache-safe：只压 uncached 尾部 | 思路参考；项目较新 |
| `nac7/tooltrim` / `drkokorev/context-diet` / `Jagganu/context-slim` | tool 输出截断、摘要 + 文件兜底 | 思路参考；成熟度低 |

### 8.3 落地决策

1. **源头瘦身优先**：`code_run` 降输出上限；重型数据工具返回紧凑结果；大输出转 `logs/tool_results/` artifact，只在上下文保留预览 + 路径。
2. **中间件统一兜底**：新增 `ToolOutputBudgetMiddleware` 对每个 `ToolMessage` 做硬预算截断，保证任何现有/未来工具都不能把大块原文直接塞进上下文。
3. **轮内缓存优先**：`GAPromptMiddleware` 按用户轮缓存动态 system prompt，并把 `trim_messages()` 真正接回生产路径。
4. **循环收敛**：聊天入口降低单轮上限，修复防循环提示永远触发不到的阈值；RAG 向量排序加确定性 tie-breaker。
5. **thread 隔离**：群聊与私聊统一用 `chat_id` 作为会话 thread key，修复 `/new`、resume、rollover 的键不一致。

### 8.4 本次落地实现（2026-12-31）

已按 P0 方向实现并通过回归：

- **轮内 prompt 冻结 + 裁剪接入**
  - `src/gacore/middleware.py::GAPromptMiddleware`
  - 新增 `_prompt_turn_key()` / `_cached_system_prompt()`：按「最后一条 HumanMessage + 本轮动态字段 + latency hints」缓存 system prompt；同一用户轮内连续工具调用复用同一字符串。
  - `_inject_prompt()` 现在调用 `trim_messages()`，模型只收到最近 6 个用户轮（更早历史仍留在 checkpoint）。
- **统一工具输出预算**
  - `src/gacore/middleware.py::ToolOutputBudgetMiddleware`
  - 在 `wrap_tool_call` / `awrap_tool_call` 拦截所有 `ToolMessage`；单条默认 **4,000 字符**（`TOOL_OUTPUT_MAX_CHARS` 可覆盖），超出保留头尾预览 + 原文路径。
  - 原始大输出落盘到 `logs/tool_results/<YYYY-MM-DD>/<tool>_<id>.txt`，模型可按需再读。
  - 已加入 `src/gacore/graph.py` 的生产 middleware 链。
- **重型输出源头收敛**
  - `src/gacore/tools/code_run.py`: 单流输出上限 `20000 -> 6000` 字符。
- **循环与提示阈值**
  - `qq.py`: 聊天单轮 `max_turns` 压低到 **12**（定时任务仍保留各自配置）。
  - `context.py::periodic_hints(..., anti_loop_after=...)`: 防循环提示阈值按 `max_turns - 2` 计算（聊天 12 轮时第 11 轮起提示），不再出现 `turn > 100` 永远不可达。
- **RAG 确定性**
  - `vector_store.py`: pgvector `ORDER BY dist` 追加 `chunk_key` / `day` / `content` / `id` tie-breaker，避免同分结果顺序抖动导致 prompt 变化。
- **会话 thread 隔离**
  - `qq.py`: `_thread_for()` 统一接收会话键；`_run_agent()`、`_handle_images_v2()`、`_turn_input_in_checkpoint()` 使用 `chat_id`（C2C=`user_id`，群聊=`group_openid`），私聊与群聊不再共用 owner thread。
  - `_pending_interrupt` 改用 `chat_id` 键；`/stop`、`ask_user` resume 保持一致。

**历史峰值回放验证**：把 11:24:55 的 183 条消息按「保留最近 6 轮 + 工具每条最多 4,000 字符」模拟，消息数 183→67，消息字符 191,411→46,013，减少 **76.0%**；工具字符 177,851→44,677。

**测试**：`apps/withlanggraph/tests/test_context_budget.py` 新增 7 个用例；全量 `2317 passed`。

**仍待优化（下一阶段）**：
1. 跨轮缓存：当前依然有「system 里秒级时间戳 + 头部裁剪导致跨轮前缀变化」，下一步可把动态时间/日报/RAG 块后置到历史之后，并按业务选择是否保留更多历史。
2. 工具输出语义压缩：`health_summary` / `electricity_summary` / `langTrack_stats` / `bili_history` 仍是整块 JSON 被截断，下一步做结构化 compact + `detail` 参数，比截断 JSON 更省 token 且不丢字段。
3. checkpoint 治理：裁剪仅作用于模型请求，`gacore_chat.db` 仍有历史膨胀；需要归档/清理策略。
4. `ContextEditingMiddleware` / `SummarizationMiddleware` 作为超长会话兜底，只在明确压缩边界启用，避免破坏前缀缓存。

---

## 9. 阶段二：token 水位 + 高水位压缩 + 稳定前缀（2026-12-31 续）

### 9.1 决策

不再采用「每轮从消息列表头部删旧消息」的固定滑窗，改为：

1. **稳定前缀**
   - 静态 system prompt（资产规则、角色卡、工具桥接）保持不变。
   - 时间锚点、RAG、日报、生活事实卡、Working checkpoint、periodic hints 等动态块拆到末尾的独立 `SystemMessage`，插在当前用户消息之前。
   - 这样静态 system + 摘要 + 历史在跨轮之间保持前缀稳定；动态块只在用户轮变化，不污染静态 zone。
2. **token 水位触发，而非固定轮数**
   - 默认估算：`输入 tokens ≈ 固定基线 + (消息字符 + 摘要字符) × 0.55`。
   - 默认 `CONTEXT_BASE_TOKENS=14000`（静态 system + 34 个工具 schema + 动态块粗略基线）。
   - 默认 `CONTEXT_TOKEN_SOFT_LIMIT=30000`；未超过水位时**完全不裁剪、不压缩**，历史只追加，争取跨轮缓存命中。
   - 可用环境变量覆盖：`CONTEXT_TOKEN_SOFT_LIMIT` / `CONTEXT_BASE_TOKENS` / `CONTEXT_KEEP_ROUNDS` / `CONTEXT_SUMMARY_MAX_LINES`。
3. **高水位时压缩一次**
   - 触发时把旧历史确定性折叠为结构化摘要（不调用额外 LLM，不做额外计费）：
     - `HumanMessage` -> `[用户] ...`
     - `AIMessage` -> `[韩立] ...`（必要时附带工具名）
     - 旧工具结果不再全文保留；全文已在 `logs/tool_results/` artifact 中
     - 统一加 `[历史@时间戳]` 标记，避免被误读为当前事实
   - 保留最近 `CONTEXT_KEEP_ROUNDS=4` 个完整用户轮；如果压缩后仍超水位，逐步降到 2 轮，但**当前用户轮永远完整保留**。
   - 摘要 + 截断位置（`context_summary` / `context_compacted_through`）写入 `GAState`；压缩只在边界发生一次，之后继续追加直到下次超水位。
4. **兼容与保护**
   - `trim_messages()` 保留为旧路径/工具函数，不再作为生产请求的默认裁剪方式。
   - 不变更 LangChain checkpoint 历史原文，只影响发送给模型的请求视图。
   - 单条工具输出上限继续由 `ToolOutputBudgetMiddleware` 兜底。

### 9.2 预期效果

- 轮内工具调用：动态块位置固定在当前用户消息之前，静态前缀 + 历史 + 动态块全部可缓存，工具追加只产生新增 token。
- 跨轮：未超过水位时历史只追加，前缀稳定；达到水位才压缩一次，缓存重建一次后重新稳定。
- 绝对 token：即使工具输出很多，也会在超过 30k 估算水位时把旧轮次折叠到摘要，不再无限滚雪球。

### 9.3 阶段二落地实现（2026-12-31）

- **提示词静态/动态拆分**
  - `src/gacore/context.py`
    - 新增 `build_static_system_prompt(state, cfg)`：只包含资产 `sys_prompt.txt`、时间铁律、回应分层铁律、当前角色卡和工具桥接，同一角色卡内保持不变。
    - 新增 `build_dynamic_context(state, cfg)`：原 prompt 中的 companion 自记忆/状态/情绪、daily、RAG、rollover、生活事实卡、记忆背景铁律、回复风格、proposal、Working checkpoint、periodic hints、时间锚点等动态块。
    - `build_system_prompt()` 保留为 `static + dynamic` 兼容包装，旧路径与单测不破坏。
    - 新增 `CONTEXT_SUMMARY_HEADER` 与 `compact_history_summary()`：确定性折叠旧消息（Human/AI 摘要、跳过 ToolMessage 原文、加历史时间标记、限制行数与字符尾长）。
- **请求布局与状态字段**
  - `src/gacore/state.py`: `GAState` 新增 `context_summary`、`context_compacted_through`（`new_state` 初始化 `""` / `0`）。
  - `src/gacore/middleware.py::GAPromptMiddleware`
    - 静态前缀按 `active_card` 缓存；动态上下文沿用轮内 key 冻结缓存。
    - 请求布局：leading `SystemMessage(静态前缀 + 可选摘要)` → `messages[cutoff:]` → 当前用户消息前插入动态 `SystemMessage`。
    - 通过 `ModelRequest.override(system_message=..., messages=...)` 下发，不改写 checkpoint 原始历史。
- **token 水位压缩**
  - `src/gacore/middleware.py::ContextCompactionMiddleware`（在 `before_model` 运行，`graph.py` 中位于 `GAPromptMiddleware` 之前）
    - 估算公式：`base_tokens + int((summary_chars + messages_chars) * 0.55)`。
    - 未超过 `CONTEXT_TOKEN_SOFT_LIMIT` 直接返回 `None`，历史只追加。
    - 超过水位时按最后 K 个 `HumanMessage` 边界折叠旧消息到 `context_summary`，仅返回 state update 写入 `context_summary` / `context_compacted_through`。
    - 保留轮数初始 `CONTEXT_KEEP_ROUNDS=4`；压缩后仍超水位时逐轮降到 1，当前用户轮始终完整保留。
  - 环境变量：`CONTEXT_TOKEN_SOFT_LIMIT=30000`、`CONTEXT_BASE_TOKENS=14000`、`CONTEXT_KEEP_ROUNDS=4`、`CONTEXT_SUMMARY_MAX_LINES=24`。
- **测试**
  - `tests/test_context_budget.py` 扩充到 10 个用例：静态/动态拆分、轮内冻结、动态块位置、摘要头注入、水位前后压缩、逐步降轮、`before_model` state update 经 `create_agent` 生效、工具输出预算、防循环提示、thread key 隔离。
  - `tests/test_character_system_prompt.py` 适配新的 system message 拆分（角色卡在 leading static message，不再假设位于最后一条 system 消息）。
  - 受影响四文件回归 `80 passed`；全量 `apps/withlanggraph/tests` 回归 **`2320 passed`**。

### 9.4 已知风险与后续验证

1. **真实 provider 兼容性已验证（2026-12-31）**：通过 `gacore.llm.get_llm(..., bind_tools=False)` 使用本机 `.env` 的 `DEEPSEEK_MODEL=deepseek-flash` 实测发送 `[System(静态), Human(旧), AI(旧), System(dynamic), Human(当前)]` 布局，接口返回 HTTP 成功并正确复述前文码字（`STATUS=OK`、内容 `mango`、usage 85 input / 19 output）。说明 DeepSeek 当前接口接受在历史消息中、最后一条 `HumanMessage` 之前插入额外 `SystemMessage(dynamic)`；若未来切换 provider 或接口策略变化，仍可在单测中保留该兼容性探针并在失败时降级为 leading system / Human 前置标记。
2. **估算精度**：0.55 token/字符与固定 14k 基线为粗估；真实数据上线后应按 `logs/llm_calls` 的 usage 校准，避免过早压缩（缓存重建）或过晚压缩（费用上升）。
3. **压缩粒度**：当前只保留最近轮次摘要，不做 LLM 语义摘要；对长对话中久远但关键的约束可能丢失，后续可考虑确定性提取 + 可选 LLM 摘要。
4. **重型工具结构化 compact 与 checkpoint 治理**仍保持为后续优化项（见 8.4 节）。
