# DFTB–BO 原型源码

这里保存了旧版独立原型的 27 个 Python 源模块、原始依赖声明、8 个不依赖真实数据的测试模块，以及一个新增的配置隔离测试模块。它与主展示程序分开放置。主程序不自动装配这些远程工具，也不会因为打开页面而触发计算。

## 建议的代码阅读顺序

| 关注的问题 | 入口 |
| --- | --- |
| 谁规定轮次、候选批次和最大预算 | [Controller](src/dftb_bo/runner.py)、[运行契约](src/dftb_bo/domain.py) |
| 谁在调用 bo 和 dftb | [AgentSession 和 ToolBridge](src/dftb_bo/agent.py)、[脚本模型](src/dftb_bo/offline_model.py) |
| 如何隔离历史标签与新候选 | [历史划分](src/dftb_bo/seed_data.py)、[新数据入口](src/dftb_bo/live_data.py)、[历史回放](src/dftb_bo/replay.py) |
| 如何预测拉力、应变和选择下一批 | [分子特征与均值基线](src/dftb_bo/bo.py)、[随机森林采样](src/dftb_bo/rf_bo.py)、[高斯过程](src/dftb_bo/gp_bo.py) |
| 如何准备三维结构、核对审核记录 | [结构构建](src/dftb_bo/structure.py)、[制品准备](src/dftb_bo/prepared_inputs.py)、[提交前审核](src/dftb_bo/prepared_remote.py) |
| 如何防止重复提交、跟踪作业 | [远程后端与作业账本](src/dftb_bo/remote.py)、[控制器状态](src/dftb_bo/store.py) |
| 如何核验收敛、解释窗口右端最大值 | [收敛与曲线解析](src/dftb_bo/dftb_results.py)、[窗口指标](src/dftb_bo/window_closure.py)、[已完成作业](src/dftb_bo/completed_job.py) |
| 如何查看每轮改进和分布 | [报告生成](src/dftb_bo/report.py)、[轮次统计](src/dftb_bo/round_metrics.py)、[历史对照](src/dftb_bo/benchmark.py) |

原型的脚本模型按控制器状态选择下一步，不代表真实大模型自主决策。随机森林把树预测的分散程度作为启发式不确定性。报告中的超体积依赖参考点和观测口径，不能直接与主展示程序不同协议下的数值比较。窗口末步仍为最大值时，后续可能继续上升，不能据此宣布找到断裂峰。

## 与工作副本的区别

- 只保留代码。未打包运行目录、用户配置、科学模板、原始表格、历史曲线、凭据、实际作业记录、虚拟环境或笔记本。代码中的测试分子与调度器字符串来自合成夹具。
- 账号、分区、专用工作根目录及模板目录移除了默认值，必须显式提供。存储挂载点由部署环境的 `CK_DFTB_HOME_PREFIX` 独立限定，必须符合 `/<storage>/home` 的层级，未设置时拒绝读取远程配置。工作根目录仍须为该账号目录下的 `dftb_bo_runs`，模板须位于账号目录内且与运行目录分离。保留远端非符号链接、路径层级、审核记录、输入哈希和未知提交状态不得重提等约束。
- 清理了旧笔记本文件名和个人化报告用语。部分模块以源码摘要参与运行身份校验。遇到历史指纹不匹配时，应保留旧记录并检查版本，不能绕过校验继续旧任务。
- 保留了真正具备远程执行能力的实现。未提供可用远端配置，也未在此次整理中连接服务器。原型的某些查询和复核入口也会访问远程服务。离线展示请使用[只读适配器](../integration/legacy_dftb/README.md)，不要运行远程 CLI。

## 离线验证

在已有原型依赖及 Agent 扩展的 Python 3.11+ 环境中，从整个仓库根目录运行以下命令。它们仅加载本目录的源码和合成测试，不安装软件，不需要超算登录。

```sh
PYTHONPATH=prototype/src python3 -B -m unittest discover -s prototype/tests
PYTHONPATH=prototype/src python3 -B -m unittest integration.legacy_dftb.test_adapter
```

第一组覆盖特征、双目标选择、窗口验收、状态持久化、工具顺序与配置隔离。第二组在临时目录生成合成收据，用原型工具桥复现一次 BO → DFTB 回放 → BO 预测。测试通过只能说明这些离线行为符合契约，不能证明远端计算环境已经部署。
