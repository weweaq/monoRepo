# ADR-0003：gacore 保持自有 agent 运行时，不接入 DSH

- 日期：2026-12-29
- 状态：已接受
- 关联：`apps/withlanggraph`（gacore，QQ 聊天机器人）

## 背景

gacore 的 QQ 机器人 agent 运行在自有的 LangGraph 链路上（`langchain.agents.create_agent` 预置循环 + 自研 middleware 与 state）。真正自研、也真正承载价值的是循环外面那一圈：

- 每轮动态拼装的 system prompt（记忆、人格、日期锚点、onboard 注入、`output_mode`、`fast_reply` 等）
- 三层记忆与向量召回、judge 写入、画像
- companion 状态（关系、情绪、目标、承诺）与主动触达
- `scheduler` / `proactive`、langTrack、30+ 工具
- `llm_request_log`、`llm_runview`、`recall_ab`、`feedback`、`weekly_eval` 等观测与评测设施

曾评估把 agent 循环整体换成 DeepSeek Harness（DSH），或让 gacore 当宿主、按轮调用 DSH（`dsh-headless`、`dsh-sdk-jsonrpc-server` 等）。评估时确认 DSH 已具备通用能力（context compaction、subagent、skills、goal、schedule、MCP、权限沙箱、session 持久化），本机 DSH profile 也装有支持 QQ 的 `@xmanrui/dsh-im`。

## 决策

gacore 的运行时 agent 保持自研，不接入 DSH；DSH 不进入 gacore 的运行时依赖链。

- gacore 继续拥有：QQ 入口、agent 循环与 middleware、state、提示词、记忆/画像、companion、proactive/scheduler、工具、评测。
- DSH 仅作为开发期辅助（编码助手）和可借鉴的设计来源，不要求在运行时调用它。
- 若将来确实需要“外包重活”，只能作为边缘可选能力（可关闭、失败即降级），且需另立 ADR 写明契约。

## 理由

1. **自研的价值在领域层**：DSH 能替掉的只是最通用的“模型 ↔ 工具循环”；记忆、人格、主动性、评测仍要自己维护，换过去省不了多少，还要重做动态上下文注入点。
2. **控制权**：gacore 代码全在掌握里，哪里不想要都能改。接入 DSH 会把核心链路绑定到快速演进的 rc 版本与第三方 IM 插件上，升级成本变成自己的事。
3. **调试与运维**：现在有单套代码、单套数据、单条调用链；两套 runtime 会让“回复慢 / 异常”这类问题跨两个进程、两套日志定位。
4. **延迟与成本**：QQ 聊天高频、轻量；DSH 的 session 系统提示与工具 schema 更重，未必划算。
5. **权限与记忆真源**：DSH 面向“使用者 = 主人”的设计，QQ 群的 guest 边界、guest 不得写 owner 记忆等归属规则需另补；两套 session/记忆存储也会带来真源之争。

## 后果

- gacore 的通用能力（上下文压缩、审批、工具白名单等）仍由自己按需实现；借鉴 DSH 设计不引入依赖。
- 不引入 DSH SDK / protocol、IM bundle、`@xmanrui/dsh-im` 等运行时依赖，`pyproject.toml` / `uv.lock` 不变。
- 评测数据继续来自 gacore 自己的调用链。
- 接受的代价：放弃 DSH 现成的 subagent、goal、schedule、MCP 生态及其后续演进；需要时自行实现。

## 重新审视的条件

- gacore 需要通用多步任务 / 编码能力，且自研成本明显高于接入成本；
- DSH SDK / 协议达到稳定版，能提供可钉住版本、可离线、按会话隔离的嵌入式接口；
- gacore 的领域逻辑已抽成独立边界（记忆 / 画像 / 主动性可经 MCP 等标准接口提供），迁移不再伤筋动骨；
- 明确愿意把 DSH 当宿主，并接受两套 runtime 的运维成本。
