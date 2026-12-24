# 验证记录

本次验证以代码和组件为范围，没有启动整个平台，没有发起模型请求、集群作业或设备实验。没有用科研数据替换测试夹具。

| 项目 | 本次结果 | 检查内容 |
|---|---:|---|
| 扩展核心 | 84 项通过 | 候选、BO、曲线、样品、证据审计、MCP、Slurm 替身、拉伸执行器、预览 API |
| 既有原型脱敏副本 | 53 项通过 | 随机森林与其他策略、控制器、收敛、作业状态和配置隔离 |
| 旧原型接入 | 8 项通过 | 合成收据、RF 工具回放、集群适配、单作业预算、未知状态和隔离 |
| RhinoAI 宿主 | 9 项通过 | 真实宿主的计划编译与门控、工具白名单、回传字段、权限与路由。数据库调用使用替身 |
| 前端 | 类型检查通过 | 宿主 React 项目接入前和接入后均通过 TypeScript 检查。另用 DOM 测试夹具检查静态视图和面板交互 |

## 如何复查

以下命令均从本仓库根目录执行。前一组只需要 Python 标准库。

```bash
python3 -B -m unittest discover -s tests
```

在已具备原型依赖的 Python 3.11+ 环境使用下面的命令。使用本仓库内的原型源码，避免误用另一份安装。

```bash
PYTHONPATH=prototype/src python -B -m unittest discover -s prototype/tests
PYTHONPATH=prototype/src python -B -m unittest discover -s integration/legacy_dftb
```

已接入的 RhinoAI 工作副本可在宿主依赖环境检查。RHINO 指向宿主根目录。

```bash
PYTHONPATH="$RHINO/backend" "$RHINO/backend/.venv/bin/python" -B -m unittest integration.test_host
(cd "$RHINO/frontend" && node node_modules/typescript/bin/tsc -p tsconfig.app.json --noEmit)
```

## 明确未验证的部分

- 生产环境的用户登录、数据库、真实模型委派、跨进程存储、作业恢复及端到端网页路径。
- 真实镜像中的 DFTB 参数、真实求解器和材料协议、Slurm 站点配置及计算节点的 Apptainer 环境。
- 实际文献检索质量、化学可合成性、设备执行、宏观材料指标及模拟到实验的一致性。
- 真实科学数据上的算法优劣和统计显著性。历史原型的一次真实闭环不能证明新平台的性能。

合成示例和验收脚本的用途是检查接口与行为。发布前应在隔离的预生产环境中补充授权、数据质量、真实工具链和异常恢复的独立验收。
