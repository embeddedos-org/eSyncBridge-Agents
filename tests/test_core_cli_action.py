"""CLI, GitHub Action entry point (run.py), Markdown reports, distribution build, action.yml hardening, catalog."""
import functools
import importlib.util
import json
import os
import re
import subprocess
import sys

import jsonschema
import pytest
import yaml
from core_fakes import FakeGitHub, issue, repo_routes, user

from esyncbridge_core import cli
from esyncbridge_core.github import GitHubClient, Response
from esyncbridge_core.report import render_inventory, render_plan

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACTION_DIR = os.path.join(ROOT, "packages", "github_action")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dist = _load("build_action_dist", os.path.join(ROOT, "scripts", "build_action_dist.py"))


@pytest.fixture
def fake(monkeypatch):
    f = FakeGitHub(repo_routes(
        issues=[issue(1, labels=("bug",)), issue(2, title="pipe | and\nnewline"), issue(3, state="closed")],
        pulls=[{"id": 9, "number": 9, "title": "PR", "state": "open", "draft": False, "merged_at": None,
                "user": user("ada", 1), "author_association": "OWNER", "requested_reviewers": [],
                "html_url": "https://github.com/o/r/pull/9"}],
        contributors=[{"login": "ada", "id": 1, "type": "User", "contributions": 3}],
        runs=[{"id": 1, "name": "CI", "status": "completed", "conclusion": "failure", "head_branch": "main",
               "html_url": "https://github.com/o/r/actions/runs/1"}],
    ))
    seen_tokens = []

    def make(token, api_url, **kw):
        seen_tokens.append(token)
        return GitHubClient(token, api_url, transport=f, sleep=lambda s: None)

    monkeypatch.setattr(cli, "GitHubClient", make)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("ESYNCBRIDGE_GITHUB_TOKEN", "secret-token-value")
    f.seen_tokens = seen_tokens
    return f


# ---- CLI ---------------------------------------------------------------------------------------------------------

def test_cli_inventory_writes_json_summary_and_state(fake, tmp_path, capsys):
    out, md, state = tmp_path / "inv.json", tmp_path / "r.md", tmp_path / "state.json"
    assert cli.main(["inventory", "--repo", "o/r", "--out", str(out), "--summary", str(md), "--state", str(state)]) == 0
    inv = json.loads(out.read_text())
    assert inv["repositories"][0]["summary"]["bugs_open"] == 1
    assert "eSyncBridge repository report" in md.read_text()
    st = json.loads(state.read_text())
    assert st["repositories"]["o/r"]["checkpoint"]["issues_updated_since"] == "2026-12-01T00:00:00Z"
    printed = capsys.readouterr()
    assert "o/r: 2 open issues (1 bugs), 1 open PRs" in printed.out
    assert "secret-token-value" not in printed.out + printed.err + out.read_text() + state.read_text()
    assert fake.seen_tokens == ["secret-token-value"]


def test_cli_incremental_uses_checkpoint(fake, tmp_path):
    state = tmp_path / "state.json"
    args = ["inventory", "--repo", "o/r", "--out", str(tmp_path / "i.json"), "--state", str(state), "--incremental"]
    assert cli.main(args) == 0
    fake.calls.clear()
    assert cli.main(args) == 0
    issues_url = next(u for u, _ in fake.calls if "/issues" in u)
    assert "since=2026-12-01T00%3A00%3A00Z" in issues_url


def test_cli_warns_about_unavailable_sections(fake, tmp_path, capsys):
    fake.routes["repos/o/r/actions/runs"] = Response(403, {}, b'{"message": "Resource not accessible"}')
    assert cli.main(["inventory", "--repo", "o/r", "--out", str(tmp_path / "i.json")]) == 0
    assert "workflows unavailable" in capsys.readouterr().err


@pytest.mark.parametrize("args,code,msg", [
    (["--repo", "bad"], 2, "owner/name"),
    (["--repo", "o/r,O/R"], 2, "listed twice"),
    (["--repo", "o/r", "--incremental"], 2, "--incremental needs --state"),
    (["--repo", "o/r", "--sections", "issues,wiki"], 2, "unknown section"),
    (["--repo", "o/missing"], 1, "404"),
])
def test_cli_inventory_errors(fake, tmp_path, capsys, args, code, msg):
    assert cli.main(["inventory", "--out", str(tmp_path / "i.json"), *args]) == code
    assert msg in capsys.readouterr().err


