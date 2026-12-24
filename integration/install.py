"""Install only the extension into an existing plan-ledger checkout.

Default is a dry run. The verified edit set is staged in memory. Reversible
backups stay OUTSIDE this extension. No environment, remote, build or service
is touched. Run this script again only on a compatible, unmodified host.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile


SOURCE = Path(__file__).resolve().parent
ROOT = SOURCE.parent
BACKEND = "backend/rhino/"
HOST_FILES = {
    "templates": "orchestration/plan_templates.py",
    "protocols": "orchestration/node_protocols.py",
    "quality": "orchestration/evaluator.py",
    "state": "state/types.py",
    "projection": "runtime/execution/event_mapper.py",
    "plan": "tools/plan.py",
    "graph": "app/graph.py",
    "router": "runtime/app.py",
    "scientist": "agents/scientist.py",
    "analyst": "agents/analyst.py",
}
UI = "frontend/src/components/DeepAgentApp.tsx"


def digest(body):
    return hashlib.sha256(body).hexdigest() if body is not None else None


def insert_once(content, marker, replacement, count=1):
    if content.count(marker) != count:
        raise ValueError(f"Incompatible RhinoAI revision at {marker[:60]!r}")
    return content.replace(marker, replacement)


def edit(name, content):
    def sub(old, new, count=1):
        nonlocal content
        content = insert_once(content, old, new, count)

    def before(old, new):
        sub(old, new + old)

    def after(old, new):
        sub(old, old + new)

    if name in {"templates", "plan", "state"}:
        for existing, new in (("molecular-dft", "monomer-screening"),
                              ("manual_from_scratch", "ck2_demo")):
            sub('"' + existing + '"]', '"' + existing + '", "' + new + '"]')
    if name == "templates":
        for existing, new in (("molecular-dft", "monomer-screening"),
                              ("manual_from_scratch", "ck2_demo")):
            sub('"' + existing + '"}\n)', '"' + existing + '", "' + new + '"}\n)')
        after("PROFILE_TO_WORKFLOW: dict[str, str] = {", '\n    "ck2_demo": "monomer-screening",')
        after("def once_node_specs(workflow: str, profile: str) -> list[dict[str, Any]]:",
              '\n    if workflow == "monomer-screening":\n'
              '        from rhino.carbonkylin.binding import node_specs\n'
              '        return node_specs()')
        before("    expected = PROFILE_TO_WORKFLOW.get(profile)",
               '    if workflow == "monomer-screening" and profile != "ck2_demo":\n'
               '        return "CK2 requires ck2_demo"\n')
    elif name == "protocols":
        after("PROTOCOLS: dict[str, NodeProtocol] = {", '''
    "ck_screen": NodeProtocol("ck_screen", "monomer", frozenset({"ck_screen_monomers"}),
                              ("ck_screen_monomers",), "ck_screen_monomers"),
    "ck_analysis": NodeProtocol("ck_analysis", "analyst", frozenset({"ck_analyze_screen"}),
                                ("ck_analyze_screen",), "ck_analyze_screen"),''')
    elif name == "quality":
        before('    if kind == "retrieve" or hint == "kg_turn":', '''    if kind in ("ck_screen", "ck_analysis"):
        from rhino.carbonkylin.binding import evidence_ok
        if evidence_ok(kind, state):
            return _accepted(node_id, kind)
        return _rejected(node_id, kind, CODE_MISSING, (kind,), "Missing current-plan simulation evidence.")
''')
    elif name == "state":
        before("    dft_request: Annotated", '''    ck_request: Annotated[dict[str, Any], _last_value_reducer]
    ck_screen: Annotated[dict[str, Any], _last_value_reducer]
    ck_analysis: Annotated[dict[str, Any], _last_value_reducer]
''')
    elif name == "projection":
        before('        "workflow_continue", "workflow_plan", "dft_request"',
               '        "ck_screen", "ck_analysis",\n')
    elif name == "plan":
        before('    - knowledge-qa → profile=qa', '    - monomer-screening → profile=ck2_demo (explicit CK2 marker)\n')
        before('    if profile == "auto_full" and not manufacturer_is_available', '''    ck_request = None
    if workflow == "monomer-screening":
        from rhino.carbonkylin.binding import intent
        ck_request = intent(state.get("messages"))
        if not ck_request or state.get("space_id"):
            return Command(update=tc_messages("PLAN_INVALID: use a CK2 marker in a separate thread."))
''')
        after("    plan = compile_plan(workflow, profile, max_iterations)", '''
    ck_update = {}
    if ck_request:
        ck_update = {"ck_request": {**ck_request, "plan_id": plan["plan_id"]},
                     "ck_screen": {}, "ck_analysis": {}}''')
        before('            **tc_messages("Plan committed.', '            **ck_update,\n')
    elif name == "graph":
        before('    names.append("analyst")',
               '    if config.PLAN_LEDGER_ENABLED:\n        names.append("monomer")\n')
        before('    analyst_tools = _with_verbose_errors([analyze_iteration])', '''    from rhino.carbonkylin.agents import build_monomer, ck_analyze_screen
    if config.PLAN_LEDGER_ENABLED:
        subagents.append(build_monomer())
''')
        sub('    analyst_tools = _with_verbose_errors([analyze_iteration])',
            '    analyst_tools = _with_verbose_errors([analyze_iteration, ck_analyze_screen] '
            'if config.PLAN_LEDGER_ENABLED else [analyze_iteration])')
    elif name == "router":
        after("    app.include_router(events_router)", '''
    from rhino.carbonkylin.routes import router as ck_router
    app.include_router(ck_router)''')
    elif name == "scientist":
        sub("You serve THREE distinct workflows.", "You serve FOUR distinct workflows.")
        before("### Workflow C ", """### Workflow D — CarbonKylin2.0 monomer screening
