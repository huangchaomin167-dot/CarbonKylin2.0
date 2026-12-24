"""Historical-data oracle, not a real DFTB calculation."""

from .domain import Candidate, Evaluation


class ReplayDFTB:
    mode = "historical_replay_unverified"
    identity_key = "historical_replay_v1"

    def __init__(self, results: dict[str, Evaluation]):
        self._results = results
        self.queried: list[str] = []

    def evaluate(self, candidates: list[Candidate], batch_id: str) -> list[Evaluation]:
        # Only selected candidates' labels leave this object.
        results = []
        for candidate in candidates:
            self.queried.append(candidate.candidate_id)
            results.append(self._results.get(candidate.candidate_id, Evaluation(candidate.candidate_id, "failed", error="no_historical_label")))
        return results
