"""Fail-closed acceptance of Slurm accounting and complete DFTB curves.

Scheduler state semantics: https://slurm.schedmd.com/job_state_codes.html
ExitCode is status:signal: https://slurm.schedmd.com/job_exit_code.html
No unit conversion occurs here: input force must already be nN and strain
dimensionless, matching the existing froce_nN.txt producer.
"""

import math
import re
from typing import Iterable

from .domain import Evaluation, Observation


TERMINAL_FAILURES = {
    "BOOT_FAIL", "CANCELLED", "DEADLINE", "FAILED", "NODE_FAIL",
    "OUT_OF_MEMORY", "TIMEOUT", "REVOKED",
}


def _state(value: str) -> str:
    value = value.strip().upper()
    # sacct may append a cancelling UID or '+' for truncated display fields.
    if re.fullmatch(r"CANCELLED(?:\+)?(?: BY .+)?", value):
        return "CANCELLED"
    if re.fullmatch(r"[A-Z_]+\+?", value):
        return value.removesuffix("+")
    raise ValueError(f"Malformed Slurm state: {value!r}")


def parse_slurm_accounting(text: str, job_id: str) -> dict | None:
    """Read JobIDRaw|State|ExitCode, never substitute a .batch/.extern row.

Request wide fields from sacct (e.g. State%40) to avoid truncation. Unknown
states remain unknown; they are never upgraded to successful completion.
Missing jobs return None. Conflicting/duplicate job rows fail closed.
"""
    job_id = str(job_id)
    if not re.fullmatch(r"[0-9]+(?:_[0-9]+)?(?:\+[0-9]+)?", job_id):
        raise ValueError("Expected a Slurm allocation job ID, not a step ID")
    result = None
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        fields = [field.strip() for field in line.split("|")]
        if len(fields) == 4 and fields[-1] == "":
            fields.pop()  # sacct --parsable includes a trailing delimiter.
        if fields == ["JobIDRaw", "State", "ExitCode"]:
            continue
        if len(fields) != 3:
            raise ValueError(f"Malformed accounting row {number}: expected three columns")
        if fields[0] != job_id:
            continue
        if result is not None:
            raise ValueError(f"Ambiguous duplicate accounting rows for job {job_id}")
        if not re.fullmatch(r"\d+:\d+", fields[2]):
            raise ValueError(f"Malformed ExitCode for job {job_id}")
        result = {"job_id": job_id, "state": _state(fields[1]), "exit_code": fields[2]}
    return result


def parse_force_curve(
    text: str, expected_steps: int = 90, strain_step: float = .01,
) -> list[tuple[float, float]]:
    """Require exactly one finite (strain, force_nN) row per ordered step."""
    if type(expected_steps) is not int or expected_steps <= 0:
        raise ValueError("expected_steps must be a positive integer")
    if not math.isfinite(strain_step) or strain_step <= 0:
        raise ValueError("strain_step must be finite and positive")
    lines = text.strip().splitlines()
    if len(lines) != expected_steps:
        raise ValueError(f"Incomplete curve: expected {expected_steps} rows, got {len(lines)}")
    points = []
    seen = set()
    for step, line in enumerate(lines, 1):
        fields = line.split()
        if len(fields) != 2:
            raise ValueError(f"Curve step {step}: expected exactly two columns")
        try:
            strain, force = map(float, fields)
        except ValueError as exc:
            raise ValueError(f"Curve step {step}: invalid numeric data") from exc
        if not all(math.isfinite(value) for value in (strain, force)):
            raise ValueError(f"Curve step {step}: non-finite data")
        if strain in seen:
            raise ValueError(f"Curve step {step}: duplicate strain")
        if not math.isclose(strain, step * strain_step, rel_tol=0, abs_tol=1e-6):
            raise ValueError(f"Curve step {step}: missing, unordered or incorrect strain")
        seen.add(strain)
        points.append((strain, force))
    return points


def validate_result(
    candidate_id: str, accounting: dict | None, curve_text: str,
    converged_steps: Iterable[int], expected_steps: int = 90,
    initial_converged: bool = True,
    accept_right_boundary: bool = False,
) -> Evaluation:
    """Return terminal evidence only, raising ValueError for unconfirmed jobs.

converged_steps identifies the individually verified steps 1..expected_steps,
not a count. The caller must establish both SCC and geometry convergence.
PREEMPTED is conservatively left pending: Slurm can requeue these jobs.
"""
    if accounting is None:
        raise ValueError("Accounting unavailable: keep evaluation pending")
    try:
        job_id = str(accounting["job_id"])
        state = _state(accounting["state"])
        exit_code = accounting["exit_code"]
    except (KeyError, TypeError) as exc:
        raise ValueError("Incomplete accounting: keep evaluation pending") from exc
    if state != "COMPLETED" and state not in TERMINAL_FAILURES:
        raise ValueError(f"Job state {state} is not confirmed terminal; keep pending")

    def failed(reason: str) -> Evaluation:
        return Evaluation(candidate_id, "failed", error=reason, job_id=job_id)

    if state != "COMPLETED":
        return failed(f"scheduler_failure: state={state}, exit_code={exit_code}")
    if exit_code != "0:0":
        return failed(f"scheduler_failure: COMPLETED requires ExitCode 0:0, got {exit_code}")
    if type(expected_steps) is not int or expected_steps <= 0:
        raise ValueError("expected_steps must be a positive integer")
    if initial_converged is not True:
        return failed("convergence_failure: initial DFTB calculation is not confirmed converged")
    steps = list(converged_steps)
    if (
        len(steps) != expected_steps or any(type(step) is not int for step in steps)
        or set(steps) != set(range(1, expected_steps + 1))
    ):
        return failed("convergence_failure: every deformation step must be confirmed converged exactly once")
    try:
        curve = parse_force_curve(curve_text, expected_steps)
    except ValueError as exc:
        return failed(f"invalid_curve: {exc}")
    strain, peak_force = max(curve, key=lambda point: point[1])
    right_boundary = curve[-1][1] == peak_force
    if right_boundary and not accept_right_boundary:
        return failed("needs_review: peak reaches the final deformation step; final performance is unconfirmed")
    source = ("remote_dftb_observed_window_max_right_censored" if right_boundary else
              "remote_dftb_observed_window_max" if accept_right_boundary else "remote_dftb")
    return Evaluation(
        candidate_id, "succeeded",
        observation=Observation(candidate_id, peak_force, strain, source),
        job_id=job_id,
    )