An explicit [CK2:NEW] or [CK2:ck-…] marker at the beginning of the newest
user request takes precedence over ordinary DFT or formulation routing.
Use the monomer-screening skill. Only a local simulation or its review is
available. Do not claim a real submission, rupture or experiment. Follow
ck_screen then ck_analysis. For D use their verified results as the final
report evidence, not formulation space data. Without a marker, explain
the monomer panel to a user requesting batch DFTB screening.

""")
        after("1. Classify the intent using the rules above.",
              "\n   For D, call `read_file skills/monomer-screening/SKILL.md`, then commit its plan.")
        before("  - `skills/molecular-properties/SKILL.md`", "  - `skills/monomer-screening/SKILL.md`\n")
        before("   - Workflow C →", '   - Workflow D → `commit_plan(workflow="monomer-screening", profile="ck2_demo")`\n')
    elif name == "analyst":
        after('ANALYST_PROMPT = """', '''
For [plan_node=ck_analysis] or current node ck_analysis, the only task is
calling ck_analyze_screen once without arguments. Return its verified
simulation summary, including rejected curves, the window-only limit and
stop reason. All formulation rules below apply only to other nodes.
''')
    elif name == "ui":
        before('import { API_URL } from "../config";',
               'import { CarbonKylinPanel } from "./carbonkylin/CarbonKylinPanel";\n')
        before("                    <ConversationPane", """                    {auth.accessToken && controller.state.threadId && (
                      <div style={{ position: "fixed", top: 14, right: 26, zIndex: 20 }}>
                        <CarbonKylinPanel
                          key={controller.state.threadId}
                          threadId={controller.state.threadId}
                          accessToken={auth.accessToken}
                          apiUrl={API_URL}
                          busy={controller.state.stream.isLoading || controller.state.isSwitching}
                          onUsePrompt={controller.actions.onUsePrompt}
                        />
                      </div>
                    )}
""")
    return content


def collect(host):
    changes = {}
    files = {key: BACKEND + path for key, path in HOST_FILES.items()}
    files["ui"] = UI
    for key, relative in files.items():
        path = host / relative
        if path.resolve() != path:
            raise ValueError("Refusing redirected host source")
        original = path.read_bytes()
        updated = edit(key, original.decode("utf-8"))
        if relative.endswith(".py"):
            compile(updated, relative, "exec")
        changes[relative] = (original, updated.encode())
    for source, destination, pattern in (
            (ROOT / "carbonkylin", "backend/carbonkylin", "**/*.py"),
            (SOURCE / "backend", BACKEND + "carbonkylin", "*.py"),
            (SOURCE / "frontend", "frontend/src/components/carbonkylin", "CarbonKylinPanel.*"),
            (SOURCE, "backend/skills/monomer-screening", "SKILL.md")):
        for path in sorted(source.glob(pattern)):
            relative = destination + "/" + path.relative_to(source).as_posix()
            target = host / relative
            if target.exists() or target.resolve() != target:
                raise FileExistsError(f"Refusing to replace host file: {relative}")
            changes[relative] = (None, path.read_bytes())
    return changes


def atomic_write(path, body):
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fp:
        tmp = Path(fp.name)
        fp.write(body)
    try:
        os.chmod(tmp, (path.stat().st_mode & 0o777) if path.exists() else 0o644)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def change(host, changes):
    applied = []
    try:
        for name, (old, new) in changes.items():
            path = host / name
            current = path.read_bytes() if path.exists() else None
            if current != old or path.resolve() != path:
                raise RuntimeError(f"Host changed: {name}")
            if new is None:
                path.unlink()
            else:
                atomic_write(path, new)
            applied.append(name)
    except Exception:
        for name in reversed(applied):
            path = host / name
            old, new = changes[name]
            current = path.read_bytes() if path.exists() else None
            if current == new:
                if old is None:
                    path.unlink()
                else:
                    atomic_write(path, old)
        raise


def install(host, changes, backup):
    backup = backup.resolve()
    if ROOT == backup or ROOT in backup.parents or host in backup.parents:
        raise ValueError("Keep the private backup outside extension and host")
    backup.mkdir(parents=True)
    manifest = {}
    for name, (old, new) in changes.items():
        if old is not None:
            atomic_write(backup / "original" / name, old)
        manifest[name] = {"previous": digest(old), "installed": digest(new)}
    atomic_write(backup / "changes.json", json.dumps(manifest, indent=2).encode())
    change(host, changes)


def restore(host, backup):
    manifest = json.loads((backup / "changes.json").read_text())
    changes = {}
    for name, meta in manifest.items():
        path = host / name
        if path.resolve() != path or host not in path.parents:
            raise ValueError("Invalid backup path")
        body = path.read_bytes()
        previous = (backup / "original" / name).read_bytes() if meta["previous"] else None
        if digest(body) != meta["installed"] or digest(previous) != meta["previous"]:
            raise ValueError(f"Refusing to overwrite local changes: {name}")
        changes[name] = (body, previous)
    change(host, changes)


def main():
    parser = argparse.ArgumentParser(description="RhinoAI plan-ledger overlay")
    parser.add_argument("host", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--apply", metavar="BACKUP", type=Path)
    group.add_argument("--restore", metavar="BACKUP", type=Path)
    args = parser.parse_args()
    host = args.host.resolve()
    if args.restore:
        restore(host, args.restore)
        print("Restored verified host sources")
        return
    changes = collect(host)
    if args.apply:
        install(host, changes, args.apply)
    print("Installed" if args.apply else "Compatible (dry run)", len(changes), "files")


if __name__ == "__main__":
    main()
