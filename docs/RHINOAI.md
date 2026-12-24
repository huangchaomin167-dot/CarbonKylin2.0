# RhinoAI 原生接入

适用版本为带有 Plan Ledger、Runtime V2、DeepAgents 与 React 会话面板的本地 RhinoAI 分支。安装器针对文件内容进行兼容性检查，不下载宿主工程。已经装配的副本无需再次安装。

## 从用户动作到平台状态

```mermaid
sequenceDiagram
    participant U as 研究者
    participant P as RhinoAI 对话面板
    participant R as Runtime V2
    participant S as Scientist
    participant M as monomer
    participant A as Analyst
    participant W as 会话账本
    U->>P: 填写目标、轮次和批量
    P->>R: 当前用户凭据与 thread_id
    R->>R: 检查登录和会话归属
    R->>W: 本地模拟，保存作业与证据
    W-->>P: 运行编号、曲线、验收和下一轮建议
    U->>P: 选择回填草稿并自行发送
    P->>S: CK2 运行引用
    S->>S: commit_plan 编译两个有依赖的节点
    S->>M: ck_screen
    M->>W: 核对身份，重新读取曲线
    M-->>S: 结构化结论 ck_screen
    S->>A: ck_analysis
    A->>W: 再读证据并核对原摘要
    A-->>S: ck_analysis 和证据摘要
    S-->>P: 当前会话中的分析答复
```

也可以由用户在没有配方空间的会话输入 `[CK2:NEW]`。这种路径由单体工具按默认预算创建本地模拟。相同计划编号重入时从原有运行读取，遇到未完成记录即停止。网页单独点击启动模拟会新建一项运行。未安装扩展或未启用计划账本时，不能依赖模型自动路由。

## 修改位置

| 宿主文件 | 改动 |
|---|---|
| `frontend/src/components/DeepAgentApp.tsx` | 复用当前 token、会话编号、忙碌状态与编辑器，挂载 [CarbonKylinPanel](../integration/frontend/CarbonKylinPanel.tsx) |
| `backend/rhino/runtime/app.py` | 加载 [API Router](../integration/backend/routes.py)，不另开公开服务 |
| `backend/rhino/tools/plan.py` 与 `orchestration/plan_templates.py` | 为明确的 CK2 标记注册 `monomer-screening / ck2_demo`，不替换单分子 DFT |
| `backend/rhino/app/graph.py` 与 `agents/` | 新增 monomer 子智能体，扩充 Analyst 工具，并加入 Scientist 路由说明 |
| `orchestration/node_protocols.py` | 每个节点仅允许其指定的一个工具，模型不能传入账户、路径或远端命令 |
| `state/types.py` 与 `runtime/execution/event_mapper.py` | 独立的请求、计算和分析状态。仅投影计算和分析摘要 |
| `orchestration/evaluator.py` | 复用平台验收流程，拒绝上一份计划的证据和未绑定的报告 |

[安装器](../integration/install.py) 在宿主 backend 下复制独立的 carbonkylin 内核及 rhino.carbonkylin 接口，前端复制两个 React 组件文件，并加入 [工作流说明](../integration/SKILL.md)。扩展仓库不含完整宿主。原有配方优化、知识问答和单分子 DFT 仍保留。

## 接口

下表路径均以 `/api/carbonkylin` 开头。所有接口通过 RuntimeUser 取得登录用户，运行相关路由另外调用 ThreadStore.get 校验会话所有权。模型工具从 Runtime V2 的可信配置获取用户和会话。API 与图执行器需要访问相同的 `CK2_DATA_ROOT`，默认位于宿主 backend/data/carbonkylin。示例采用本地文件系统，不解决跨机器存储或自动清理。

| 动作 | 路径 | 作用 |
|---|---|---|
| GET | `/capabilities` | 查看模型工具回放目录及模拟范围 |
| POST | `/threads/{thread_id}/runs` | 新建有上限的本地模拟，返回完整快照 |
| GET | `/threads/{thread_id}/runs` | 本会话最近 100 条状态记录 |
| GET | `/threads/{thread_id}/runs/{run_id}` | 查询报告、事件和曲线 |
| GET | `/threads/{thread_id}/runs/{run_id}/audit` | 依据运行目录复核原始证据 |

请求体示例

```json
{"goal":"提高规定窗口内的最大拉力和对应应变","rounds":3,"batch_size":2,"fault":"missing_step"}
```

## 其他工作副本的安装与回退

以下命令从扩展根目录执行。RHINO 指向已有且兼容的宿主根目录，BACKUP 指向两个仓库之外、尚不存在的本地备份目录。备份只保存在本地，含有原平台源文件，不能上传。

```bash
python3 integration/install.py "$RHINO"
python3 integration/install.py "$RHINO" --apply "$BACKUP"
```

单独执行第一行只检查兼容性。第二行先保存原文件及校验清单，再写入修改。源文件不匹配时停止。需要回退时使用相同备份。

```bash
python3 integration/install.py "$RHINO" --restore "$BACKUP"
```

回退会逐个检查摘要，发现后续修改即拒绝覆盖。宿主版本变化时应重新审阅安装器和测试。没有迁移历史数据，没有把旧原型的远程执行开关交给浏览器。真实集群接入还需独立部署和验收，见[计算服务](HPC.md)。
