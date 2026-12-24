"""Pure transport/CLI tests. Never bind a port or invoke a real workflow."""
import io
import json
import unittest
from contextlib import redirect_stdout, redirect_stderr
from email.message import Message
from unittest.mock import Mock, patch

from carbonkylin import __main__ as cli
from carbonkylin import preview
from carbonkylin.mission import Mission


KEY = "ck-0123456789abcdef"
ORIGIN = "http://127.0.0.1:8765"
HOST = "127.0.0.1:8765"
RUNS = "/api/runs"
SAMPLE = {
    "run_id": KEY, "status": "completed", "rounds": [{"round": 1}],
    "jobs": [{"bo_eligible": True}, {"bo_eligible": False}], "experiments": [],
    "terminal_submitted": False, "stop_reason": "演示停止",
}


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.workspace = Mock()
        self.workspace.listing.return_value = [{"run_id": KEY}]
        self.workspace.load.return_value = SAMPLE
        mock_create = patch.object(preview, "create_run", return_value=SAMPLE)
        self.create = mock_create.start()
        self.addCleanup(mock_create.stop)

    def request(self, path=RUNS, method="GET", headers=None, body=b""):
        return preview.handle_request(self.workspace, method, path,
                                      {"Host": HOST} if headers is None else headers,
                                      io.BytesIO(body), 8765)

    @staticmethod
    def headers(body=b"{}"):
        return {"Host": HOST, "Origin": ORIGIN,
                "Content-Type": "application/json; charset=UTF-8",
                "Content-Length": str(len(body))}

    def test_allowlisted_assets_are_independent_of_workspace(self):
        for path in preview.ASSETS:
            with self.subTest(path=path):
                response = self.request(path)
                self.assertEqual(response.status, 200)
                self.assertGreater(len(response.body), 0)
        for path in ("/../README.md", "/runs/", "/snapshot.js?x", "/api/runs/../other",
                     "/%2e%2e/secret", "/carbonkylin/preview.py"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path).status, 404)
        self.assertEqual(self.workspace.mock_calls, [])

    def test_unknown_hosts_and_cross_origin_requests_are_rejected(self):
        for fields in ({"Host": "example.org"}, {"Host": "127.0.0.1:1234"},
                       {"Origin": "null"}, {"Origin": "http://localhost:8765"},
                       {"Sec-Fetch-Site": "cross-site"}):
            with self.subTest(fields=fields):
                headers = {**self.headers(), **fields}
                self.assertEqual(self.request(headers=headers, method="POST", body=b"{}").status, 403)
        headers = self.headers()
        del headers["Origin"]
        self.assertEqual(self.request(headers=headers, method="POST", body=b"{}").status, 403)
        self.assertEqual(self.request(headers={"Host": HOST, "Origin": "null"}).status, 403)
        self.create.assert_not_called()

    def test_headers_enforce_bounded_unambiguous_json(self):
        for fields, expected in [
            ({"Content-Type": "text/plain"}, 415),
            ({"Content-Length": "9000"}, 413),
            ({"Content-Length": "-1"}, 400),
            ({"Content-Length": "100"}, 400),
            ({"Transfer-Encoding": "chunked"}, 400),
        ]:
            with self.subTest(fields=fields):
                headers = {**self.headers(), **fields}
                self.assertEqual(self.request(method="POST", headers=headers, body=b"{}").status, expected)
        duplicates = Message()
        for key, value in self.headers().items():
            duplicates[key] = value
        duplicates["content-length"] = "2"
        self.assertEqual(self.request(method="POST", headers=duplicates, body=b"{}").status, 400)
        self.create.assert_not_called()

    def test_bad_json_or_unapproved_fields_never_reach_workflow(self):
        for raw, reason in [
            (b"\xff", 400), (b'{"goal":"\\ud800"}', 400),
            (b'{"rounds":1,"rounds":2}', 400), (b'{"rounds":NaN}', 400),
            (b'{"owner":"admin"}', 422), (b'{"rounds":6}', 422),
            (b'{"execute":true}', 422), (b'[]', 422),
        ]:
            with self.subTest(raw=raw):
                response = self.request(method="POST", headers=self.headers(raw), body=raw)
                self.assertEqual(response.status, reason)
        self.create.assert_not_called()

    def test_create_calls_only_scoped_mission_with_valid_request(self):
        body = b'{"rounds":1,"batch_size":2,"fault":"missing_step"}'
        response = self.request(method="POST", headers=self.headers(body), body=body)
        self.assertEqual(response.status, 201)
        self.assertEqual(json.loads(response.body), SAMPLE)
        self.create.assert_called_once_with(self.workspace, Mission(rounds=1, batch_size=2, fault="missing_step"))

    def test_read_routes_distinguish_record_and_independent_audit(self):
        catalog = json.loads(self.request("/api/capabilities").body)
        self.assertFalse(catalog["production_enabled"])
        self.assertTrue(catalog["design_catalog"])
        self.assertEqual(json.loads(self.request().body), {"items": [{"run_id": KEY}]})
        detail = RUNS + "/" + KEY
        self.assertEqual(json.loads(self.request(detail).body), SAMPLE)
        with patch.object(preview, "audited_summary", return_value={"verified": True}) as audit:
            self.assertEqual(json.loads(self.request(detail + "/audit").body), {"verified": True})
            audit.assert_called_once_with(self.workspace, KEY)
        self.workspace.load.assert_called_once_with(KEY)
        self.create.assert_not_called()

    def test_incomplete_or_absent_evidence_does_not_leak_paths(self):
        detail = RUNS + "/" + KEY
        self.workspace.load.side_effect = ValueError("private-path")
        rejected = self.request(detail)
        self.assertEqual(rejected.status, 409)
        self.assertNotIn(b"private-path", rejected.body)
        self.workspace.path.side_effect = FileNotFoundError()
        self.assertEqual(self.request(detail).status, 404)
        self.create.side_effect = OSError("private-path")
        response = self.request(method="POST", headers=self.headers(), body=b"{}")
        self.assertEqual(response.status, 500)
        self.assertNotIn(b"private-path", response.body)

    def test_no_post_on_other_routes(self):
        for path in ("/", "/api/capabilities", RUNS + "/" + KEY):
            self.assertEqual(self.request(path, "POST", self.headers(), b"{}").status, 405)
        self.create.assert_not_called()


