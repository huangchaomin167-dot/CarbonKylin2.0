"""Compose bounded local preparation with the existing budgeted remote tool.

Draft structures are never silently promoted to reviewed scientific inputs.
The review file may acquire new entries between batches; generated file hashes
and the named generation protocol remain fixed for each cached candidate.
"""

import hashlib
import json
from pathlib import Path

from .domain import Candidate, Evaluation
from .inputs import load_structure_manifest
from .prepared_inputs import prepare_candidate
from .structure import PROTOCOL_ID


class StructureReviewRequired(RuntimeError):
    """Preparation succeeded, but its explicit scientific review is absent."""


class PreparedRemoteDFTB:
    mode = 'remote_dftb'

    def __init__(self, remote, structure_root: Path, review_manifest: Path | None,
                 seed=42, max_attempts=3, timeout_seconds=120):
        self.remote = remote
        self.structure_root = Path(structure_root).absolute()
        self.review_manifest = Path(review_manifest).absolute() if review_manifest is not None else None
        self.seed, self.max_attempts, self.timeout_seconds = seed, max_attempts, timeout_seconds

    @property
    def identity_key(self):
        settings = dict(remote=self.remote.identity_key, protocol=PROTOCOL_ID,
                        root=str(self.structure_root), review_manifest=str(self.review_manifest),
                        seed=self.seed, max_attempts=self.max_attempts, timeout_seconds=self.timeout_seconds)
        for name in ('prepared_remote.py', 'prepared_inputs.py', 'preparation.py', 'structure.py'):
            settings[name] = hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
        return 'prepared-remote:' + hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()

    def evaluate(self, candidates: list[Candidate], batch_id: str) -> list[Evaluation]:
        if len({c.candidate_id for c in candidates}) != len(candidates):
            raise ValueError('Duplicate candidates in preparation batch')
        failures, ready, generated = [], [], {}
        for candidate in candidates:
            result = prepare_candidate(candidate, self.structure_root, self.seed,
                                       self.max_attempts, self.timeout_seconds)
            if result['status'] == 'failed':
                failures.append(Evaluation(candidate.candidate_id, 'failed',
                                           error='structure_preparation: ' + result.get('error', 'rejected')))
            elif result['status'] == 'generated':
                ready.append(candidate)
                generated[candidate.candidate_id] = Path(result['manifest_path'])
            else:
                raise ValueError('Unexpected structure preparation state')
        if not ready:
            return failures
        if self.review_manifest is None or not self.review_manifest.is_file():
            raise StructureReviewRequired('Generated structures require a review manifest; no job submitted')
        review = json.loads(self.review_manifest.read_text())
        if review.get('protocol_id') != PROTOCOL_ID:
            raise ValueError('Review must name the exact generation protocol')
        try:
            mapping = load_structure_manifest(self.review_manifest, ready)
        except ValueError as exc:
            raise StructureReviewRequired('Generated structures are missing valid scientific review; no job submitted') from exc
        # An approval cannot substitute some other structure under the same ID.
        for candidate in ready:
            manifest = generated[candidate.candidate_id]
            document = json.loads(manifest.read_text())
            if document.get('protocol_id') != PROTOCOL_ID or document.get('status') != 'generated':
                raise ValueError('Prepared manifest protocol/status changed')
            entries = document['entries']
            if len(entries) != 1 or entries[0]['candidate_id'] != candidate.candidate_id:
                raise ValueError('Prepared manifest identity changed')
            expected = (manifest.parent / entries[0]['poscar_path']).resolve()
            if mapping[candidate.candidate_id] != expected:
                raise ValueError('Reviewed path must be the generated POSCAR')
            if hashlib.sha256(expected.read_bytes()).hexdigest() != entries[0]['sha256']:
                raise ValueError('Generated POSCAR changed')
        self.remote.structure_paths.update(mapping)
        return failures + self.remote.evaluate(ready, batch_id)