def test_cli_plan_and_report(fake, tmp_path, capsys):
    inv = tmp_path / "inv.json"
    cli.main(["inventory", "--repo", "o/r", "--out", str(inv)])
    mapping = os.path.join(ACTION_DIR, "examples", "mapping.jira.json")
    plan = tmp_path / "plan.json"
    assert cli.main(["plan", "--inventory", str(inv), "--mapping", mapping, "--out", str(plan),
                     "--summary", str(tmp_path / "plan.md")]) == 0
    p = json.loads(plan.read_text())
    assert p["dry_run"] and p["summary"]["create"] == 1  # bugs_only: only issue #1
    assert "dry-run plan: 1 create" in capsys.readouterr().out
    assert cli.main(["report", "--inventory", str(inv)]) == 0
    assert "# eSyncBridge repository report" in capsys.readouterr().out
    assert cli.main(["report", "--plan", str(plan)]) == 0
    assert "Nothing was written" in capsys.readouterr().out


def test_cli_plan_input_errors(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    assert cli.main(["plan", "--inventory", str(bad), "--mapping", str(bad), "--out", str(tmp_path / "p")]) == 2
    assert "not valid JSON" in capsys.readouterr().err
    assert cli.main(["plan", "--inventory", "nope", "--mapping", str(tmp_path / "missing.json"),
                     "--out", str(tmp_path / "p")]) == 2
    assert "cannot read" in capsys.readouterr().err


def test_python_dash_m_entry_point_runs():
    r = subprocess.run([sys.executable, "-m", "esyncbridge_core", "--version"], capture_output=True, text=True, cwd=ROOT, check=False)
    assert r.returncode == 0 and r.stdout.startswith("esyncbridge 0.1.0")


# ---- Markdown ----------------------------------------------------------------------------------------------------

def test_report_escapes_table_breaking_text(fake, tmp_path):
    inv = tmp_path / "inv.json"
    fake.routes["repos/o/r/issues"] = [issue(1, labels=("bug",), title="a | b\nc", html_url="javascript:alert(1)")]
    cli.main(["inventory", "--repo", "o/r", "--out", str(inv)])
    md = render_inventory(json.loads(inv.read_text()))
    row = next(line for line in md.splitlines() if "a \\| b c" in line)
    assert "javascript:" not in row  # non-https links are rendered as plain text
    assert md.count("\n| ") > 3


def test_report_marks_truncation_and_unavailable():
    snap = {"repository": {"full_name": "o/r", "html_url": "https://github.com/o/r", "visibility": "private",
                           "default_branch": "main", "archived": True},
            "sections": ["issues"], "incremental_since": "2026-12-01", "issues": [], "pulls": [], "contributors": [],
            "workflow_runs": [], "releases": [], "tags": [], "unavailable": {"workflows": "403"},
            "truncated": ["issues", "issues"],
            "summary": {"issues_open": 0, "bugs_open": 0, "issues_closed": 0}}
    md = render_inventory({"schema": "esyncbridge-inventory", "version": 1,
                           "tool": {"name": "esyncbridge", "version": "0"}, "repositories": [snap]})
    assert "archived" in md and "issues updated since 2026-12-01" in md
    assert "Not collected" in md and "Lists cut at max-items: issues." in md


def test_plan_markdown_caps_rows():
    ops = [{"op": "create", "source": {"repository": "o/r", "number": i, "url": "https://x"}, "fields": {"s": 1}}
           for i in range(60)]
    md = render_plan({"schema": "esyncbridge-plan", "version": 1, "target": {"name": "t", "type": "jira"},
                      "operations": ops,
                      "summary": {"create": 60, "update": 0, "unchanged": 0, "orphaned": 0}})
    assert "and 10 more" in md


# ---- GitHub Action entry point -----------------------------------------------------------------------------------

def _load_run_py():
    return _load("esb_action_run", os.path.join(ACTION_DIR, "run.py"))


@pytest.fixture
def action(fake, tmp_path, monkeypatch):
    mod = _load_run_py()
    monkeypatch.setattr(mod, "cli_main", cli.main)
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "out.txt").write_text("")
    (tmp_path / "summary.md").write_text("")
    for k in list(os.environ):
        if k.startswith("ESB_"):
            monkeypatch.delenv(k)
    monkeypatch.setenv("GITHUB_WORKSPACE", str(ws))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setenv("ESB_REPOSITORIES", "o/r")
    return mod, ws, tmp_path


