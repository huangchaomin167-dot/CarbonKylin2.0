# CarbonKylin2.0

**把单体筛选放进 RhinoAI 的科研对话。** 研究者提出目标，系统推荐下一批 SMILES，追踪计算，逐步检查力–应变曲线，并让 Designer 根据合格的观测更新推荐。平台保留作业证据和不合格原因，便于从报告追到某个拉伸步骤。

**先看界面**　下载本仓库，打开 [web/index.html](web/index.html)。不需要启动服务。总览、智能体协作、知识与约束、设计与优化、单体计算、算力服务、实验验证和质量审核使用同一份[合成教学示例](examples/build_snapshot.py)。GitHub 文件页只显示源码。

**先看代码**　从 [RhinoAI 原生工具](integration/backend/agents.py) 进入 [任务编排](carbonkylin/workflow.py)，再看 [MCP 服务](carbonkylin/hpc/protocol.py)、[集群调度](carbonkylin/hpc/slurm.py)、[曲线验收](carbonkylin/quality.py) 和 [历史原型](prototype/README.md)。[三分钟汇报稿](docs/WALKTHROUGH.md) 给出具体的单体编号和演示顺序。

## 这次接入的范围

| 部分 | 仓库提供的实现 | 使用边界 |
|---|---|---|
| RhinoAI | 对话内 React 面板、已登录用户的会话 API、Scientist 计划、单体计算工具、Analyst 复核、状态投影 | 依赖现有 RhinoAI plan-ledger 版本。已做接口级检查，未做在线模型或生产联调 |
| 本地演示 | 双目标 BO、进程内 MCP、计算队列、90 步模拟曲线、实验反馈和审计记录 | 规则编排，无额外依赖。曲线、文献和表征均为合成数据 |
| 既有原型 | [27 个脱敏源模块](prototype/src/dftb_bo)，含 RF、RDKit、ASE、远程作业与收据 | 独立原型曾验证过真实的 BO → DFTB → BO。未随仓库分享原始数据、工作目录或凭据 |
| 拟接入集群 | 软件注册、资源限额、MCP、Slurm、Apptainer 脚本、幂等提交、逐步验收和 RF 适配 | 已用替身测试。默认未开放远程提交，部署需要站点驱动、审核镜像和原始日志核验器 |

## 一次研发任务怎样流转

```mermaid
flowchart TD
    U["RhinoAI 对话 / 单体计算面板"] --> S["Scientist 制定目标和预算"]
    S --> R["Researcher 检索知识、限定结构"]
    R --> D["Designer 结合历史观测做双目标 BO"]
    D --> M["MonomerCompute 生成三维结构和输入"]
    M --> T["统一算力服务 MCP"]
    T --> L["本地模拟队列"]
    T -. 集群适配 .-> H["注册软件与镜像 → Slurm → Apptainer"]
    L --> Q{"作业、结构、逐步收敛与曲线都有效？"}
    H --> Q
    Q -->|否| X["隔离记录，保留原因"]
    Q -->|是| O["窗口最大拉力、对应应变、截断标记"]
    O --> B["Designer 更新合格观测"]
    O -->|需要验证| F["Manufacturer 制备样品"]
    F --> C["Characterizer 测量"]
    C --> A["Analyst 比较结果和轮次变化"]
    B --> A
    X --> A
    A --> E{"Evaluator 判断质量、增益和预算"}
    E -->|继续| D
    E -->|结束或待复核| Z["Scientist 汇总，回传当前会话"]
```

这张图按职责划分八个角色。宿主原生工作流的执行粒度更粗。Scientist 依次委派 `monomer` 与 `analyst`，单体任务内部使用可审计的程序完成候选筛选、建模、计算和模拟实验。审核函数独立复算结果。八个角色的事件计数不能解释成八次大模型调用。

## 在 RhinoAI 里看什么

