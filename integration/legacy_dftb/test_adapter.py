"""Only synthetic, transient fixtures. Never read a private run or contact a cluster."""

from dataclasses import asdict
import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from integration.legacy_dftb.adapter import inspect_receipt, replay_completed


def fixture():
    points = [[i / 100, i / 20] for i in range(1, 91)]
    text = "".join(f"{x} {y}\n" for x, y in points)
    return {
        "metric_protocol": "observed_window_max_v1",
        "candidate_id": "demo", "job_id": "synthetic-job",
        "slurm": {"job_id": "synthetic-job", "state": "COMPLETED", "exit_code": "0:0"},
        "status": "BO_DFTB_BO_observed_window_closed",
        "original_run_id": "demo-run", "initial_converged": True, "converged_steps": 90,
        "curve_points": points, "curve_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "right_censored": True, "rupture_peak_confirmed": False,
        "observation": {"candidate_id": "demo", "peak_force": 4.5, "strain": 0.9,
                        "source": "remote_dftb_observed_window_max_right_censored"},
        "next_dftb_submitted": False,
    }, text


class InspectionTests(unittest.TestCase):
    def test_digest_status(self):
        receipt, text = fixture()
        self.assertFalse(inspect_receipt(receipt)["raw_curve_hash_checked"])
        verified = inspect_receipt(receipt, text)
        self.assertTrue(verified["raw_curve_hash_checked"])
        self.assertFalse(verified["bo_eligible"])
        with self.assertRaises(ValueError):
            inspect_receipt(receipt, text + "\n")

    def test_endpoint_tie_is_censored_with_earliest_argmax(self):
        receipt, _ = fixture()
        receipt["curve_points"][1][1] = 4.5
        receipt["observation"]["strain"] = 0.02
        self.assertTrue(inspect_receipt(receipt)["right_censored"])
        receipt["right_censored"] = False
        with self.assertRaises(ValueError):
            inspect_receipt(receipt)

    def test_interior_is_not_a_rupture_claim(self):
        receipt, _ = fixture()
        receipt["curve_points"][1][1] = 8.0
        receipt["observation"].update(peak_force=8.0, strain=0.02)
        receipt["right_censored"] = False
        self.assertFalse(inspect_receipt(receipt)["rupture_peak_confirmed"])

    def test_rejects_bad_evidence(self):
        for modify in (
            lambda r: r["curve_points"].pop(),
            lambda r: r["curve_points"][0].__setitem__(1, float("nan")),
            lambda r: r["slurm"].update(exit_code="1:0"),
            lambda r: r.update(initial_converged=False),
            lambda r: r.update(converged_steps=89),
            lambda r: r.update(job_id="different"),
            lambda r: r["observation"].update(peak_force=999),
            lambda r: r.update(rupture_peak_confirmed=True),
        ):
            receipt, _ = fixture()
            modify(receipt)
            with self.assertRaises(ValueError):
                inspect_receipt(receipt)


def _write_fixture(root):
    """Build a synthetic stopped run using the installed RF implementation."""
    from dftb_bo.bo import hypervolume, make_bo
    from dftb_bo.domain import Candidate, Observation, RunConfig

    bo = make_bo("rf_mc_hvi")
    cfg = RunConfig(batch_sizes=(1,), max_rounds=1, max_evaluations=1,
                    strategy="rf_mc_hvi", reference=(0.0, 0.0))
    candidates = [Candidate(f"s{i}", chain) for i, chain in enumerate(("CC", "OC", "CCN", "NCCN"))]
    known = [Observation("s0", 1.1, 0.1, "synthetic"), Observation("s1", 2.0, 0.2, "synthetic")]
    excluded = {"s0", "s1"}
    selected = bo.recommend(candidates, known, excluded, 1, cfg.seed + 1, cfg.reference)[0].candidate_id
    receipt, text = fixture()
    receipt["candidate_id"] = receipt["observation"]["candidate_id"] = selected
    updated = known + [Observation(**receipt["observation"])]
    forecast = bo.recommend(candidates, updated, excluded | {selected}, 1, cfg.seed + 2, cfg.reference)

    def hv(items):
        return hypervolume([(o.peak_force, o.strain) for o in items], cfg.reference)

    receipt.update(reference=cfg.reference, historical_observations=len(known),
                   hypervolume_before=hv(known), hypervolume_after=hv(updated),
                   next_bo_seed=cfg.seed + 2, next_recommendations=[asdict(forecast[0])])
    identity = dict(config=asdict(cfg), bo_identity=bo.identity_key, mode="remote_dftb",
                    candidates=list(map(asdict, candidates)), initial_excluded=sorted(excluded),
                    initial_observations=list(map(asdict, known)))
    error = "needs_review: peak reaches the final deformation step"
    outcome = dict(candidate_id=selected, job_id=receipt["job_id"], observation=None,
                   error=error, status="failed", round=1)
    state = dict(run_id=receipt["original_run_id"], status="stopped", pending=None,
                 identity=identity, initial_observations=identity["initial_observations"],
                 initial_excluded=sorted(excluded), evaluations=[outcome],
                 identity_hash=hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest())
    trace = dict(run_id=state["run_id"], invocations=[{"tool_trace": [{"tool": "bo"}, {"tool": "dftb"}]}])
    for name, obj in (("state", state), ("agent_trace", trace), ("receipt", receipt)):
        (root / (name + ".json")).write_text(json.dumps(obj), encoding="utf-8")
    (root / "curve.txt").write_text(text, encoding="utf-8")
    journal = dict(job_id=outcome["job_id"], candidate_id=selected, status="terminal",
                   attempted=True, result=outcome)
    db = sqlite3.connect(root / "remote.sqlite")
    try:
        db.execute("CREATE TABLE jobs (data TEXT)")
        db.execute("INSERT INTO jobs VALUES (?)", (json.dumps(journal),))
        db.commit()
    finally:
        db.close()


@unittest.skipUnless(find_spec("dftb_bo") is not None, "optional prototype not installed")
class NativeToolTests(unittest.TestCase):
    def test_three_native_tool_calls_leave_source_unchanged(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            _write_fixture(root)
            before = {p.name: p.read_bytes() for p in root.iterdir()}
            result = replay_completed(root, root / "receipt.json", root / "curve.txt")
            self.assertEqual(result["tool_trace"], ["bo", "dftb", "bo"])
            self.assertEqual(result["new_remote_jobs"], 0)
            self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir()})
            self.assertFalse(result["next_dftb_submitted"])
            self.assertNotIn("synthetic-job", json.dumps(result))
            altered = json.loads(before["receipt.json"])
            altered["next_recommendations"][0]["predicted_force"] = 999
            (root / "receipt.json").write_text(json.dumps(altered))
            with self.assertRaisesRegex(ValueError, "terminal prediction"):
                replay_completed(root, root / "receipt.json")