def _outputs(tmp_path):
    return dict(line.split("=", 1) for line in (tmp_path / "out.txt").read_text().splitlines())


def test_action_writes_outputs_and_job_summary(action, monkeypatch):
    mod, ws, tmp = action
    assert mod.run() == 0
    out = _outputs(tmp)
    assert out["issues-open"] == "2" and out["bugs-open"] == "1" and out["pulls-open"] == "1"
    assert out["failed-runs"] == "1" and out["plan-file"] == "" and out["plan-creates"] == "0"
    assert out["inventory-file"].startswith(os.path.realpath(ws))
    assert "eSyncBridge repository report" in (tmp / "summary.md").read_text()


def test_action_with_mapping_and_state(action, monkeypatch):
    mod, ws, tmp = action
    with open(os.path.join(ACTION_DIR, "examples", "mapping.jira.json")) as f:
        (ws / "m.json").write_text(f.read())
    monkeypatch.setenv("ESB_MAPPING_FILE", "m.json")
    monkeypatch.setenv("ESB_STATE_FILE", ".github/esb/state.json")
    monkeypatch.setenv("ESB_INCREMENTAL", "true")
    monkeypatch.setenv("ESB_STEP_SUMMARY", "false")
    assert mod.run() == 0
    out = _outputs(tmp)
    assert out["plan-creates"] == "1" and out["plan-file"].endswith("plan.json")
    assert (ws / ".github" / "esb" / "state.json").exists()
    assert (tmp / "summary.md").read_text() == ""


def test_action_reports_unavailable_sections_as_escaped_warnings(action, capsys):
    mod, _ws, _tmp = action
    cli_fake = cli.GitHubClient("t", "https://api.github.com")._transport
    cli_fake.routes["repos/o/r/releases"] = Response(403, {}, b'{"message": "no\\n::error::injected"}')
    assert mod.run() == 0
    warnings = [line for line in capsys.readouterr().out.splitlines() if line.startswith("::warning")]
    assert len(warnings) == 1 and "%0A" in warnings[0] and "::error::" not in warnings[0].split("::", 2)[2]


@pytest.mark.parametrize("env,msg", [
    ({"ESB_OUTPUT_DIR": "../escape"}, "output-dir must be inside the workspace"),
    ({"ESB_STATE_FILE": "/etc/passwd"}, "state-file must be inside the workspace"),
    ({"ESB_MAPPING_FILE": "missing.json"}, "does not exist"),
    ({"ESB_INCREMENTAL": "maybe"}, "incremental must be true or false"),
    ({"ESB_INCREMENTAL": "true"}, "needs state-file"),
    ({"ESB_MAX_ITEMS": "-5"}, "max-items must be a positive whole number"),
    ({"ESB_MAX_ITEMS": "0"}, "max-items must be a positive whole number"),
])
def test_action_input_validation(action, monkeypatch, capsys, env, msg):
    mod, _ws, _tmp = action
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert mod.run() == 2
    assert msg in capsys.readouterr().out


def test_action_propagates_cli_failure(action, monkeypatch, capsys):
    mod, _ws, tmp = action
    monkeypatch.setenv("ESB_REPOSITORIES", "o/missing")
    assert mod.run() == 1
    assert "::error::eSyncBridge inventory failed" in capsys.readouterr().out
    assert _outputs(tmp) == {}


def test_action_run_py_imports_only_its_own_copy(tmp_path):
    """python -I must not pick up a planted esyncbridge_core from the caller's working directory."""
    planted = tmp_path / "esyncbridge_core"
    planted.mkdir()
    (planted / "__init__.py").write_text("raise SystemExit('planted module imported')\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ESB_", "GITHUB_"))}
    env.update(GITHUB_WORKSPACE=str(tmp_path), ESB_MAX_ITEMS="abc")  # fails validation before any network use
    r = subprocess.run([sys.executable, "-I", os.path.join(ACTION_DIR, "run.py")], cwd=tmp_path, env=env,
                       capture_output=True, text=True, check=False)
    assert "planted" not in r.stdout + r.stderr
    assert r.returncode == 2 and "max-items" in r.stdout


