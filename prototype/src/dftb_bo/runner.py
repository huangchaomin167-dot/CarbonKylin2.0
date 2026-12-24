"""A constrained two-tool loop. Each advance performs at most one batch poll."""

from dataclasses import asdict
import hashlib
import json
import random
from typing import Protocol
import uuid

from .domain import Candidate, Evaluation, Observation, Recommendation, RunConfig
from .store import StateStore


class DFTBTool(Protocol):
    mode: str
    identity_key: str

    def evaluate(self, candidates: list[Candidate], batch_id: str) -> list[Evaluation]:
        """Return terminal results available now. Empty/partial means still pending.

        Implementations must reconcile an existing batch_id, never resubmit it
        blindly. Submission uncertainty must raise, not become a failed result.
        """
        ...


class Controller:
    def __init__(self, candidates: list[Candidate], config: RunConfig, store: StateStore, bo, dftb: DFTBTool, source_sha256: str,
                 *, initial_observations: list[Observation] | None = None, initial_excluded=(),
                 terminal_recommendation: bool = False):
        if type(terminal_recommendation) is not bool:
            raise ValueError("terminal_recommendation must be boolean")
        self.candidates = {c.candidate_id: c for c in candidates}
        if len(self.candidates) != len(candidates) or not candidates:
            raise ValueError("Candidate IDs must be unique and nonempty")
        backend_identity = getattr(dftb, "identity_key", None)
        if not isinstance(backend_identity, str) or not backend_identity.strip():
            raise ValueError("DFTB backend must provide a nonempty configuration/protocol identity_key")
        self.initial_observations = sorted(initial_observations or [], key=lambda o: o.candidate_id)
        observed_ids = {o.candidate_id for o in self.initial_observations}
        self.initial_excluded = set(initial_excluded) | observed_ids
        if len(observed_ids) != len(self.initial_observations):
            raise ValueError("Initial observation IDs must be unique")
        if not self.initial_excluded <= self.candidates.keys():
            raise ValueError("Initial observations/exclusions must belong to the candidate pool")
        if any(o.peak_force <= 0 or o.strain < 0 for o in self.initial_observations):
            raise ValueError("Initial labels must pass the historical quality policy")
        self.config, self.store, self.bo, self.dftb = config, store, bo, dftb
        self.terminal_recommendation = terminal_recommendation
        self.identity = json.loads(json.dumps({
            "config": asdict(config), "source_sha256": source_sha256,
            "mode": dftb.mode, "candidates": [asdict(c) for c in candidates],
            "backend_identity": backend_identity,
        }))
        # Preserve identities of existing runs that start without history.
        if self.initial_excluded:
            self.identity.update(initial_observations=[asdict(o) for o in self.initial_observations],
                                 initial_excluded=sorted(self.initial_excluded))
        if terminal_recommendation:
            self.identity["terminal_recommendation"] = True
        bo_identity = getattr(bo, "identity_key", None)
        if bo_identity is not None:
            if not isinstance(bo_identity, str) or not bo_identity.strip():
                raise ValueError("BO identity_key must be a nonempty string when provided")
            self.identity.update(bo_identity=bo_identity, bo_protocol=getattr(bo, "metadata", {}))
            self.identity = json.loads(json.dumps(self.identity, allow_nan=False))
        self.identity_hash = hashlib.sha256(json.dumps(self.identity, sort_keys=True).encode()).hexdigest()

    def _load(self):
        state = self.store.load()
        if state:
            if state["identity_hash"] != self.identity_hash:
                raise ValueError("Run config, source, candidates or backend changed; use a new run directory")
            return state
        state = {"schema_version": 1, "run_id": uuid.uuid4().hex, "identity_hash": self.identity_hash,
                 "identity": self.identity, "status": "running", "stop_reason": None, "next_round": 0,
                 "pending": None, "evaluations": [], "history": [], "stale_rounds": 0}
        if self.initial_excluded:
            from .bo import hypervolume
            state.update(initial_observations=[asdict(o) for o in self.initial_observations],
                         initial_excluded=sorted(self.initial_excluded), next_round=1)
            state["history"].append({"round": 0, "batch_size": 0, "submitted": 0,
                                     "successful": len(self.initial_observations), "failed": 0,
                                     "historical_successful": len(self.initial_observations), "new_successful": 0,
                                     "hypervolume": hypervolume([(o.peak_force, o.strain) for o in self.initial_observations], self.config.reference),
                                     "best_force": max((o.peak_force for o in self.initial_observations), default=None)})
        self.store.save(state, "initialized")
        return state

    def snapshot(self) -> dict:
        with self.store.locked():
            return self._load()

    @staticmethod
    def _round_argument(expected_round):
        if type(expected_round) is not int or expected_round < 0:
            raise ValueError("expected_round must be a nonnegative integer")

    def plan_bo(self, expected_round: int, batch_size: int | None = None) -> dict:
        """Recommend and persist, but never submit/poll DFTB. Repeats are inert."""
        self._round_argument(expected_round)
        if batch_size is not None and (type(batch_size) is not int or not 1 <= batch_size <= self.config.size_for_round(expected_round)):
            raise ValueError("batch_size must be within the configured per-round ceiling")
        with self.store.locked():
            state = self._load()
            if expected_round == 0 or expected_round != state["next_round"]:
                raise ValueError("BO requires the current post-initial round; finish DFTB first")
            if state["pending"] is not None:
                # A replay of a plan must not silently replace its candidates.
                if batch_size is not None and batch_size != state["pending"].get("requested_batch_size", batch_size):
                    raise ValueError("A pending batch is immutable")
                return state
            return self._plan(state, batch_size)

    def run_dftb(self, expected_round: int, batch_id: str | None = None) -> dict:
        """Evaluate only the named batch; round zero may create the seed batch."""
        self._round_argument(expected_round)
        with self.store.locked():
            state = self._load()
            expected_id = f'{state["run_id"]}_r{expected_round:04d}'
            if batch_id != expected_id and not (expected_round == 0 and batch_id is None):
                raise ValueError("dftb requires the exact batch_id returned by bo")
            if expected_round < state["next_round"]:
                return state  # Retry of a completed call, never the next batch.
            if expected_round != state["next_round"]:
                raise ValueError("Requested round is not current")
            if state["pending"] is None:
                if expected_round != 0:
                    raise ValueError("Run bo before submitting this DFTB round")
                state = self._plan(state)
            return self._evaluate(state)

    def advance(self) -> dict:
        """Original deterministic entry point, retaining one-lock behavior."""
        with self.store.locked():
            return self._evaluate(self._plan(self._load()))

    def _plan(self, state: dict, batch_size: int | None = None) -> dict:
        if state["status"] == "stopped" or state["pending"] is not None:
            return state
        observations = [*self.initial_observations,
                        *(Observation(**x["observation"]) for x in state["evaluations"] if x["observation"])]
        attempted = {x["candidate_id"] for x in state["evaluations"]}
        excluded = attempted | self.initial_excluded
        reason = None
        if len(attempted) >= self.config.max_evaluations:
            reason = "max_evaluations"
        elif state["next_round"] > self.config.max_rounds:
            reason = "max_rounds"
        elif state["stale_rounds"] >= self.config.patience:
            reason = "patience"
        elif len(excluded) == len(self.candidates):
            reason = "candidate_pool_exhausted"
        if reason:
            # A budget-limited demonstration can run BO once more *without*
            # planning or submitting the next DFTB batch. This is a forecast,
            # not evidence of convergence or permission for another job.
            if (self.terminal_recommendation and reason in {"max_evaluations", "max_rounds"}
                    and any(x["observation"] for x in state["evaluations"])
                    and len(excluded) < len(self.candidates)):
                size = min(self.config.size_for_round(state["next_round"]), len(self.candidates) - len(excluded))
                seed = (self.config.seed + state["next_round"]) % (2**32)
                if self.config.strategy == "random":
                    available = sorted(set(self.candidates) - excluded)
                    random.Random(seed).shuffle(available)
                    selected = [Recommendation(cid, 0.0) for cid in available[:size]]
                else:
                    selected = self.bo.recommend(list(self.candidates.values()), observations, excluded,
                                                 size, seed, self.config.reference)
                ids = [r.candidate_id for r in selected]
                if not ids or len(ids) > size or len(set(ids)) != len(ids) or not set(ids) <= set(self.candidates) - excluded:
                    raise ValueError("Terminal BO returned invalid recommendations")
                state["terminal_recommendations"] = [asdict(r) for r in selected]
                state["terminal_recommendation_round"] = state["next_round"]
            state.update(status="stopped", stop_reason=reason)
            self.store.save(state, "stopped")
            return state
        requested = batch_size if batch_size is not None else self.config.size_for_round(state["next_round"])
        size = min(requested, self.config.max_evaluations - len(attempted))
        seed = (self.config.seed + state["next_round"]) % (2**32)
        if not observations or self.config.strategy == "random":
            available = sorted(set(self.candidates) - excluded)
            random.Random(seed).shuffle(available)
            selected = [Recommendation(cid, 0.0) for cid in available[:size]]
        else:
            selected = self.bo.recommend(list(self.candidates.values()), observations, excluded, size, seed, self.config.reference)
        ids = [r.candidate_id for r in selected]
        if not ids or len(set(ids)) != len(ids) or len(ids) > size or not set(ids) <= set(self.candidates) - excluded:
            raise ValueError("BO returned an invalid/empty batch")
        state["pending"] = {"batch_id": f'{state["run_id"]}_r{state["next_round"]:04d}',
                            "round": state["next_round"], "candidate_ids": ids,
                            "requested_batch_size": requested,
                            "recommendations": [asdict(r) for r in selected]}
        # The exact candidates are durable BEFORE any external call.
        self.store.save(state, "batch_planned")
        return state

    def _evaluate(self, state: dict) -> dict:
        from .bo import hypervolume

        if state["status"] == "stopped":
            return state
        pending = state["pending"]
        if pending is None:
            raise ValueError("No batch is planned")
        current_done = {x["candidate_id"] for x in state["evaluations"]}
        todo = [self.candidates[cid] for cid in pending["candidate_ids"] if cid not in current_done]
        results = self.dftb.evaluate(todo, pending["batch_id"])
        ids = [r.candidate_id for r in results]
        if len(ids) != len(set(ids)) or not set(ids) <= {c.candidate_id for c in todo}:
            raise ValueError("DFTB returned duplicate or unexpected candidates")
        state["evaluations"].extend(dict(asdict(r), round=pending["round"], batch_id=pending["batch_id"]) for r in results)
        current_done.update(ids)
        if not set(pending["candidate_ids"]) <= current_done:
            self.store.save(state, "batch_waiting")
            return state
        new_observed = [x["observation"] for x in state["evaluations"] if x["observation"]]
        observed = [*state.get("initial_observations", []), *new_observed]
        metric = hypervolume([(o["peak_force"], o["strain"]) for o in observed], self.config.reference)
        previous = state["history"][-1]["hypervolume"] if state["history"] else 0.0
        successes = sum(x["status"] == "succeeded" and x["round"] == pending["round"] for x in state["evaluations"])
        if pending["round"] > 0 and successes:
            state["stale_rounds"] = state["stale_rounds"] + 1 if metric - previous <= self.config.epsilon else 0
        state["history"].append({"round": pending["round"], "batch_size": len(pending["candidate_ids"]),
                                 "submitted": len(state["evaluations"]), "successful": len(observed),
                                 "failed": len(state["evaluations"]) - len(new_observed), "hypervolume": metric,
                                 "best_force": max((o["peak_force"] for o in observed), default=None)})
        if self.initial_excluded:
            state["history"][-1].update(historical_successful=len(self.initial_observations), new_successful=len(new_observed))
        state["next_round"] += 1
        state["pending"] = None
        self.store.save(state, "batch_completed")
        return state