1. 打开已有的、未占用配方实验空间的会话。界面入口为 **单体计算 · 模拟**。选择目标、最大轮数、每批候选量及故障情景。自由文本是任务标题，实际目标固定为同时最大化窗口拉力和对应应变。
2. 面板通过当前登录用户和会话调用后端。查看作业号、拉伸曲线、初始状态、失败原因、分轮数据与终止依据。回填操作只生成草稿，用户决定是否发给 Scientist。
3. 直接发起本地演示时，可在新对话输入 `[CK2:NEW] 筛选兼顾窗口拉力和对应应变的单体`。已有运行使用面板生成的 `[CK2:ck-…]` 标记。后端只从用户最新一条消息取标记，再检查会话归属和原始证据。
4. 查看 [宿主接入和回退指南](docs/RHINOAI.md)。[覆盖安装器](integration/install.py) 包含精确的宿主修改点，仓库没有收录 RhinoAI 整个平台。

## 读懂两个纵轴

- **单体曲线**的横轴是应变，纵轴是拉力 nN。步号从 1 到 90，步长 0.01。取最大拉力第一次出现的应变。末步达到或并列达到最大值时，标记 `right_censored`。计算窗口外的变化未知，不能由此宣称断裂。
- **多轮曲线**的横轴是 BO 轮次。超体积表示已知样本在两个目标上共同覆盖的范围。只有通过验收的数据参与统计。两个累计最好值可能来自不同单体。一次持平或预算耗尽均不足以证明收敛。
- 演示的高斯过程使用 C/N/O 直链表示和原点参考。原型的随机森林使用 1024 位 Morgan 指纹、9 个描述符与 4 个电荷统计量。两个版本的超体积不能脱离数据、协议和参考点直接比较。

## 本地入口

静态展示不需要下列命令。以下为按需执行的本地接口，使用 Python 3.9 及以上版本，默认不联网。

```bash
python3 -m carbonkylin simulate --rounds 3 --batch-size 2 --fault missing_step
python3 -m carbonkylin serve --port 8765
```

`simulate` 返回运行编号。按编号执行 `python3 -m carbonkylin audit <run_id>` 可复核快照和原始文件。单用户预览绑定回环地址。正式的 RhinoAI 接口另有登录和会话校验。可用故障为 `none`、`missing_step`、`unconverged`、`failed`，仅影响第一份模拟作业。

## 开发者索引

| 要解释的问题 | 代码与说明 |
|---|---|
| 哪些角色有权使用工具 | [能力注册和回放](docs/INTEGRATION.md) · [真实宿主绑定](integration/backend/binding.py) |
| 候选从哪里来 | [知识图谱示例](carbonkylin/knowledge.py) · [双目标 BO](carbonkylin/bo.py) |
| 怎样建模和逐步拉伸 | [示意几何](carbonkylin/structures.py) · [求解器接口和热启动](docs/TENSILE.md) · [原型三维结构](prototype/src/dftb_bo/structure.py) |
| 怎样提交、查账和回收 | [算力服务](docs/HPC.md) · [集群收据](docs/CLUSTER_RESULTS.md) · [原型远程桥](prototype/src/dftb_bo/remote.py) |
| 为什么作业完成仍需验收 | [曲线复核](carbonkylin/quality.py) · [最终报告重算](carbonkylin/audit.py) |
| 单体和样品如何对应 | [样品与表征](carbonkylin/lab.py) · [事件账本](carbonkylin/ledger.py) |
| 原来的两件工具如何沿用 | [只读回放和集群适配](integration/legacy_dftb/README.md) · [原型控制器](prototype/src/dftb_bo/runner.py) |
| 已检查到哪一步 | [离线检查清单](docs/VERIFICATION.md) |

本仓库用于展示和集成开发。接入真实软件和设备前，需使用经核准的计算方法、镜像、输入、测量协议及资源授权。任何示例数值都不能充当论文实验数据。
