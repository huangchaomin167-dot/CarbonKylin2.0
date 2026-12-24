"""A tiny, inspectable knowledge graph. All reference records are synthetic.

Sources are linked, versioned statements for demonstrating retrieval and
constraint intersection. They are NOT publications, verified chemistry,
or endorsements of a synthesis route.
"""

from dataclasses import asdict, dataclass
from typing import Iterable

from .bo import chain_key


@dataclass(frozen=True)
class Reference:
    ref: str
    title: str
    rule: str
    keywords: tuple


ARTICLES = (
    Reference("DEMO-LIT-01", "示例资料 · 双端基筛选", "两端限 N 或 O，中间仅保留碳链",
              ("端基", "单体", "拉伸")),
    Reference("DEMO-KG-02", "示例图谱 · 结构空间", "碳链长度从 2 到 10，正反向只保留一项",
              ("单体", "结构", "候选")),
    Reference("DEMO-SOP-03", "演示协议 · 性能口径", "90 步内取最大拉力，末步同为最大值则标记截断",
              ("应变", "拉力", "窗口", "性能")),
)

EDGES = (
    ("hydroxy_amino_chains", "constrained_by", "DEMO-LIT-01"),
    ("hydroxy_amino_chains", "constrained_by", "DEMO-KG-02"),
    ("hydroxy_amino_chains", "evaluated_by", "tensile_window"),
    ("tensile_window", "defined_by", "DEMO-SOP-03"),
    ("tensile_window", "outputs", "peak_force_nN"),
    ("tensile_window", "outputs", "strain"),
)

# Intentionally small, fictional seed panel. No laboratory or HPC records.
SEEDS = (
    ("NCCN", 3.82, 0.90),
    ("OCCCO", 4.16, 0.90),
    ("NCCCO", 4.73, 0.39),
    ("NCCCCN", 4.28, 0.90),
    ("OCCCCCO", 3.91, 0.90),
    ("NCCCCCCO", 5.81, 0.36),
)


def history():
    return [
        {"id": f"H-{i:02d}", "smiles": smiles, "peak_force_nN": force,
         "strain": strain, "right_censored": strain == 0.9, "bo_eligible": True,
         "origin": "synthetic_seed", "protocol_id": "x-90-001"}
        for i, (smiles, force, strain) in enumerate(SEEDS, 1)
    ]


class KnowledgeGraph:
    def __init__(self, edges=EDGES, references=ARTICLES):
        self.edges = tuple(edges)
        self.references = {source.ref: source for source in references}

    def retrieve(self, goal: str, root: str, depth: int = 2):
        """Reachability is mandatory. Keyword overlap changes ordering only."""
        seen = {root}
        paths = {root: []}
        for _ in range(depth):
            frontier = list(seen)
            for source, relation, dest in self.edges:
                if source in frontier and dest not in seen:
                    seen.add(dest)
                    paths[dest] = paths[source] + [[source, relation, dest]]
        hits = []
        for ref, doc in self.references.items():
            if ref in seen:
                score = sum(token in goal for token in doc.keywords)
                hits.append({**asdict(doc), "score": score, "path": paths[ref],
                             "synthetic": True, "revision": 1})
        return sorted(hits, key=lambda h: (-h["score"], h["ref"]))


class Researcher:
    def __init__(self, graph=None):
        self.graph = graph or KnowledgeGraph()

    @staticmethod
    def screen(smiles: str):
        if not isinstance(smiles, str) or len(smiles) < 4:
            return "长度不足"
        if smiles[0] not in "NO" or smiles[-1] not in "NO":
            return "端基不符"
        if set(smiles[1:-1]) != {"C"}:
            return "演示仅支持无支链碳骨架"
        if len(smiles) - 2 > 10:
            return "碳链超出示例范围"
        return None

    def assemble(self, plan, previous, supplied: Iterable[str] = None):
        refs = self.graph.retrieve(plan["config"]["goal"], plan["candidate_family"])
        required = {doc.ref for doc in ARTICLES}
        if {hit["ref"] for hit in refs} != required:
            raise ValueError("结构或协议证据缺失，不能生成候选")
        if supplied is None:
            supplied = (l + "C" * size + r for size in range(2, 11)
                        for l, r in ("NN", "NO", "OO"))
        seen = {chain_key(row["smiles"]) for row in previous}
        pool, excluded = [], []
        for index, smiles in enumerate(supplied, 1):
            reason = self.screen(smiles)
            if not reason and chain_key(smiles) in seen:
                reason = "已有观测或结构重复"
            if reason:
                excluded.append({"smiles": smiles, "reason": reason})
                continue
            seen.add(chain_key(smiles))
            pool.append({"id": f"M-{index:03d}", "smiles": smiles,
                         "sources": sorted(required)})
        return {"sources": refs, "candidates": pool, "excluded": excluded}
