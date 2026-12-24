"""No binaries, external services, real SIFs or compute resources required."""
import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from carbonkylin.compute import LocalCompute
from carbonkylin.hpc import (
    CLUSTER, MCPCompute, Registry, SlurmGateway, Software, ToolSession,
    UncertainSubmission, fingerprint, parse_accounting, serve_stdio,
)


def rpc(method, **params):
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}


def initialize(session):
    session.dispatch(rpc("initialize", protocolVersion="2025-06-18"))
    session.dispatch({"jsonrpc": "2.0", "method": "notifications/initialized"})


class Workspace(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)


class LocalTools(Workspace):
    def test_semantics_identical_to_direct_calls(self):
        args = ({"id": "fixture", "smiles": "NCCO", "other": "not transmitted"},
                {"axis": "x", "steps": 5, "increment": 0.02})
        client, direct = MCPCompute(self.root / "rpc"), LocalCompute(self.root / "direct")
        for fault in ("none", "failed", "unconverged", "missing_step"):
            job = client.submit(*args, fault=fault)
            self.assertEqual(job, direct.submit(*args, fault=fault))
            for _ in range(3):
                self.assertEqual(client.poll(job), direct.poll(job))
            self.assertEqual(client.collect(job), direct.collect(job))
        self.assertEqual(client.trace[0]["method"], "initialize")
        self.assertEqual(client.trace[1]["method"], "tools/list")
        self.assertEqual([entry["tool"] for entry in client.trace[2:7]],
                         ["compute.submit"] + 3 * ["compute.poll"] + ["compute.collect"])

    def test_stdio_notifications_handshake_and_parse_errors(self):
        requests = [
            rpc("tools/list"), rpc("initialize", protocolVersion="2025-06-18"),
            {"jsonrpc": "2.0", "method": "notifications/initialized"}, rpc("tools/list"),
        ]
        stream = io.StringIO("not-json\n" + "\n".join(json.dumps(x) for x in requests))
        responses = io.StringIO()
        serve_stdio(ToolSession(self.root), stream, responses)
        parsed = [json.loads(line) for line in responses.getvalue().splitlines()]
        self.assertEqual(len(parsed), 4)
        self.assertEqual(parsed[0]["error"]["code"], -32700)
        self.assertEqual(parsed[1]["error"]["code"], -32002)
        self.assertEqual(parsed[2]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(len(parsed[3]["result"]["tools"]), 3)

    def test_capabilities_cannot_be_expanded_in_arguments(self):
        session = ToolSession(self.root, allowed={"compute.poll"})
        initialize(session)
        for name in ("slurm.submit", "compute.submit", "software.register"):
            reply = session.dispatch(rpc("tools/call", name=name, arguments={"allowed": True}))
            self.assertEqual(reply["error"]["code"], -32602)
        invalid = session.dispatch(rpc("tools/call", name="compute.poll",
                                       arguments={"job_id": "a", "role": "owner"}))
        self.assertTrue(invalid["result"]["isError"])


class MockScheduler:
    def __init__(self):
        self.calls = []
        self.lost = False
        self.state = "COMPLETED|0:0"
        self.ambiguous = False

    def __call__(self, args, work):
        self.calls.append(args)
        if args[0] == "sbatch":
            self.script = (work / "submit.sh").read_text()
            self.name = "ck-" + work.name[:24]
            if self.lost:
                raise TimeoutError("fake lost response")
            return "93\n"
        if args[0] != "sacct":
            raise AssertionError("unexpected command")
        if "-j" not in args:
            return f"93|{self.name}\n" + (f"94|{self.name}\n" if self.ambiguous else "")
        return f"93|{self.name}|{self.state}"


class SchedulerTests(Workspace):
    def setUp(self):
        super().setUp()
        self.image = self.root / "demo.sif"
        self.image.write_bytes(b"plain-text test fixture, not an image")
        self.software = Software("dftb", "1", self.image.name, fingerprint(self.image),
                                 "/opt/driver", ("curve.json", "log.txt"), 4, 30)
        self.registry = Registry(self.root)
        self.registry.register(self.software)
        self.runner = MockScheduler()
        self.infile = self.root / "geometry.gen"
        self.infile.write_bytes(b"input fixture")
        self.args = {"software": "dftb@1", "bundle": "batch_a", "cpus": 2, "minutes": 12}
        self.gateway = self.new_gateway()

    def new_gateway(self, enabled=True):
        gateway = SlurmGateway(self.root / "work", self.registry, "fixture",
                               runner=self.runner, enabled=enabled)
        gateway.approve_bundle("batch_a", self.root, {self.infile.name: fingerprint(self.infile)})
        return gateway

    def test_pinned_registration_reload_and_image_recheck(self):
        self.registry.register(replace(self.software, version="2"))
        self.registry.save(self.root / "registry.json")
        again = Registry.load(self.root, self.root / "registry.json")
        self.assertEqual(len(again.list()), 2)
        with self.assertRaises(ValueError):
            again.register(replace(self.software, executable="/opt/new"))
        with self.assertRaises(ValueError):
            again.register(replace(self.software, version="3", image="../bad.sif"))
        self.image.write_bytes(b"tamper")
        with self.assertRaisesRegex(ValueError, "digest"):
            self.gateway.submit(**self.args)
        self.assertFalse(self.runner.calls)

    def test_plan_only_and_no_arbitrary_command(self):
        disabled = self.new_gateway(enabled=False)
        plan = disabled.plan(**self.args)
        self.assertIn("apptainer exec --containall --cleanenv", plan["script"])
        self.assertIn("$PWD/input:/input:ro", plan["script"])
        self.assertIn(self.software.sha256, plan["script"])
        self.assertIn("#SBATCH --cpus-per-task=2", plan["script"])
        with self.assertRaises(PermissionError):
            disabled.submit(**self.args)
        for bad in ({"cpus": 5}, {"minutes": 31}, {"cpus": True}, {"software": "/bad"},
                    {"bundle": "../foo"}):
            with self.assertRaises(ValueError):
                disabled.plan(**{**self.args, **bad})
        self.assertFalse(self.runner.calls)

    def test_mcp_cluster_policy_never_exposes_registration(self):
        session = ToolSession(self.root, allowed=CLUSTER, gateway=self.gateway)
        initialize(session)
        tools = session.dispatch(rpc("tools/list"))["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, CLUSTER)
        submit = session.dispatch(rpc("tools/call", name="slurm.submit", arguments=self.args))
        self.assertEqual(submit["result"]["structuredContent"]["job_id"], "93")
        bad = session.dispatch(rpc("tools/call", name="slurm.submit",
                                   arguments={**self.args, "command": "arbitrary"}))
        self.assertTrue(bad["result"]["isError"])
        self.assertEqual(len(self.runner.calls), 1)

    def test_unknown_submission_is_reconciled_never_resubmitted(self):
        key = self.gateway.plan(**self.args)["key"]
        self.runner.lost = True
        with self.assertRaises(UncertainSubmission):
            self.gateway.submit(**self.args)
        reopened = self.new_gateway()
        with self.assertRaises(UncertainSubmission):
            reopened.submit(**self.args)
        self.runner.ambiguous = True
        with self.assertRaises(UncertainSubmission):
            reopened.reconcile(key)
        self.runner.ambiguous = False
        self.assertEqual(reopened.reconcile(key)["job_id"], "93")
        self.assertTrue(reopened.submit(**self.args)["reused"])
        self.assertEqual(sum(args[0] == "sbatch" for args in self.runner.calls), 1)

    def test_collect_after_terminal_and_detect_output_changes(self):
        key = self.gateway.submit(**self.args)["key"]
        self.runner.state = "RUNNING|0:0"
        with self.assertRaises(RuntimeError):
            self.gateway.collect(key)
        self.runner.state = "COMPLETED|0:0"
        output = self.root / "work" / key / "output"
        for name in self.software.outputs:
            (output / name).write_bytes(b"synthetic data")
        (output / "unlisted.txt").write_bytes(b"ignored")
        result = self.gateway.collect(key)
        self.assertTrue(result["ready_for_validation"])
        self.assertEqual(len(result["artifacts"]), 2)
        self.assertEqual(result, self.gateway.collect(key))
        (output / "curve.json").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.gateway.collect(key)

    def test_signal_failure_collects_partial_evidence_only(self):
        key = self.gateway.submit(**self.args)["key"]
        self.runner.state = "COMPLETED|0:9"
        result = self.gateway.collect(key)
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["ready_for_validation"])
        self.assertEqual(result["signal"], 9)
        self.assertEqual(result["missing"], list(self.software.outputs))

    def test_wrong_job_and_duplicate_rows_are_unknown(self):
        for raw in ("", "93.batch|a|COMPLETED|0:0", "93|other|COMPLETED|0:0",
                    "93|a|COMPLETED|0:0\n93|a|COMPLETED|0:0", "93|a|COMPLETED|invalid"):
            self.assertEqual(parse_accounting(raw, "93", "a")["status"], "unknown")
        self.assertEqual(parse_accounting("93|a|COMPLETED|2:0", "93", "a")["status"], "failed")

    def test_staged_inputs_verified_and_symlinks_rejected(self):
        self.infile.write_bytes(b"unexpected")
        with self.assertRaisesRegex(ValueError, "staged"):
            self.gateway.submit(**self.args)
        self.assertFalse(self.runner.calls)
        self.infile.write_bytes(b"input fixture")
        key = self.gateway.submit(**self.args)["key"]
        (self.root / "work" / key / "output" / "log.txt").symlink_to(self.infile)
        with self.assertRaisesRegex(ValueError, "redirected"):
            self.gateway.collect(key)
