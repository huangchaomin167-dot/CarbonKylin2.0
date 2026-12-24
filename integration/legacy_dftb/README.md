# 已有 DFTB 工具接入与只读回放

这个适配器处理一类特定历史记录。原作业的最大值出现在第 90 个拉伸步，最初按断裂峰值规则进入待审，随后经单独复核生成了窗口最大值收据。回放保留原判定，只在临时账本内按新口径验证一次推荐与反馈。所有测试数据都是运行时生成的合成样例。

## 两个接口

- `inspect_receipt(receipt, curve_text=None)` 只用标准库，核对作业身份和退出状态、收据中的收敛计数、90 个应变位置、数值和截断状态。如果同时提供原始曲线文本，还会比对 SHA-256 和全部点。仅凭这一步无法获得正式入模资格。
- `replay_completed(source_dir, receipt_path, curve_path=None)` 使用已装配的原型环境。它读取本机受信任目录中的 `state.json`、`agent_trace.json`、`remote.sqlite` 以及单独的窗口收据。返回窗口观测摘要、工具顺序、回放新增观测数、前后超体积和终末预测。源文件不修改，不向新系统的正式历史写入观测。

完整回放需在已提供 `dftb_bo` 和其 Agent 依赖的 Python 3.11+ 环境中运行。请保留与历史记录一致的 BO 实现和依赖版本。实现身份不一致时停止，不覆盖历史指纹。不要把生产数据、配置或密钥放入仓库。

```python
from integration.legacy_dftb.adapter import replay_completed

def local_review(source_dir, receipt_path, curve_path=None):
    result = replay_completed(source_dir, receipt_path, curve_path)
    assert result["tool_trace"] == ["bo", "dftb", "bo"]
    assert result["next_dftb_submitted"] is False
    return result["observation"], result["next_prediction"]
```

## 三次调用的证据

1. 原型的 `Controller` 从历史观测、已排除集合、原随机种子和 RF 策略重建推荐。第一次 `ToolBridge.bo` 必须选中收据中的同一候选。
2. `ToolBridge.dftb` 使用第一步返回的确切批次号。此处后端固定为 `VerifiedCompletedJobDFTB`，只返回已核对的观测。不得将这一调用记为新提交或新的 DFTB 模拟。
3. 临时账本纳入该观测，第二次 `ToolBridge.bo` 在预算耗尽时只预测。逐项核对候选身份、采集分数、预测拉力及应变，不发起下一批。一次超体积持平不能证明收敛。

该接入直接调用 `AgentSession` 内部使用的工具桥，由本地代码安排三次调用，不启动 LLM。远程场景的 `PreparedRemoteDFTB` 还涉及结构生成、审核清单、文件哈希及远端传输。回放不实例化这一后端，也不提供远程地址、命令或提交开关。

## 证据的边界

应变采用小数，拉力采用 nN。对于并列最大值，取第一次达到最大值时的应变，若最后一点同样达到最大值则标为右截断。右截断只能说明窗口没有覆盖可确认的后续下降过程。内部最大值也不能单独证明断裂。原型的特定历史后端只支持首次最大值在末步的情形，因此并列峰和内部峰可以检查，但不会经此后端入模。

收据中只有初始收敛标志和收敛总数，适配器无法复验各步电子自洽与几何优化日志，不会重新查询调度器。缺失原始曲线时 `raw_curve_hash_checked` 为假。完整回放依赖本地来源可信，文件摘要无法独自证明来源真实性。输出中的 `bo_eligible` 始终为假，`accepted_in_isolated_replay_only` 专指临时账本内的验收。

在仓库根目录执行 `python3 -B -m unittest integration.legacy_dftb.test_adapter -v`。未装原型时只运行四个标准库检查。第五个测试使用真实原型的 RF、控制器和工具桥处理合成记录，并验证源目录逐字节未改变和篡改预测会被拒绝。

## 另一条路径：受控的集群单步接入

[cluster_backend.py](cluster_backend.py) 单独定义了符合原型 DFTBTool 协议的 ReviewedClusterBackend。它不在默认演示或只读回放中启用。宿主先用 ReviewedInputs.stage 核验并暂存审核过的文件，再按候选 ID 构建 ClusterObservations，并绑定现场提供的原始日志验证函数。生产环境还必须固定同一持久化网关、分区、资源限制和镜像版本。

宿主以 `make_bo("rf_mc_hvi")`、已审核且口径一致的历史观测、持久化 StateStore、该后端和 `terminal_recommendation=True` 构建原型 Controller。单次评估上限为 1，单次调用 `one_action(controller)` 最多执行一个工具。第一次只推荐，在确认推荐与审核输入一致后由宿主显式授权。下一次才可提交，随后每次只查询一次。未知状态应暂停并核对原有意图，不能更换工作目录或重新分配预算。网关持久化幂等键，原型账本保存候选和轮次。

待审和失败返回空观测，模拟数据无法进入正式训练。通过校验的结果才转换为原型 Observation。预算用尽后 BO 输出终末预测，后续没有自动提交。该接口只做了替身边界测试，没有实际运行 Slurm、分子求解器或在线闭环。