# ---- action.yml hardening ----------------------------------------------------------------------------------------

def _action_yml():
    with open(os.path.join(ACTION_DIR, "action.yml")) as f:
        return yaml.safe_load(f)


def test_action_metadata_is_marketplace_ready():
    a = _action_yml()
    assert a["name"] and len(a["description"]) <= 125 and a["branding"]["icon"] and a["branding"]["color"]
    assert a["runs"]["using"] == "composite"
    assert all(i.get("description") for i in a["inputs"].values())
    assert all(o.get("description") and o["value"].startswith("${{ steps.run.outputs.") for o in a["outputs"].values())


def test_action_never_interpolates_expressions_into_shell():
    for step in _action_yml()["runs"]["steps"]:
        if "run" in step:
            assert "${{" not in step["run"], step["run"]


def test_action_pins_third_party_actions_by_commit_sha():
    for step in _action_yml()["runs"]["steps"]:
        if "uses" in step:
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step["uses"]), step["uses"]


def test_every_input_is_wired_to_the_script():
    a = _action_yml()
    env = next(s for s in a["runs"]["steps"] if s.get("id") == "run")["env"]
    wired = {re.search(r"inputs\.([\w-]+)", v).group(1) for v in env.values() if "inputs." in v}
    assert wired == set(a["inputs"])


def test_workflow_templates_are_valid_and_least_privilege():
    tdir = os.path.join(ACTION_DIR, "workflow-templates")
    ymls = sorted(f for f in os.listdir(tdir) if f.endswith(".yml"))
    assert ymls == ["esyncbridge-plan.yml", "esyncbridge-report.yml"]
    for name in ymls:
        with open(os.path.join(tdir, name)) as f:
            wf = yaml.safe_load(f)
        assert set(wf["permissions"].values()) == {"read"}, name
        with open(os.path.join(tdir, name.replace(".yml", ".properties.json"))) as f:
            props = json.load(f)
        assert props["name"] and props["description"] and props["iconName"].startswith("octicon ")


# ---- distribution build ------------------------------------------------------------------------------------------

def test_distribution_build_is_marketplace_shaped_and_reproducible(tmp_path, monkeypatch):
    monkeypatch.setattr(dist, "ROOT", ROOT)
    out1, out2 = os.path.join(ROOT, "dist", "test-a"), os.path.join(ROOT, "dist", "test-b")
    try:
        p1 = dist.build(out1, commit="a" * 40)
        p2 = dist.build(out2, commit="a" * 40)
        assert p1 == p2 and p1["source_commit"] == "a" * 40 and p1["source_dirty"] is False
        files = set(p1["files"])
        assert {"action.yml", "run.py", "README.md", "LICENSE-APACHE", "LICENSE-MIT",
                "esyncbridge_core/cli.py", "examples/mapping.jira.json"} <= files
        assert not any("__pycache__" in f or f.endswith(".pyc") for f in files)
        assert not os.path.islink(os.path.join(out1, "esyncbridge_core"))
        r = subprocess.run([sys.executable, "-I", os.path.join(out1, "run.py")], capture_output=True, text=True,
                           env={"PATH": os.environ.get("PATH", ""), "GITHUB_WORKSPACE": str(tmp_path),
                                "ESB_MAX_ITEMS": "x"}, check=False)
        assert r.returncode == 2 and "max-items" in r.stdout  # the built copy imports its bundled core
    finally:
        import shutil

        for d in (out1, out2):
            shutil.rmtree(d, ignore_errors=True)


def test_distribution_verify_catches_problems(tmp_path):
    (tmp_path / "action.yml").write_text("name: x")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "action.yaml").write_text("")
    os.symlink("action.yml", tmp_path / "link")
    with pytest.raises(dist.DistError) as e:
        dist.verify(str(tmp_path))
    msg = str(e.value)
    for expected in ("workflows", "symlink", "extra action metadata", "esyncbridge_core was not copied"):
        assert expected in msg