class CliTests(unittest.TestCase):
    def test_simulate_and_audit_match_same_workspace(self):
        stream = io.StringIO()
        with patch.object(cli, "create_run", return_value=SAMPLE) as create, redirect_stdout(stream):
            self.assertEqual(cli.main(["simulate", "--rounds", "1", "--batch-size", "2"]), 0)
        self.assertEqual(json.loads(stream.getvalue())["accepted"], 1)
        workspace, mission = create.call_args.args
        self.assertEqual(mission, Mission(rounds=1, batch_size=2))
        stream = io.StringIO()
        with patch.object(cli, "audited_summary", return_value={"verified": True}) as audit, redirect_stdout(stream):
            self.assertEqual(cli.main(["audit", KEY]), 0)
        self.assertEqual(audit.call_args.args[0].scope, workspace.scope)
        self.assertEqual(audit.call_args.args[1], KEY)
        self.assertTrue(json.loads(stream.getvalue())["verified"])

    def test_invalid_target_and_failed_audit_have_nonzero_exit(self):
        with patch.object(cli, "create_run") as create, redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["simulate", "--target-strain", "0.6"]), 1)
            create.assert_not_called()
        with patch.object(cli, "audited_summary", side_effect=ValueError()), redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["audit", KEY]), 1)

    def test_serve_parser_has_no_listen_host_override(self):
        options = cli.parser().parse_args(["serve"])
        self.assertEqual(options.port, 8765)
        self.assertEqual(preview.HOST, "127.0.0.1")
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.parser().parse_args(["serve", "--host", "0.0.0.0"])


if __name__ == "__main__":
    unittest.main()
