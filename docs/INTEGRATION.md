# RhinoAI 风格的接入边界

[bridge.py](../carbonkylin/bridge.py) 是可独立测试的接入层。主程序可以读取能力目录。模型、MCP 服务、超算和实验设备均未接通。这里的工具名是 CarbonKylin2.0 的本地契约，接到其他系统前需要逐一映射。

## 模型可以提议什么

服务端依据计划账本确定运行、轮次、样品范围及当前角色。模型只能看到分配给本节点且已绑定的工具。模型提议包含调用 ID、工具名、参数和所需证据的引用，不能自行传入角色、轮次或授权。拒绝、执行失败和正常返回分别记录。正常返回只说明调用成功，科学结论仍需独立验收。

| 角色 | 工具示例 | 前置证据 | 可以交付的结果 |
| --- | --- | --- | --- |
| Scientist | draft_plan、compile_report | 目标或验收结论 | 任务计划、展示报告 |
| Researcher | find_sources、screen_chains | 计划及可追溯来源 | 来源目录、候选集合 |
| Designer | select_batch、append_labels | 候选池与历史，或已验收标签与历史 | 推荐批次、更新后的历史 |
| MonomerCompute | prepare_inputs、replay_job、inspect_job、request_review | 协议、候选批次或作业记录 | 输入清单、回放结果、检查摘要及复核记录 |
| Manufacturer | replay_sample | 实验授权与审核后的标签 | 本地样品记录 |
| Characterizer | read_measurement | 样品记录 | 测量值和单位 |
| Analyst | compare_results、summarize_round | 配对结果或更新后的历史 | 差异分析、轮次总结 |
| Evaluator | request_verdict | 复核证据与剩余预算 | 独立决策程序的结论 |

## 两次本地调用

在项目根目录的 Python 中执行以下代码。两个函数都在本地返回合成结果，所有提议由示例手写。生产系统需要用真实工具返回替换函数，用模型的工具调用替换提议。

```python
from carbonkylin.bridge import Assignment, ReplayGateway, Scope

def plan(args, inputs):
    return {"objective": inputs["goal"]["objective"], "mode": "simulation"}

def sources(args, inputs):
    return {"collection": args["source"], "demo_ids": ["synthetic-01"]}

gateway = ReplayGateway(
    Scope("demo", 1, "batch-A"),
    {"draft_plan": plan, "find_sources": sources},
    limit=4,
)
goal = gateway.attest("goal", {"objective": "maximize_force_and_strain"})
result = gateway.invoke(Assignment("Scientist", "plan"), {
    "call_id": "s1", "tool": "draft_plan",
    "arguments": {}, "refs": {"goal": goal},
})
assert result["status"] == "returned"
next_result = gateway.invoke(Assignment("Researcher", "research"), {
    "call_id": "r1", "tool": "find_sources",
    "arguments": {"source": "both"}, "refs": {"plan": result["ref"]},
})
assert next_result["payload"]["demo_ids"] == ["synthetic-01"]
print(gateway.trace())
```

按事件中的调用 ID 串接模型提议、实际派发和工具返回，再通过返回引用追踪下游输入。相同调用 ID 和完全相同内容会重放缓存结果，内容改变会遭拒。失败也缓存，宿主必须另行决定是否允许新的调用。已通过身份检查的新提议消耗预算，网关不会自行重试或提交新作业。

## 接入生产系统时的职责分界

1. **平台身份与授权**。宿主从会话和账本生成 Scope 和 Assignment，在模型可见范围以外保管权限。每次切换轮次或样品都创建独立网关，复核后再导入跨轮历史。工具目录仅描述能力，不能授予权限。
2. **可信证据**。宿主先校验结构、参数、曲线、单位和样品关联，再通过 attest 导入获准的标签。复核记录可以表达失败，不能代替 approved_labels。lab_approval 也只能由受信系统导入，不能从模型文字推断。摘要用于标识内容，不能证明来源真实。
3. **真实工具**。本地回调是受信任代码，网关不提供沙箱。生产部署需在服务端单独实现鉴权、受限参数映射、持久幂等键、超时、授权撤销及作业对账。切勿直接将模型参数拼进命令或执行任意 URL。设备授权与计算授权分别审核。
4. **状态与验收**。本示例单线程、内存级去重，不保证重启后幂等。生产环境应把实际调用和事件事务化落库，将模型消息 ID、响应 ID、调用 ID 与工具回执关联。宿主独立决定节点是否完成，模型的文字结论无法改变任务状态。不要将此演示轨迹当作真实 LLM 决策数据。

独立验收命令为 `python3 -B -m unittest discover -s tests -p test_bridge.py -v`。