def test_distribution_refuses_to_write_into_the_source_tree():
    with pytest.raises(dist.DistError, match="refusing"):
        dist.build(os.path.join(ROOT, "esyncbridge_core_copy"), commit="b" * 40)


def test_distribution_cli_main(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(dist, "build", functools.partial(lambda out, commit: {
        "version": "0.1.0", "files": {"a": "x"}, "source_commit": commit or "c", "source_dirty": True}))
    assert dist.main(["--out", str(tmp_path / "o")]) == 0
    assert "WARNING: uncommitted changes" in capsys.readouterr().out

    def fail(out, commit):
        raise dist.DistError("boom")

    monkeypatch.setattr(dist, "build", fail)
    assert dist.main([]) == 1


# ---- connector catalog -------------------------------------------------------------------------------------------

def test_connector_manifests_match_the_schema():
    cdir = os.path.join(ROOT, "catalog")
    with open(os.path.join(cdir, "schema", "connector-manifest.schema.json")) as f:
        schema = json.load(f)
    jsonschema.Draft202012Validator.check_schema(schema)
    manifests = sorted(os.listdir(os.path.join(cdir, "connectors")))
    assert manifests
    for name in manifests:
        with open(os.path.join(cdir, "connectors", name)) as f:
            doc = yaml.safe_load(f)
        jsonschema.validate(doc, schema)
        assert doc["id"] + ".yaml" == name


def test_manifest_schema_rejects_write_permissions_when_writes_are_disabled():
    with open(os.path.join(ROOT, "catalog", "schema", "connector-manifest.schema.json")) as f:
        schema = json.load(f)
    with open(os.path.join(ROOT, "catalog", "connectors", "github-inventory.yaml")) as f:
        doc = yaml.safe_load(f)
    doc["permissions"]["issues"] = "write"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(doc, schema)
    doc["telemetry"] = "enabled"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(doc, schema)


# ---- regressions from the independent review ---------------------------------------------------------------------

def test_cli_refuses_to_write_through_a_planted_symlink(fake, tmp_path, capsys):
    outside = tmp_path / "outside.txt"
    outside.write_text("precious")
    out_dir = tmp_path / "ws" / "esyncbridge-output"
    out_dir.mkdir(parents=True)
    os.symlink(outside, out_dir / "report.md")
    code = cli.main(["inventory", "--repo", "o/r", "--out", str(out_dir / "inventory.json"),
                     "--summary", str(out_dir / "report.md")])
    assert code == 2 and "symbolic link" in capsys.readouterr().err
    assert outside.read_text() == "precious"


def test_cli_stderr_cannot_carry_workflow_commands(fake, tmp_path, capsys):
    fake.routes["repos/o/r/releases"] = Response(403, {}, b'{"message": "no\\n::add-mask::x\\n::error::injected"}')
    assert cli.main(["inventory", "--repo", "o/r", "--out", str(tmp_path / "i.json")]) == 0
    err = capsys.readouterr().err
    assert all(not line.startswith("::") for line in err.splitlines())
    assert "::error::" not in err and "::add-mask::" not in err
    fake.routes["repos/o/r"] = Response(404, {}, b'{"message": "gone\\n::error::x"}')
    assert cli.main(["inventory", "--repo", "o/r", "--out", str(tmp_path / "i.json")]) == 1
    assert "::error::" not in capsys.readouterr().err


def test_distribution_refuses_to_replace_a_parent_or_unrelated_directory(tmp_path):
    for parent in (ROOT, os.path.dirname(ROOT), os.path.expanduser("~")):
        with pytest.raises(dist.DistError, match="contains the source tree"):
            dist.build(parent, commit="c" * 40)
    unrelated = tmp_path / "mydata"
    unrelated.mkdir()
    (unrelated / "keep.txt").write_text("x")
    with pytest.raises(dist.DistError, match="not a previous build"):
        dist.build(str(unrelated), commit="c" * 40)
    assert (unrelated / "keep.txt").exists()


def test_report_rejects_unknown_documents():
    with pytest.raises(ValueError, match="version 1"):
        render_inventory({"schema": "esyncbridge-inventory", "version": 2, "repositories": []})
    with pytest.raises(ValueError):
        render_plan({"schema": "other"})
