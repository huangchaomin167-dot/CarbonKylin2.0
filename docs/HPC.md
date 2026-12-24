# 统一算力服务与单体计算工具

单体计算智能体只需知道提交、查询、回收三个动作。软件镜像、队列资源和可执行程序属于平台配置。展示版的这两条路径有不同的执行范围。

| 路径 | 实际执行内容 | 不能据此宣称 |
| --- | --- | --- |
| `MCPCompute` → `ToolSession` → `LocalCompute` | 进程内 JSON-RPC 请求、能力发现、参数校验、本地模拟作业和证据回收 | 已连接外部 MCP 服务器，或进行过真实的 DFTB 计算 |
| `ToolSession` → `SlurmGateway` → 主机注入的命令执行器 | 已实现软件注册、作业计划、脚本渲染、提交意向持久化、状态解析及共享目录回收。测试使用假命令响应 | 在真实集群完成调度、Apptainer 执行或产物验收 |

## 从一条智能体调用看代码

```mermaid
sequenceDiagram
    participant M as 单体计算智能体
    participant C as MCPCompute
    participant T as ToolSession
    participant Q as 本地队列
    participant E as 独立验收器
    C->>T: initialize
    T-->>C: 协议版本和服务能力
    C->>T: notifications/initialized
    C->>T: tools/list
    M->>C: submit(候选, 协议)
    C->>T: tools/call compute.submit
    T->>Q: 按身份和协议生成唯一作业
    Q-->>C: 作业号
    loop 直到终态或调用预算耗尽
        M->>C: poll(作业号)
        C->>T: tools/call compute.poll
        T->>Q: 查询本地模拟队列
        Q-->>M: 当前状态
    end
    M->>C: collect(作业号)
    C->>T: tools/call compute.collect
    T->>Q: 取回原始证据
    Q-->>M: 曲线、收敛标志、制品摘要
    M->>E: 核对输入、作业、收敛和数值
```

[protocol.py](../carbonkylin/hpc/protocol.py) 中的客户端与服务端通过 JSON 序列化隔离数据。
`client.trace` 记录请求序号、方法、工具和错误标记。读者可以对照
[本地计算实现](../carbonkylin/compute.py) 和 [独立质量检查](../carbonkylin/quality.py)，
确认模型预测字段没有被发送给模拟求解器。相同输入通过本地接口和 MCP 入口获得相同收据。

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from carbonkylin.hpc import MCPCompute

with TemporaryDirectory() as tmp:
    client = MCPCompute(Path(tmp))
    job = client.submit({"id": "example", "smiles": "OCCN"},
                        {"steps": 90, "increment": 0.01, "axis": "x"})
    for _ in range(5):
        if client.poll(job) in ("completed", "failed"):
            receipt = client.collect(job)
            print(receipt["simulation"], len(receipt["points"]))
            break
    print(client.trace)
```

## 工具权限与传输

[stdio 入口](../carbonkylin/hpc/__main__.py) 为 `python3 -m carbonkylin.hpc --root runs/mcp-demo`。
这条命令供本地 MCP 宿主按需启动。标准输入输出每行一条 UTF-8 JSON 消息，不监听网络端口。
实现范围限定为 MCP 2025-06-18 的初始化、初始化完成通知、ping、工具列表与工具调用。
这里没有实现完整 SDK、远程认证或多租户隔离。每个受信进程使用独立的专用工作目录。

| 工具 | 主机需要预先提供的条件 | 返回结果 |
| --- | --- | --- |
| `compute.submit` | 默认可见，限定候选身份、结构和协议 | 本地模拟作业编号 |
| `compute.poll` / `compute.collect` | 默认可见，本地工作区 | 模拟状态或原始收据 |
| `software.list` | 注入网关并授权 | 软件版本、镜像摘要、资源上限、输出白名单 |
| `slurm.plan` | 授权且存在已核准的软件和输入包 | 作业名称、请求摘要和脚本，无提交 |
| `slurm.submit` | 单独授权、启用调度并注入命令执行器 | 请求键和作业编号，重复请求复用原编号 |
| `slurm.reconcile` | 提交后响应丢失，需只读查账 | 与作业名称唯一匹配的作业编号 |
| `slurm.status` / `slurm.collect` | 已绑定作业编号 | 状态、退出码、信号、遗漏文件和已回收摘要 |

默认客户端和 stdio 入口只提供三个本地工具。集群工具由宿主显式构建
`ToolSession(root, allowed={"software.list", "slurm.plan"}, gateway=gateway)` 等授权集合。
同一集合同时限制发现和调用。注册软件、批准输入文件和设置队列均为宿主操作，模型不能指定镜像路径、任意命令、任意输出地址或自己的权限。

## 软件、资源与镜像

1. 在 [Registry](../carbonkylin/hpc/registry.py) 注册 `Software`。每个版本绑定一个受管目录下的 SIF 文件、预先核准的 SHA-256、镜像内驱动程序、允许回收的文件名和资源上限。注册及解析时都要检查镜像摘要。已有版本不能静默换成另一套程序。
2. 用 `approve_bundle` 固定输入目录与文件摘要。只允许提交该逻辑名称。生成作业前将文件复制到隔离目录并复核摘要，拒绝符号链接及越界路径。
3. [SlurmGateway.plan](../carbonkylin/hpc/slurm.py) 限制单节点、单任务、CPU 数和运行分钟数。脚本中再次核验镜像和输入，使用 `srun` 调用 Apptainer，输入目录只读，输出目录可写。容器入口必须按 `driver /input /output` 契约解析文件并返回退出码。仓库没有包含可执行科学镜像。
4. `Registry.save` 和 `Registry.load` 支持在宿主管理的 JSON 文件中保存多个版本。摘要只能确认文件与核准版本一致，不能代替镜像签名、供应链审查和计算方法审核。

## 如何避免重复消耗算力

SQLite 账本先对软件、输入、资源和运行模式生成唯一请求键，再写入提交意向。单一调度域内的重复请求只有首次能进入提交路径。若已知作业编号，重复调用直接返回已有编号。

如果 `sbatch` 超时，集群有可能已经接受了作业。此时保留提交意向并抛出
`UncertainSubmission`。重启后只能按确定性的作业名称查询 `sacct`。
没有唯一匹配就保持待核实状态，不会自动再发一次。部署时仍需宿主核对账户、时间范围、集群归属及调度器审计记录。这个原型按单站点、单账户的共享文件系统设计，不支持跨集群编号或作业数组。

## 作业结束后的判断

只采信编号和名称同时匹配的单条主作业记录。缺失记录、重复记录或退出码不可解析都返回未知。
只有 `COMPLETED` 且退出码和信号均为零才判调度成功。失败作业保留可用的局部证据。
回收时只读取软件白名单中的文件，固定第一次收据并拒绝后续文件变动。这里采用共享目录的相对路径和摘要，未实现 SSH 文件传输。

`ready_for_validation` 表示调度结束且文件齐全。进入 BO 前仍需专门的科学解析器核对实际求解器输出、身份、收敛证据及完整力–应变曲线。当前 [本地验收器](../carbonkylin/quality.py) 只接受本地模拟作业格式，不能直接把 Slurm 收据当作材料标签。参见 [拉伸执行器](TENSILE.md)。

## 离线验证

`python3 -m unittest discover -s tests -p 'test_hpc.py' -v` 对应 [测试文件](../tests/test_hpc.py)。命令响应由内存替身提供，SIF 文件仅为测试文本。覆盖工具权限、非法参数、镜像变更、输入变更、提交响应丢失、跨重启去重、非零退出、缺失文件和回收后篡改。测试不连接集群。
