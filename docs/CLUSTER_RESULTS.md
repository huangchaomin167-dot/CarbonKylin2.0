# 从集群收据到 Designer 的一条观测

这里补充 [统一算力服务](HPC.md) 回收后的科学验收。主界面的离线模拟仍沿用原有的本地验收器。
集群分支使用 [ClusterObservations](../carbonkylin/hpc/observations.py)，复用
[summarize_curve](../carbonkylin/quality.py) 的窗口定义。两种来源不会混写。

**汇报时可从一个反例开始。** Slurm 返回 `COMPLETED` 和 `0:0`，但第 17 步的几何优化未收敛。
此时算力网关可以交付文件，科学验收仍然返回 `needs_review`，Designer 收不到标签。
同样，退出失败、输入被替换、单位不符或丢失某一步都不能进入模型。

## 主机端调用

下列函数用于说明接口。调用方需要独立提供已审核的软件注册表、输入资料、站点网关和原始日志核验器。
仓库没有真实镜像、账号、调度命令执行器或生产核验器。

```python
from carbonkylin.hpc.observations import ClusterObservations, ReviewedInputs

def prepare_campaign(gateway, approved_directory, approved_fields, site_verifier):
    approved = ReviewedInputs(**approved_fields)
    approved.stage(gateway, approved_directory)
    client = ClusterObservations(gateway, approved, verify_raw=site_verifier)
    # 仅在宿主已授权一个作业及资源预算时调用一次。
    client.submit(cpus=2, minutes=30)
    return client

def check_once(client, accepted_by_key):
    outcome = client.advance()
    if outcome["bo_eligible"] is True and outcome["status"] == "accepted":
        row = outcome["observation"]
        assert row["simulation"] is False
        accepted_by_key.setdefault(row["key"], row)
    return outcome
```

宿主按外部预算定时调用 `check_once`，一次只查询一次状态。排队、运行或未知状态都不触发重新提交。
首次提交的响应丢失时，保留请求键并使用 `client.reconcile()` 做只读查账。若无法唯一确定原作业，交由人工核实。
同一分子变更资源、协议或审核记录会改变请求键，必须由上层账本单独批准。

## 输入审核与作业绑定

1. `ReviewedInputs` 固定候选编号、原始 SMILES、软件版本、镜像摘要、审核编号、两个锚点、轴、应变步长、步数、峰值规则及模拟标记。锚点按 GEN 从 1 编号。审核信息应取自主机信任的记录，不能由模型自行宣称通过。
2. `stage` 只从批准目录复制 `POSCAR`、`dftb_in.hsd`、`atom_map.json`，逐一核对事先批准的 SHA-256。映射表中 `gen_index` 与 `poscar_index` 都必须是 1 到原子总数的排列。原型目录需要补齐经过审核的映射表。不能只凭文件名把任意 POSCAR 配给另一条 SMILES。
3. 主机生成 `request.json`，将输入文件摘要和身份信息送入同一份请求。注册的软件输出白名单必须恰好匹配 `DRIVER_OUTPUTS`。
4. MCP 按顺序调用 `slurm.plan`、`slurm.submit`、`slurm.status`、`slurm.collect`。先核对计划中的资源和输入摘要，再提交。回收后按请求键核对作业编号、输入文件、软件、数据来源、状态、信号、退出码和每个输出文件摘要。

## 容器驱动器必须交付什么

约定镜像驱动程序从 `/input` 读取上述四个文件，向 `/output` 写出以下制品。

| 文件 | 内容与验收要求 |
| --- | --- |
| `result.json` | 结果版本、原始请求摘要、模拟标记、退出码、是否要求复核、单位、初始收敛证据和全曲线 |
| `steps.jsonl` | 每步一条，含 `point`、`exit_code`、`span_angstrom` 和 `geometry_sha256` |
| `final.gen` | 末步优化坐标，文件摘要与最后一步记录一致 |
| `solver.log` | 独立核验器可解析的原始求解日志，摘要与结果文件一致 |

以下为单步的格式示意。尖括号需要替换为实际摘要，记录中的数值为人工示例。

```json
{
  "schema": "ck.driver-result/1",
  "request_sha256": "<逐字节计算 request.json 的 SHA-256>",
  "solver_log_sha256": "<逐字节计算 solver.log 的 SHA-256>",
  "simulation": true,
  "exit_code": 0,
  "review_required": false,
  "units": {"force": "nN", "strain": "fraction", "length": "angstrom"},
  "initial": {"scc": true, "geometry": true, "reference_angstrom": 10.0},
  "points": [
    {"step": 1, "strain": 0.01, "force_nN": 1.0, "scc": true, "geometry": true}
  ]
}
```

验收器要求曲线按步号连续、应变与规定窗口一致、拉力有限、每步电子自洽和几何优化均收敛。逐步记录必须和汇总曲线一一对应，锚点间距与初始投影长度乘以 (1 + 应变) 的差不得超过 0.00001 Å。拉力和应变标签由验收器重新提取。末步出现最大值，即使与较早一步并列，也标记右端截断，并记录首次达到最大值的应变。所有情况都保留 `rupture_confirmed=false`。

## 发布规则

| 条件 | 返回内容 | 正式 BO |
| --- | --- | --- |
| 未结束或状态不明 | 仅状态和身份 | 禁止 |
| 调度失败、驱动器要求复核、缺证据或验收不通过 | `failed` 或 `needs_review`，保留可得收据 | 禁止 |
| 末步最大且采用默认 `review_boundary` | `needs_review`，保留截断标记 | 禁止 |
| 验收通过的模拟样本 | 仅 `demo_observation`，`simulation=true` | 禁止 |
| 通过站点独立核验的非模拟样本 | `observation` 携带候选、双目标、协议和来源 | 允许进入相同协议的数据分区 |

只有审核记录明确选择 `observed_window_max` 时，右端截断才可作为窗口内的观测量。若驱动器已要求复核，该策略也不会放行。
生产路径额外要求宿主注入 `verify_raw(request, outputs, receipt)`，其中 `outputs` 是文件名到原始字节的映射。
核验器必须独立解析求解日志、检查候选与协议、复算反力和单位并确认每步证据。缺失、报错或返回非真值均阻断发布。
软件和输入审核、真实站点核验器及正式样本库存储尚需部署方实现。

## 如何核对

运行 `python3 -m unittest discover -s tests -p 'test_cluster_observations.py' -v`。
[七项测试](../tests/test_cluster_observations.py) 使用模拟调度响应、合成数据和临时文件。
其中 `test_mismatched_scientific_evidence_is_quarantined` 分别注入 12 类错误，
包含篡改为 999 nN、非有限力、复核要求、错误单位、错位结构和缺行。
测试没有接入真实生产驱动器或提交超算任务。
