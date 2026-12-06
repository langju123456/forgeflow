# 生产故障预防：部署打断、索引过期

分支 `prevention-guards`，未合并 main。花费 ¥0：没有调用任何付费 API，没有租 GPU，没有用模型（检索层测试 + 真子进程 + SQLite）。

## 开头四问
1. **目的**：补「生产级经验」，对应 AI Harness / 具身 Agent 岗位的任务可靠性和 RAG 数据新鲜度要求；手册里「部署打断」「索引过期」两格要从「还没复现」变成「有预防 + 数字」。
2. **成熟做法（已查）**：
   - 部署打断：[Anthropic 多 Agent 研究系统的 rainbow deployment](https://www.anthropic.com/engineering/multi-agent-research-system)；[Temporal Worker Versioning（Pinned / Auto-Upgrade，推荐 rainbow）](https://docs.temporal.io/production-deployment/worker-deployments/worker-versioning/)；Kubernetes 优雅终止（SIGTERM → 停止领新任务 → 宽限期 → 退出）。
   - 索引过期：[LlamaIndex Ingestion Pipeline + Document Management](https://developers.llamaindex.ai/python/examples/ingestion/document_management_pipeline/)（docstore 存 doc_id→hash，hash 变才重处理，UPSERTS_AND_DELETE 删掉不存在的文档）；[Barnett 等 Seven Failure Points](https://arxiv.org/abs/2401.05856)。
   - 没有直接复用的库：Temporal 需要自建服务端，LlamaIndex 的 docstore 绑它自己的节点模型，而本项目的块已经是带版本的 Store 文档。所以只借思路，在已有 Store 上补了薄薄一层（按「开源优先」规矩在此说明）。
3. **预算**：¥0。
4. **加分**：见下表；数字全部来自本机实跑，文件在 `reports/prevention/`。

## 检查清单与租卡铁律
- 租卡：本次没有开 GPU 或付费实例，租卡铁律不适用，空转 0 分钟。
- 没有先例的假设：没找到「SQLite 租约 + SIGTERM」同配置的公开记录，下面的数字是本机实测，租约 TTL 取 3 秒（生产默认 30 秒），不能直接外推。
- 摸底：改前测了起点——去掉防护后的行为就是基线（见表）。
- 环境：`.venv` 原本缺 pytest / reportlab / grpcio 等，已按 `requirements.lock` 和 pyproject 的 service 额外依赖装上。
- Redis / RabbitMQ / Docker 本机没有，`desk_service` 的 live 测试被跳过（原本就是 29 项跳过之内）。

## 第 0 步盘点（已有的 / 缺的）
| 项 | 已有 | 缺口 |
|---|---|---|
| 租约与 fencing | `store.py: Store.claim / _lease / heartbeat`，epoch，`STALE_LEASE`；过期后 `recover()` → `OUTCOME_UNKNOWN` + `cleanup_required` | 过期租约只能等 TTL 再人工清理 |
| 副作用幂等 | `Store.dispatch_local`：审批只能消费一次，回执按 action 唯一，已成功则 replay | — |
| 主动交还租约 | `Store.release_dispatch`（只在 dispatch 步） | 没有原因、没有版本 |
| 版本记录 | 无 | claim / release 事件里没有代码版本 |
| SIGTERM | `desk_service/worker.py: run_worker`：停止消费，等 30 秒，之后未确认消息回队列 | 只管 RabbitMQ 的 desk worker，不管 Store 租约；没记版本 |
| 年报解析 / 索引 | `pdf_ingest.ingest_pdf / ingest_into_store`（行版本 = 文件哈希前 16 位，旧版本变 SUPERSEDED）；`ReportDesk.catalogue`（文件哈希对 `sources.json`）；`index_version()` 进缓存键 | 每次 `load()` 全量重建；新版本里消失的块永远可检索；引用不带文档版本；换了文件不提示 |

## 结果表
| 故障 | 预防机制（文件:函数） | 出处 | 注入测试 | 无防护 → 有防护 |
|---|---|---|---|---|
| 部署打断运行中的任务 | `dispatch_worker.py: DispatchWorker.drain / run`（SIGTERM 停止领新任务，宽限期内完成，否则 `release_dispatch(reason="SIGTERM_GRACE_EXPIRED")`）；`store.py: Store.claim(version=)`、`release_dispatch(reason, version)` 把代码版本写进 `STEP_CLAIMED` / `DISPATCH_RELEASED` 事件 | Anthropic rainbow deployment；Temporal Worker Versioning；K8s 优雅终止 | `tests/test_deploy_interrupt.py`（`tests/deploy_interrupt_harness.py`，真子进程、真 SIGTERM）：v1 跑 6 秒任务，2 秒时 SIGTERM + 起 v2；TTL 3 秒，宽限 1 秒 | 任务完成：都完成。副作用次数：1 → 1。v2 接手耗时（SIGTERM 起算）：2.31 秒（要等租约过期，还经过 `LEASE_REVOKED` 恢复流程）→ 1.64 秒（v1 主动交还）。v1 退出码 −15（被杀）→ 0。另测任务在宽限内结束：v1 自己完成，v2 看到 replay，副作用 1，v2 起来耗时 1.36 秒 |
| 索引过期 | `report_index.py: Manifest / stale / DiskHashes`；`report_desk.py: ReportDesk.load`（按文件哈希增量、退役旧块）、`stale()`、`_provenance`（引用带 `doc_version` / `period` / `stale`；`assemble` 带 `stale_sources`）；`store.py: Store.retire_document` | LlamaIndex 文档管理；Barnett 等第 2 类失败点（索引与源不同步） | `tests/test_index_staleness.py`（`scripts/prevention_inject_stale.py`）：用仓库的合成年报真值改掉 4 个英文关键数字 + 4 个中文数字，生成新版 PDF 换掉旧文件 | 不重建：4 题全答旧数字，答错率 100%，无任何提示 → 同样答错 100% 但 4/4 引用标 stale，两份文档都被检出；增量重建后答错率 0%。重建统计见下 |

重建统计（`reports/prevention/index_stale.json`）：
- 首次建索引：2 份文档、13 块、195 毫秒。
- 两份都换新版：重建 2 份、13 块、116 毫秒。
- 没有变化再来一次：重建 0 份、0 块、6 毫秒。
- 只换 1 份中文年报：只重建这 1 份（8 块），英文那份未动。
- 新版删掉一段（流动性段落）：重建 1 份、4 块、退役 1 块；退役后旧段落不再被检索到。不退役（对照）时旧段落仍可检索到——这是旧代码的行为。

## 诚实说明（限制与发现）
- **副作用次数无防护时也是 1**：`dispatch_local` 的审批消费一次 + 回执唯一，本来就挡住了重复副作用。所以「副作用重复」这一格没有复现出差异，本表只能报：副作用 1 → 1，差异在接手耗时和是否需要恢复流程。去掉优雅终止后，真正的代价是 v2 要等租约过期，再走 `recover` 的 `NEEDS_REVIEW` / 清理确认（我的测试 worker 自动确认了清理，生产里这步要人，所以那里会更慢）。
- 接手耗时只在 TTL 3 秒下测过；生产 TTL 30 秒时无防护的等待可达约 30 秒，是推算不是实测。
- `EVTBoundStore` 会拦截旧版硬件审批（`EVT_BOUND_APPROVAL_REQUIRED`），所以生产 store 本来就不能走这条 dispatch。注入测试用普通 `Store` + 临时 SQLite，通过 `--store-factory` 由测试提供，源码包里没有构造普通 Store（`test_legacy_gate` 要求）。
- 没有改 `desk_service/worker.py`（RabbitMQ + Redis）：本机没有这两个服务，无法实测，不动它。它已有「停止消费 + 等 30 秒」，缺版本记录和主动 nack，列为未完成。
- 中文问题没有计分：词法检索不切分汉字，Han 双字词默认关闭（之前的实验结论），所以中文问句检索不到东西；只用英文问句计分，中文年报只参与增量重建统计。
- stale 检测的是「磁盘上的文件哈希 ≠ 索引时的哈希」，每次查询按文件 mtime/大小缓存哈希。它不检测「sources.json 里的哈希还是旧的」的情况——那种文件会被 `catalogue` 标成 `changed` 并跳过（原有行为）。
- `put_document` 现在会把 `deleted` 重置为 False（块被退役后又回来时恢复可检索），此前没有任何代码会设置 `deleted`，所以对已有行为无影响。

## 未完成项
- desk_service worker 的版本记录与主动 nack（缺 Redis/RabbitMQ 环境，无法验证）。
- 向量索引（bge-m3）的增量嵌入未测（本机 Ollama 未用；`_build_service` 仍对全部行重建服务对象，嵌入是否按行哈希缓存没有核实）。
- 全量测试结果见下方「测试」。

## 测试
全量 `pytest -q`：1570 通过，29 跳过，0 失败（243 秒；跳过项是缺 Redis / RabbitMQ / Docker / 模型的外部服务测试）。其中新增 7 项（`tests/test_deploy_interrupt.py` 3 项，`tests/test_index_staleness.py` 4 项）。

## 需要你决定
- 是否要我在有 Redis / RabbitMQ 的环境里给 `desk_service/worker.py` 补版本记录和主动 nack。
- 合并 main 由你定（我没有合并）。
