#!/usr/bin/env python3
"""Exercise identity, isolation, failure and complete-result handling."""
from __future__ import annotations

import argparse
import contextlib
import io
import hashlib
import itertools
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import local_validate as local

HOST_MARKERS = tuple(Path(root) / role for root in ("/etc", "/var/lib", "/opt")
                     for role in ("ci-fleet", "ci-fleet-tester", "ci-fleet-deployer", "ci-fleet-status", "ci-fleet-signing")) + (
    Path("/var/lib/ci-fleet-status-installer"), Path("/var/lib/ci-fleet-deployer-container-credentials"),
    Path("/srv/ci-fleet-signing"),
)
SYSTEMD_ROOTS = tuple(map(Path, ("/etc/systemd/system", "/run/systemd/system", "/usr/lib/systemd/system")))
HOST_REFUSAL = "validation refuses an installed fleet host or signing authority"
GIT_PROTECTION = {"GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": "/dev/null",
                  "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
                  "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
                  "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "advice.graftFileDeprecated",
                  "GIT_CONFIG_VALUE_0": "false"}


def real_run(command, cwd, env, log, timeout, run=local.run):
    return run(command, cwd, {**env, "CI_FLEET_STAGE_USER": "root"}, log, timeout)


def unprotected_fixture_environment():
    # Raw attack controls must not inherit the enclosing validator's protection.
    return {"PATH": os.defpath, "LANG": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "advice.graftFileDeprecated",
            "GIT_CONFIG_VALUE_0": "false"}


class LocalValidationTests(unittest.TestCase):
    def test_checkout_symlinks_cannot_substitute_trusted_sibling_bytes(self) -> None:
        root = self.root
        source = root / "source"
        (source / "scripts").mkdir(parents=True)
        (root / "suite/scripts").mkdir(parents=True)
        (root / "suite/scripts/local_validate.py").write_text("# trusted implementation\n")
        (root / "adopter-policy").mkdir()
        (root / "adopter-policy/delivery-policy.json").write_text("{}\n")
        (source / ".git").mkdir()
        (source / ".git/config").write_text("# generated Git metadata\n")
        for relative, target in (("scripts/local_validate.py", "../../suite/scripts/local_validate.py"),
                                 ("delivery-policy.json", "../adopter-policy/delivery-policy.json"),
                                 ("metadata-link", ".git/config"),
                                 ("directory-link", "../suite/scripts"),
                                 ("dangling-link", "../missing")):
            with self.subTest(relative=relative):
                link = source / relative
                link.symlink_to(target)
                try:
                    with self.assertRaisesRegex(ValueError, "checkout symlink leaves committed worktree"):
                        local.checkout_manifest(source)
                finally:
                    link.unlink()
        (source / "candidate.py").write_text("# committed candidate implementation\n")
        (source / "scripts/local_validate.py").symlink_to("../candidate.py")
        local.checkout_manifest(source)

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repository = self.root / "repository"
        self.repository.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        for relative in ("scripts/local_validate.py", "scripts/run_candidate_tests.py", "scripts/init.sh",
                         "scripts/validate_commits.py", "scripts/scan_committed_secrets.py",
                         "templates/config-repository/scripts/validate.py", "templates/config-repository/fleet.schema.json"):
            path = self.repository / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(Path(local.__file__).with_name(path.name).read_bytes()
                             if path.name in {"local_validate.py", "run_candidate_tests.py", "init.sh",
                                              "scan_committed_secrets.py"} else b"fixture\n")
        self.git("add", ".")
        self.git("commit", "-qm", "test: initial fixture")
        self.base = self.git("rev-parse", "HEAD")
        (self.repository / "marker").write_text("candidate\n")
        self.git("add", ".")
        self.git("commit", "-qm", "test: candidate")
        self.source = self.git("rev-parse", "HEAD")
        self.args = argparse.Namespace(repository=self.repository, repository_name="fictional/config",
                                       source=self.source, reviewed_head=None, base=self.base, main=self.source,
                                       policy_repository=self.repository, policy=self.base,
                                       output=self.root / "results", timeout=5, pr_title=None)

    def git(self, *args: str) -> str:
        return subprocess.check_output(["git", "-C", str(self.repository), *args], text=True).strip()

    def execute(self, action=None):
        commands = []
        def run(command, cwd, env, log, timeout):
            commands.append((command, cwd, dict(env)))
            log.write_bytes(f"fixture executed {len(commands)}\n".encode())
            if action:
                action(command, env, log)
            if local.PAIRED_CHECKS_PROGRAM in command:
                for index, (_, path) in enumerate(json.loads(command[-1])):
                    child_log = Path(path)
                    if not child_log.exists():
                        child_log.write_text(f"fixture child executed {len(commands)}-{index}\n")
        executor = local.load_executor()
        with patch.object(local, "load_executor", return_value=executor), patch.object(executor, "prepare_stage"), \
                patch.object(local, "ROOT", self.repository), patch.object(local, "run", run), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = local.execute(self.args)
        return code, json.loads((self.args.output / "result.json").read_text()), commands

    def test_full_report_binds_identities_and_independent_policy(self) -> None:
        self.git("commit", "--allow-empty", "-qm", "test: main context")
        self.args.main = self.git("rev-parse", "HEAD")
        self.git("commit", "--allow-empty", "-qm", "test: independent policy")
        self.args.policy = self.git("rev-parse", "HEAD")
        (self.repository / "suite-marker").touch()
        self.git("add", "suite-marker")
        self.git("commit", "-qm", "test: independent suite")
        with patch.dict(os.environ, {"GITHUB_TOKEN": "fictional", "GITHUB_EVENT_PATH": "/fictional/event"}):
            code, result, commands = self.execute()
        self.assertEqual(code, 0, result)
        self.assertEqual(result["source"], self.source)
        self.assertEqual(result["reviewed_head"], self.source)
        self.assertEqual(result["base"], self.base)
        for key in ("main", "policy", "pr_title"):
            self.assertEqual(result[key], getattr(self.args, key), key)
        self.assertEqual(result["repository"], self.args.repository_name)
        self.assertEqual(result["tree"], self.git("rev-parse", self.source + "^{tree}"))
        self.assertEqual(result["suite_revision"], self.git("rev-parse", "HEAD"))
        self.assertEqual(result["suite_tree"], self.git("rev-parse", "HEAD^{tree}"))
        self.assertEqual(result["executor_revision"], local.EXECUTOR_REVISION)
        self.assertFalse(result["prior_state_absent"])
        self.assertEqual(result["expected_skips"], [])
        combined = ""
        for check in result["results"]:
            self.assertEqual(check["status"], "passed")
            log = (self.args.output / check["log"]).read_bytes()
            self.assertEqual(check["sha256"], hashlib.sha256(log).hexdigest())
            self.assertEqual(log.count(b"$ ["), log.count(b"fixture executed ")
                             - log.count(b"Paired driver command: ") + log.count(b"fixture child executed "))
            combined += log.decode()
        for number in range(1, len(commands) + 1):
            self.assertEqual(combined.count(f"fixture executed {number}\n"), 1)
        self.assertTrue(commands)
        history = [c for c, _, _ in commands if "--head" in c or "--commit-range" in c]
        self.assertEqual([c[:2] for c in history], [["python3", "-I"]] * 2)
        self.assertTrue(all("GITHUB_TOKEN" not in env and "GITHUB_EVENT_PATH" not in env for _, _, env in commands))
        self.assertFalse(any(cwd.exists() for _, cwd, _ in commands))

    def test_fixed_suite_owns_upstream_and_derived_regression_plans(self) -> None:
        for upstream in (True, False):
            self.args.output = self.root / ("trusted-plans-" + str(upstream))
            self.args.repository_name = "RandomDevelopment/ci-fleet-config-template" if upstream else "fictional/config"
            with self.subTest(upstream=upstream):
                code, report, commands = self.execute()
                self.assertEqual(code, 0, report)
                compatibility, = [c for c, _, _ in commands if "--standalone-root" in c]
                self.assertEqual("--derived" in compatibility, not upstream)
                nested = []
                mapped = []
                for command, _, _ in commands:
                    if local.PAIRED_CHECKS_PROGRAM in command:
                        children = json.loads(command[-1])
                        self.assertEqual(len(children), 2)
                        public, candidate = (entry[0] for entry in children)
                        self.assertTrue(public[public.index("--repository") + 1].endswith("/suite"))
                        self.assertNotIn("--derived", public)
                        self.assertEqual(public[public.index("--test") + 1], candidate[candidate.index("--test") + 1])
                        for child, path in children:
                            self.assertEqual(child[:2], ["python3", "-I"])
                            self.assertTrue(child[2].endswith("/suite/scripts/run_candidate_tests.py"))
                            self.assertEqual(Path(path).parent.name, "tmp")
                            self.assertFalse(Path(path).exists())
                        nested.append(children)
                        mapped.append(candidate)
                    elif "--test" in command:
                        mapped.append(command)
                self.assertEqual(len(nested), 0 if upstream else 3)
                self.assertEqual([command[command.index("--test") + 1] for command in mapped],
                                 ["test_policy", "test_template_updater", "test_release_update",
                                  "test_local_validation", "test_executor_binding",
                                  "test_candidate_runner", "test_workflow_events"])
                for command in mapped:
                    self.assertTrue(any(part.endswith("/suite/scripts/run_candidate_tests.py")
                                        for part in command), command)
                    self.assertTrue(command[command.index("--repository") + 1].endswith("/source"), command)
                    self.assertEqual("--derived" in command, not upstream)
                    if command[command.index("--test") + 1] == "test_executor_binding":
                        self.assertEqual(command[command.index("-W") + 1], "error::ResourceWarning")
                corpora = [command for command, _, _ in commands if any(
                    command[-1].endswith("/scripts/" + module + ".py")
                    for module in ("test_policy", "test_template_updater", "test_release_update", "test_workflow_events"))]
                self.assertEqual(len(corpora), 0 if upstream else 1)
                self.assertTrue(all("/suite/scripts/" in command[-1] for command in corpora))
                self.assertFalse(any("/source/scripts/test_" in " ".join(command) for command, _, _ in commands))

    def paired_command(self, programs):
        stem = "paired-" + str(time.monotonic_ns())
        children = [([sys.executable, "-I", "-c", program] if isinstance(program, str) else program,
                     str(self.root / (stem + "-" + str(index) + ".log")))
                    for index, program in enumerate(programs)]
        return [sys.executable, "-I", "-c", local.PAIRED_CHECKS_PROGRAM, json.dumps(children)], children

    def test_paired_checks_start_both_before_waiting(self) -> None:
        ready = [self.root / ("ready-" + str(index)) for index in range(2)]
        programs = [f'''from pathlib import Path
import time
Path({str(ready[index])!r}).write_text("ready")
deadline = time.monotonic() + 3
while not Path({str(ready[1-index])!r}).exists():
    if time.monotonic() > deadline: raise RuntimeError("other check did not start")
    time.sleep(.01)
print({str(index)!r})
''' for index in range(2)]
        command, children = self.paired_command(programs)
        local.run(command, self.root, {"PATH": os.defpath}, self.root / "driver.log", 5)
        self.assertEqual([Path(path).read_text() for _, path in children], ["0\n", "1\n"])

    def test_paired_checks_wait_for_other_child_after_exit_signal_or_launch_failure(self) -> None:
        for failure in ("exit", "signal", "first-launch", "second-launch"):
            with self.subTest(failure=failure):
                complete = self.root / ("complete-" + failure)
                success = f"import time; from pathlib import Path; time.sleep(.1); Path({str(complete)!r}).write_text('done'); print('completed')"
                broken = "import sys; sys.exit(7)" if failure == "exit" else "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"
                programs = [broken, success]
                if failure.endswith("launch"):
                    programs = [[str(self.root / "missing-program")], success]
                    if failure == "second-launch":
                        programs.reverse()
                command, _ = self.paired_command(programs)
                log = self.root / ("driver-" + failure + ".log")
                with self.assertRaisesRegex(RuntimeError, "check exited 1"):
                    local.run(command, self.root, {"PATH": os.defpath}, log, 5)
                self.assertEqual(complete.read_text(), "done")
                self.assertIn("paired check launch failed" if failure.endswith("launch") else "paired check exited", log.read_text())

    def test_paired_success_requires_both_child_logs(self) -> None:
        with patch.object(local, "ROOT", self.repository), \
                patch.object(local, "run", lambda command, cwd, env, log, timeout: log.write_bytes(b"fake driver success\n")), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = local.execute(self.args)
        report = json.loads((self.args.output / "result.json").read_text())
        self.assertEqual(code, 1)
        self.assertIn("both child logs", report["error"])
        policy = next(entry for entry in report["results"] if entry["name"] == "policy")
        self.assertEqual(policy["status"], "failed")
        raw = (self.args.output / policy["log"]).read_bytes()
        self.assertEqual(raw.count(b"Missing paired child output."), 2)
        self.assertEqual(policy["sha256"], hashlib.sha256(raw).hexdigest())

    def test_paired_logs_include_late_descendant_output_before_stage_hash(self) -> None:
        ready = self.root / "late-child.pid"
        child = f'''import os, signal, time
from pathlib import Path
def cleanup(*_):
    print("late public cleanup", flush=True)
    raise SystemExit(0)
signal.signal(signal.SIGTERM, cleanup)
Path({str(ready)!r}).write_text(str(os.getpid()))
while True: time.sleep(.05)
'''
        leader = f'''import subprocess, sys, time
from pathlib import Path
subprocess.Popen([sys.executable, "-I", "-c", {child!r}])
deadline = time.monotonic() + 3
while not Path({str(ready)!r}).exists():
    if time.monotonic() > deadline: raise RuntimeError("child did not start")
    time.sleep(.01)
print("public leader", flush=True)
'''

        def action(command, env, log):
            if local.PAIRED_CHECKS_PROGRAM in command and "policy-public.log" in command[-1]:
                children = json.loads(command[-1])
                children[0][0] = [sys.executable, "-I", "-c", leader]
                children[1][0] = [sys.executable, "-I", "-c", "print('candidate leader', flush=True)"]
                real_run([*command[:-1], json.dumps(children)], self.root, env, log, 5)

        code, report, _ = self.execute(action)
        self.assertEqual(code, 0, report)
        raw = (self.args.output / "policy.log").read_bytes()
        self.assertLess(raw.index(b"public leader"), raw.index(b"late public cleanup"))
        self.assertLess(raw.index(b"late public cleanup"), raw.index(b"candidate leader"))
        self.assertIn(b"Paired driver diagnostics:", raw)
        self.assertFalse(Path("/proc/" + ready.read_text()).exists())
        policy = next(entry for entry in report["results"] if entry["name"] == "policy")
        self.assertEqual(policy["sha256"], hashlib.sha256(raw).hexdigest())

    def test_paired_failure_timeout_and_cancellation_preserve_child_logs(self) -> None:
        for failure in ("launch", "timeout", "cancel"):
            self.args.output = self.root / ("paired-failure-" + failure)
            with self.subTest(failure=failure):
                pids = []
                ready = [self.root / (failure + "-ready-" + str(index)) for index in range(2)]
                errors = []
                error_messages = []
                cancelled = threading.Event()

                def action(command, env, log):
                    if local.PAIRED_CHECKS_PROGRAM not in command or "policy-public.log" not in command[-1]:
                        return
                    children = json.loads(command[-1])
                    for index, child in enumerate(children):
                        child[0] = [sys.executable, "-I", "-c",
                                    f"import os, time; from pathlib import Path; print('child {index} pid=' + str(os.getpid()), flush=True); "
                                    f"Path({str(ready[index])!r}).touch(); time.sleep({'.1' if failure == 'launch' else '30'})"]
                    if failure == "launch":
                        children[0][0] = [str(self.root / "missing-program")]
                    previous = signal.getsignal(signal.SIGTERM)
                    worker = None
                    stop = threading.Event()
                    if failure == "cancel":
                        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
                        def cancel_ready():
                            deadline = time.monotonic() + 3
                            while not stop.wait(.005):
                                if all(path.exists() for path in ready):
                                    os.kill(os.getpid(), signal.SIGTERM)
                                    cancelled.set()
                                    return
                                if time.monotonic() >= deadline:
                                    return
                        worker = threading.Thread(target=cancel_ready)
                        worker.start()
                    try:
                        real_run([*command[:-1], json.dumps(children)], self.root, env, log,
                                 1 if failure == "timeout" else 5)
                    except BaseException as error:
                        errors.append(type(error))
                        error_messages.append(str(error))
                        raise
                    finally:
                        if worker:
                            stop.set()
                            worker.join()
                            signal.signal(signal.SIGTERM, previous)

                code, report, _ = self.execute(action)
                self.assertEqual(code, 1, report)
                self.assertEqual(errors, [{"launch": RuntimeError, "timeout": subprocess.TimeoutExpired,
                                           "cancel": RuntimeError}[failure]])
                if failure == "cancel":
                    self.assertIn("cancelled", error_messages[0])
                self.assertEqual(cancelled.is_set(), failure == "cancel")
                self.assertEqual([entry["status"] for entry in report["results"]], ["passed"] * 7 + ["failed"] + ["incomplete"] * 3)
                raw = (self.args.output / "policy.log").read_bytes()
                self.assertIn(b"child 1 pid=", raw)
                if failure != "launch":
                    self.assertTrue(all(path.exists() for path in ready))
                    self.assertIn(b"child 0 pid=", raw)
                    self.assertLess(raw.index(b"child 0 pid="), raw.index(b"child 1 pid="))
                else:
                    self.assertIn(b"paired check launch failed", raw)
                self.assertIn(b"Paired driver diagnostics:", raw)
                for line in raw.decode().splitlines():
                    if line.startswith("child "):
                        pids.append(int(line.split("pid=")[1]))
                self.assertTrue(pids)
                self.assertTrue(all(not Path(f"/proc/{pid}").exists() for pid in pids))
                policy = report["results"][7]
                self.assertEqual(policy["sha256"], hashlib.sha256(raw).hexdigest())

    def test_stage_restoration_preserves_metadata_without_shared_files(self) -> None:
        (self.repository / "tracked-link").symlink_to("marker")
        self.git("add", "tracked-link")
        self.git("commit", "-qm", "test: retain a symbolic link")
        self.source = self.git("rev-parse", "HEAD")
        self.args.source = self.args.main = self.source
        checked = []

        def inspect(command, env, log):
            if checked:
                return
            root = Path(env["CI_FLEET_VALIDATION_ROOT"]).parent
            for name in ("source", "policy", "suite"):
                target, seed = root / name, root / (name + "-seed")
                self.assertEqual(local.checkout_manifest(target), local.checkout_manifest(seed))
                origin = local.git(target, "remote", "get-url", "origin")
                self.assertEqual(origin, local.UPSTREAM if name == "suite" else str(seed))
                if name == "source":
                    self.assertEqual(local.git(target, "rev-parse", "refs/remotes/origin/main"), self.source)
                object_path = next(path for path in (seed / ".git/objects").rglob("*") if path.is_file())
                for relative in (Path("scripts/local_validate.py"), Path(".git/index"), object_path.relative_to(seed)):
                    original, restored = seed / relative, target / relative
                    self.assertFalse(os.path.samefile(original, restored), relative)
                    mode, contents = restored.stat().st_mode & 0o777, restored.read_bytes()
                    self.assertEqual(mode, original.stat().st_mode & 0o777)
                    restored.chmod(mode | 0o200)
                    restored.write_bytes(contents + b"independent mutation\n")
                    self.assertEqual(original.read_bytes(), contents)
                    restored.write_bytes(contents)
                    restored.chmod(mode)
                if (seed / "tracked-link").is_symlink():
                    self.assertTrue((target / "tracked-link").is_symlink())
                    self.assertEqual(os.readlink(target / "tracked-link"), os.readlink(seed / "tracked-link"))
                checked.append(name)

        code, report, _ = self.execute(inspect)
        self.assertEqual(code, 0, report)
        self.assertEqual(checked, ["source", "policy", "suite"])

    def test_copied_stage_mutation_fails_before_candidate_execution(self) -> None:
        original = shutil.copytree

        def tamper(source, target, *args, **kwargs):
            result = original(source, target, *args, **kwargs)
            if Path(source).name == "source-seed":
                (Path(target) / "scripts/local_validate.py").write_text("wrong copied program\n")
            return result

        with patch.object(local.shutil, "copytree", tamper):
            code, report, commands = self.execute()
        self.assertEqual(code, 1, report)
        self.assertIn("checkout changed:", report["error"])
        self.assertIn("scripts/local_validate.py", report["error"])
        self.assertEqual(commands, [])
        self.assertEqual(report["results"][0]["status"], "failed")
        self.assertNotIn("sha256", report["results"][0])
        self.assertFalse((self.args.output / report["results"][0]["log"]).exists())
        self.assertTrue(all(entry["status"] == "incomplete" for entry in report["results"][1:]))

    def test_failed_stage_leaves_remaining_coverage_incomplete(self) -> None:
        def fail(command, env, log):
            raise RuntimeError("deliberate check failure")
        code, result, _ = self.execute(fail)
        self.assertEqual(code, 1)
        self.assertEqual(result["results"][0]["status"], "failed")
        self.assertTrue(all(check["status"] == "incomplete" for check in result["results"][1:]))
        log = (self.args.output / result["results"][0]["log"]).read_bytes()
        self.assertIn(b"fixture executed 1\n", log)
        self.assertEqual(result["results"][0]["sha256"], hashlib.sha256(log).hexdigest())

    def test_git_environment_filters_host_and_supplied_overrides(self) -> None:
        supplied = {"PATH": os.defpath, "FIXTURE_VALUE": "preserve supplied value", "GIT_DIR": "/fixture/redirect",
                    "GIT_WORK_TREE": "/fixture/worktree", "GIT_INDEX_FILE": "/fixture/index",
                    "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.worktree",
                    "GIT_CONFIG_VALUE_0": "/fixture/redirect", "GIT_CONFIG_KEY_1": "core.hooksPath",
                    "GIT_CONFIG_VALUE_1": "/fixture/hooks", "GIT_NO_REPLACE_OBJECTS": "0",
                    "GIT_GRAFT_FILE": "/fixture/grafts", "GIT_OBJECT_DIRECTORY": "/fixture/objects",
                    "GIT_FUTURE_OVERRIDE": "untrusted"}
        original = dict(supplied)
        with patch.dict(os.environ, {"HOST_ONLY": "preserve host value", "GIT_DIR": "/host/redirect",
                                     "GIT_CONFIG_COUNT": "99"}, clear=True):
            controlled = local.git_environment(supplied)
            inherited = local.git_environment()
        self.assertEqual(controlled, {"PATH": os.defpath, "FIXTURE_VALUE": "preserve supplied value", **GIT_PROTECTION})
        self.assertEqual(inherited, {"HOST_ONLY": "preserve host value", **GIT_PROTECTION})
        self.assertEqual(supplied, original)

    def test_git_wrapper_ignores_replace_refs_with_stable_commit_identity(self) -> None:
        raw = unprotected_fixture_environment()
        self.assertNotIn("GIT_NO_REPLACE_OBJECTS", raw)
        command = ["git", "-C", str(self.repository)]
        original_tree = subprocess.check_output([*command, "rev-parse", self.source + "^{tree}"], env=raw, text=True).strip()
        substitute_tree = subprocess.check_output([*command, "rev-parse", self.base + "^{tree}"], env=raw, text=True).strip()
        subprocess.run([*command, "replace", self.source, self.base], env=raw, check=True)
        self.assertEqual(subprocess.check_output([*command, "rev-parse", self.source + "^{commit}"], env=raw, text=True).strip(), self.source)
        self.assertEqual(subprocess.check_output([*command, "rev-parse", self.source + "^{tree}"], env=raw, text=True).strip(), substitute_tree)
        with patch.dict(os.environ, raw, clear=True):
            local.require_commit(self.repository, self.source)
            self.assertEqual(local.git(self.repository, "rev-parse", self.source + "^{tree}"), original_tree)
            self.assertEqual(local.git(self.repository, "show", self.source + ":marker"), "candidate")

    def test_grafts_cannot_spoof_wrapper_or_execute_ancestry(self) -> None:
        raw = unprotected_fixture_environment()
        command = ["git", "-C", str(self.repository)]
        tree = subprocess.check_output([*command, "rev-parse", self.source + "^{tree}"], env=raw, text=True).strip()
        unrelated = subprocess.check_output([*command, "commit-tree", tree, "-m", "test: unrelated root"], env=raw, text=True).strip()
        grafts = self.repository / ".git/info/grafts"
        grafts.write_text(self.source + " " + unrelated + "\n")
        attack = {**raw, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": str(grafts)}
        ancestry = [*command, "merge-base", "--is-ancestor", unrelated, self.source]
        self.assertEqual(subprocess.run(ancestry, env=attack).returncode, 0)
        self.assertEqual(subprocess.run(ancestry, env={**attack, "GIT_GRAFT_FILE": "/dev/null"}).returncode, 1)
        with patch.dict(os.environ, attack, clear=True):
            with self.subTest(boundary="wrapper"):
                with self.assertRaises(subprocess.CalledProcessError):
                    local.git(self.repository, "merge-base", "--is-ancestor", unrelated, self.source)
            with self.subTest(boundary="execute"), \
                    patch.object(local, "__file__", str(self.repository / "scripts/local_validate.py")), \
                    patch.object(local, "require_execution_host"):
                self.args.base = unrelated
                code, report, commands = self.execute()
                self.assertEqual(code, 1, report)
                self.assertEqual(commands, [], report)
                self.assertIn("merge-base", report["error"])
                self.assertTrue(all(check["status"] == "incomplete" for check in report["results"]), report)

    def test_git_wrapper_and_clone_ignore_inherited_repository_redirection(self) -> None:
        raw = unprotected_fixture_environment()
        decoy = self.root / "decoy"
        subprocess.run(["git", "clone", "--quiet", "--no-local", str(self.repository), str(decoy)], env=raw, check=True)
        subprocess.run(["git", "-C", str(decoy), "checkout", "--quiet", "--detach", self.base], env=raw, check=True)
        config = (decoy / ".git/config").read_bytes()
        attack = {**raw, "GIT_DIR": str(decoy / ".git"), "GIT_WORK_TREE": str(decoy)}
        redirected = subprocess.check_output(["git", "-C", str(self.repository), "rev-parse", "--show-toplevel"], env=attack, text=True).strip()
        self.assertEqual(redirected, str(decoy))
        target = self.root / "explicit-checkout"
        with patch.dict(os.environ, attack, clear=True):
            with self.subTest(boundary="wrapper"):
                self.assertEqual(local.git(self.repository, "rev-parse", "--show-toplevel"), str(self.repository))
            with self.subTest(boundary="clone"):
                local.clone(self.repository, self.source, target, [self.source, self.base])
                self.assertEqual((target / "marker").read_text(), "candidate\n")
                self.assertEqual(local.git(target, "rev-parse", "HEAD"), self.source)
                self.assertEqual(local.git(decoy, "rev-parse", "HEAD"), self.base)
                self.assertEqual((decoy / ".git/config").read_bytes(), config)

    def test_clone_omits_optional_git_init_templates(self) -> None:
        template = self.root / "git-template"
        (template / "hooks").mkdir(parents=True)
        (template / "hooks/pre-commit.sample").write_text("unused sample hook\n")
        (template / "optional-metadata").write_text("not source content\n")
        target = self.root / "without-templates"
        original_run = subprocess.run

        def configured_init(command, **kwargs):
            if command[:2] == ["git", "init"]:
                command = ["git", "-c", "init.templateDir=" + str(template), *command[1:]]
            return original_run(command, **kwargs)

        with patch.object(local.subprocess, "run", side_effect=configured_init):
            local.clone(self.repository, self.source, target, [self.source, self.base])
        self.assertFalse((target / ".git/hooks").exists())
        self.assertFalse((target / ".git/optional-metadata").exists())
        self.assertEqual(local.git(target, "rev-parse", "HEAD"), self.source)
        self.assertEqual(local.git(target, "rev-parse", self.base + "^{commit}"), self.base)
        self.assertEqual((target / "marker").read_text(), "candidate\n")
        manifest = local.checkout_manifest(target)
        self.assertIn(".git/config", manifest)
        (target / ".git/config").write_text("changed metadata\n")
        with self.assertRaisesRegex(RuntimeError, "checkout changed"):
            local.verify_checkout(target, manifest)

    def test_stage_commands_receive_only_the_protected_git_environment(self) -> None:
        code, report, commands = self.execute()
        self.assertEqual(code, 0, report)
        self.assertTrue(commands)
        for _, _, env in commands:
            self.assertEqual({key: value for key, value in env.items() if key.startswith("GIT_")}, GIT_PROTECTION)

    def test_installed_role_markers_and_dangling_symlinks_reject(self) -> None:
        for marker in HOST_MARKERS:
            for dangling in (False, True):
                with self.subTest(marker=marker, dangling=dangling), \
                        patch.object(local.Path, "exists", lambda path: path == marker and not dangling), \
                        patch.object(local.Path, "is_symlink", lambda path: path == marker and dangling), \
                        patch.object(local.Path, "rglob", lambda path, pattern: iter(())):
                    with self.assertRaisesRegex(ValueError, HOST_REFUSAL):
                        local.require_execution_host()

    def test_installed_systemd_units_and_dangling_symlinks_reject(self) -> None:
        for root in SYSTEMD_ROOTS:
            for pattern, name in (("ci-fleet-*", "ci-fleet-fixture.service"),
                                  ("actions.runner*", "actions.runner.fixture.service")):
                marker = root / name
                for dangling in (False, True):
                    with self.subTest(marker=marker, dangling=dangling), \
                            patch.object(local.Path, "exists", lambda path: path == marker and not dangling), \
                            patch.object(local.Path, "is_symlink", lambda path: path == marker and dangling), \
                            patch.object(local.Path, "rglob", lambda path, glob: iter((marker,)) if (path, glob) == (root, pattern) else iter(())):
                        with self.assertRaisesRegex(ValueError, HOST_REFUSAL):
                            local.require_execution_host()

    def test_signing_host_rejection_precedes_git_tools_and_candidate_execution(self) -> None:
        markers = [path for path in HOST_MARKERS if path.name == "ci-fleet-signing"]
        self.assertEqual(len(markers), 4)
        for number, marker in enumerate(markers):
            for dangling in (False, True):
                self.args.output = self.root / f"signing-host-{number}-{dangling}"
                with self.subTest(marker=marker, dangling=dangling):
                    with patch.object(local.Path, "exists", lambda path: path == marker and not dangling), \
                            patch.object(local.Path, "is_symlink", lambda path: path == marker and dangling), \
                            patch.object(local.Path, "rglob", lambda path, pattern: iter(())), \
                            patch.object(local.Path, "resolve") as resolve, \
                            patch.object(local.Path, "mkdir") as mkdir, \
                            patch.object(local, "git") as git, \
                            patch.object(local.subprocess, "check_output") as tools, \
                            patch.object(local, "run") as run:
                        with self.assertRaisesRegex(ValueError, HOST_REFUSAL):
                            local.execute(self.args)
                        resolve.assert_not_called()
                        mkdir.assert_not_called()
                        git.assert_not_called()
                        tools.assert_not_called()
                        run.assert_not_called()
                    self.assertFalse(self.args.output.exists())

    def test_clean_execution_host_uses_only_scoped_marker_queries(self) -> None:
        exists, symlinks, scans = set(), set(), set()

        def missing(path):
            exists.add(path)
            return False

        def not_symlink(path):
            symlinks.add(path)
            return False

        def empty(path, pattern):
            scans.add((path, pattern))
            return iter(())

        with patch.object(local.Path, "exists", missing), \
                patch.object(local.Path, "is_symlink", not_symlink), \
                patch.object(local.Path, "rglob", empty):
            local.require_execution_host()
        self.assertEqual(exists, set(HOST_MARKERS))
        self.assertEqual(symlinks, set(HOST_MARKERS))
        self.assertEqual(scans, {(root, pattern) for root in SYSTEMD_ROOTS for pattern in ("ci-fleet-*", "actions.runner*")})

    def test_output_in_source_policy_or_executing_suite_is_rejected_before_writes(self) -> None:
        policy, suite = self.root / "independent-policy", self.root / "trusted-suite"
        for target in (policy, suite):
            subprocess.run(["git", "clone", "--quiet", "--no-local", str(self.repository), str(target)], check=True)
        self.args.repository = self.repository / "scripts"
        self.args.policy_repository = policy / "scripts"
        for protected in (self.repository, policy, suite):
            self.args.output = protected / "uncreated/nested/results"
            with self.subTest(protected=protected), \
                    patch.object(local, "__file__", str(suite / "scripts/local_validate.py")), \
                    patch.object(local, "require_worker"), patch.object(local, "require_execution_host"), \
                    patch.object(local, "load_executor"), \
                    patch.object(local, "git") as git, \
                    patch.object(local.subprocess, "check_output") as tools, patch.object(local, "run") as run:
                with self.assertRaisesRegex(ValueError, "--output must be outside Git worktrees and repositories"):
                    local.execute(self.args)
                git.assert_not_called()
                tools.assert_not_called()
                run.assert_not_called()
            self.assertFalse((protected / "uncreated").exists())
        for repository in (self.repository, policy, suite):
            self.assertEqual(local.git(repository, "status", "--porcelain", "--untracked-files=all"), "")

    def test_output_equal_to_repository_or_through_symlink_aliases_is_rejected(self) -> None:
        alias, ancestor = self.root / "repository-alias", self.root / "output-ancestor"
        alias.symlink_to(self.repository, target_is_directory=True)
        ancestor.symlink_to(self.repository / "scripts", target_is_directory=True)
        for output, repository in ((self.repository, self.repository),
                                   (alias / "uncreated/nested/results", alias / "scripts"),
                                   (self.repository / "uncreated/results", alias / "scripts"),
                                   (ancestor / "uncreated/nested/results", self.repository / "scripts")):
            with self.subTest(output=output), \
                    patch.object(local, "__file__", str(self.repository / "scripts/local_validate.py")):
                with self.assertRaisesRegex(ValueError, "--output must be outside"):
                    local.output_directory(output, repository)
        self.assertFalse((self.repository / "uncreated").exists())
        self.assertFalse((self.repository / "scripts/uncreated").exists())
        self.assertFalse((self.repository / "result.json").exists())
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")

    def test_output_in_unrelated_worktrees_uses_nearest_existing_ancestor(self) -> None:
        linked, unusual = self.root / "third-party-worktree", self.root / "whitespace repository \n"
        subprocess.run(["git", "-C", str(self.repository), "worktree", "add", "--quiet", "--detach",
                        str(linked), self.source], check=True)
        subprocess.run(["git", "init", "--quiet", str(unusual)], check=True)
        for repository in (linked, unusual):
            existing = repository / "existing space \n"
            existing.mkdir()
            output = existing / "uncreated/another-level/results"
            with self.subTest(repository=repository), \
                    patch.object(local, "__file__", str(self.repository / "scripts/local_validate.py")):
                with self.assertRaisesRegex(ValueError, "--output must be outside"):
                    local.output_directory(output, self.repository)
            self.assertFalse((existing / "uncreated").exists())
            self.assertEqual(local.git(repository, "status", "--porcelain", "--untracked-files=all"), "")
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")

    def test_external_prefix_sibling_preserves_whitespace_and_ignores_git_environment(self) -> None:
        sibling = self.root / "repository-sibling \n"
        sibling.mkdir()
        output = sibling / "new directory \n/results \t"
        with patch.object(local, "__file__", str(self.repository / "scripts/local_validate.py")), \
                patch.dict(os.environ, {"GIT_DIR": str(self.repository / ".git"), "GIT_WORK_TREE": str(sibling),
                                        "GIT_CEILING_DIRECTORIES": str(self.root)}):
            self.assertEqual(local.output_directory(output, self.repository), output.resolve())
        self.assertFalse((sibling / "new directory \n").exists())
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")

    def test_output_protects_bare_and_separate_git_directories_but_allows_external_results(self) -> None:
        bare = self.root / "bare origin \n"
        git_dir, worktree = self.root / "separate git directory", self.root / "separate-worktree"
        subprocess.run(["git", "init", "--quiet", "--bare", str(bare)], check=True)
        subprocess.run(["git", "init", "--quiet", "--separate-git-dir", str(git_dir), str(worktree)], check=True)
        subprocess.run(["git", "-C", str(git_dir), "config", "core.worktree", str(worktree)], check=True)
        external = self.root / "external/new/results"
        with patch.object(local, "__file__", str(self.repository / "scripts/local_validate.py")):
            self.assertEqual(local.output_directory(external, bare, git_dir), external.resolve())
            for protected, repository in ((bare, bare), (git_dir, git_dir), (worktree, git_dir)):
                with self.subTest(protected=protected):
                    with self.assertRaisesRegex(ValueError, "--output must be outside"):
                        local.output_directory(protected / "uncreated/nested/results", repository)
                self.assertFalse((protected / "uncreated").exists())
        self.assertFalse((self.root / "external").exists())
        self.assertEqual(local.git(worktree, "status", "--porcelain", "--untracked-files=all"), "")
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")

    def test_output_discovery_errors_and_dubious_ownership_fail_closed(self) -> None:
        output = self.root / "uncreated/nested/results"
        for code, stdout, stderr in ((128, b"", b"fatal: detected dubious ownership in repository at '/fixture'\n"),
                                     (128, b"", b"fatal: cannot read Git configuration\n"),
                                     (42, b"", b""), (0, b"relative-location\n", b"")):
            with self.subTest(code=code, stderr=stderr), \
                    patch.object(local, "__file__", str(self.repository / "scripts/local_validate.py")), \
                    patch.object(local.subprocess, "run", return_value=subprocess.CompletedProcess([], code, stdout, stderr)):
                with self.assertRaisesRegex(ValueError, "--output must be outside"):
                    local.output_directory(output, self.repository)
            self.assertFalse((self.root / "uncreated").exists())
        with patch.object(local, "__file__", str(self.repository / "scripts/local_validate.py")), \
                patch.object(local.subprocess, "run", side_effect=FileNotFoundError("Git unavailable")):
            with self.assertRaises(FileNotFoundError):
                local.output_directory(output, self.repository)
        self.assertFalse((self.root / "uncreated").exists())
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")

    def test_broken_git_marker_fallback_refuses_private_results(self) -> None:
        real_run = subprocess.run
        for dangling in (False, True):
            repository = self.root / ("broken-git-" + str(dangling))
            repository.mkdir()
            marker = repository / ".git"
            if dangling:
                marker.symlink_to(self.root / "missing-git-directory")
            else:
                marker.write_text("broken Git marker\n")

            def discovery(command, **kwargs):
                if command[:3] == ["git", "-C", str(repository)]:
                    return subprocess.CompletedProcess(command, 128, b"", b"fatal: not a git repository (or any of the parent directories): .git\n")
                return real_run(command, **kwargs)

            with self.subTest(dangling=dangling), \
                    patch.object(local, "__file__", str(self.repository / "scripts/local_validate.py")), \
                    patch.object(local.subprocess, "run", discovery):
                with self.assertRaisesRegex(ValueError, "--output must be outside"):
                    local.output_directory(repository / "uncreated/nested/results", self.repository)
            self.assertFalse((repository / "uncreated").exists())
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")

    def test_checkout_substitution_fails_before_the_next_stage(self) -> None:
        cases = [(name, "content") for name in
                 ("source", "policy", "suite", "source-seed", "policy-seed", "suite-seed")]
        cases += [("source", kind) for kind in
                  ("assume-unchanged", "index", "git-config", "mode", "symlink", "cache-symlink", "git-cache")]
        cases.append(("source-seed", "cache"))
        for checkout, kind in cases:
            with self.subTest(checkout=checkout, kind=kind):
                self.args.output = self.root / (checkout + "-" + kind)

                def tamper(command, env, log):
                    root = Path(env["CI_FLEET_VALIDATION_ROOT"]).parent / checkout
                    target = root / "scripts/local_validate.py"
                    if kind in ("assume-unchanged", "index"):
                        subprocess.run(["git", "-C", str(root), "update-index", "--assume-unchanged",
                                        "scripts/local_validate.py"], check=True, env=env)
                        if kind == "assume-unchanged":
                            target.write_text("candidate replacement\n")
                            self.assertEqual(local.git(root, "status", "--porcelain"), "")
                    elif kind == "git-config":
                        subprocess.run(["git", "-C", str(root), "config", "core.hooksPath", "/dev/null"],
                                       check=True, env=env)
                    elif kind == "mode":
                        target.chmod(target.stat().st_mode ^ 0o100)
                    elif kind == "symlink":
                        target.unlink()
                        target.symlink_to("validate_commits.py")
                    elif kind in {"cache", "cache-symlink", "git-cache"}:
                        cache = root / (".git" if kind == "git-cache" else "scripts") / "__pycache__/fixture.pyc"
                        cache.parent.mkdir()
                        if kind == "cache-symlink":
                            cache.symlink_to(target)
                        else:
                            cache.write_bytes(b"generated")
                    else:
                        target.write_text("candidate replacement\n")

                code, result, commands = self.execute(tamper)
                self.assertEqual(code, 1, result)
                path = {"index": ".git/index", "git-config": ".git/config", "git-cache": ".git/__pycache__",
                        "cache": "scripts/__pycache__", "cache-symlink": "scripts/__pycache__/fixture.pyc"}.get(
                            kind, "scripts/local_validate.py")
                self.assertIn("checkout changed:", result["error"])
                self.assertIn(f"/{checkout}", result["error"])
                self.assertIn(path, result["error"])
                self.assertEqual(result["results"][0]["status"], "failed", result)
                self.assertTrue(all(check["status"] == "incomplete" for check in result["results"][1:]), result)
                self.assertEqual(len(commands), 1)
                self.assertEqual(result["tree"], self.git("rev-parse", self.source + "^{tree}"))

    def test_generated_stage_caches_are_discarded_before_the_next_stage(self) -> None:
        observed = []

        def cache(command, env, log):
            source = Path(env["CI_FLEET_VALIDATION_ROOT"])
            root = source.parent
            paths = [root / name / "scripts/__pycache__/fixture.pyc" for name in ("source", "policy", "suite")]
            if len(command) > 2 and command[2].endswith("/validate_commits.py"):
                self.assertEqual(env["GIT_OPTIONAL_LOCKS"], "0")
                for path in paths:
                    path.parent.mkdir()
                    path.write_bytes(b"generated bytecode")
                (source / "fixture.pyc").write_bytes(b"generated bytecode")
                observed.append("created")
            elif len(command) > 2 and command[2].endswith("/scan_committed_secrets.py"):
                self.assertTrue(all(not path.exists() for path in paths))
                self.assertFalse((source / "fixture.pyc").exists())
                observed.append("clean")

        code, result, _ = self.execute(cache)
        self.assertEqual(code, 0, result)
        self.assertEqual(observed, ["created", "clean"])

    def reviewed_history(self, marker: str, first: str, last: str) -> tuple[str, str]:
        self.git("checkout", "-q", "--detach", self.base)
        (self.repository / "marker").write_text(marker)
        self.git("add", ".")
        self.git("commit", "-qm", first)
        intermediate = self.git("rev-parse", "HEAD")
        (self.repository / "marker").write_text("candidate\n")
        self.git("add", ".")
        self.git("commit", "-qm", last)
        return intermediate, self.git("rev-parse", "HEAD")

    def test_only_explicit_histories_reach_all_seeds_and_stage_checkouts(self) -> None:
        intermediate, self.args.reviewed_head = self.reviewed_history(
            "reviewed intermediate state\n", "test: reviewed intermediate", "test: reviewed source")
        self.git("checkout", "-q", "--detach", self.base)
        (self.repository / "main-marker").write_text("independent main context\n")
        self.git("add", ".")
        self.git("commit", "-qm", "test: main context")
        self.args.main = self.git("rev-parse", "HEAD")
        blob = subprocess.check_output(["git", "-C", str(self.repository), "hash-object", "-w", "--stdin"],
                                       input=b"unrelated private fixture bytes\n").decode().strip()
        tree = subprocess.check_output(["git", "-C", str(self.repository), "mktree"],
                                       input=f"100644 blob {blob}\tunrelated\n".encode()).decode().strip()
        unrelated = self.git("commit-tree", tree, "-m", "test: unrelated local history")
        self.git("branch", "unrelated-local", unrelated)
        self.git("tag", "-a", "unrelated-local", unrelated, "-m", "test: unrelated local tag")
        tag = self.git("rev-parse", "refs/tags/unrelated-local")
        inspected = []

        def inspect(command, env, log):
            if inspected:
                return
            root = Path(env["CI_FLEET_VALIDATION_ROOT"]).parent
            for name in ("source", "policy", "suite", "source-seed", "policy-seed", "suite-seed"):
                checkout = root / name
                refs = local.git(checkout, "for-each-ref", "--format=%(refname)")
                self.assertNotIn("unrelated-local", refs, name)
                for identity in (blob, tree, unrelated, tag):
                    result = subprocess.run(["git", "-C", str(checkout), "cat-file", "-e", identity],
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
                    self.assertNotEqual(result.returncode, 0, (name, identity))
            source = root / "source"
            for identity in (self.args.source, self.args.reviewed_head, self.args.main, self.base, intermediate):
                self.assertEqual(local.git(source, "rev-parse", identity + "^{commit}"), identity)
            for head in (self.args.source, self.args.reviewed_head):
                subprocess.run(["git", "-C", str(source), "merge-base", "--is-ancestor", self.base, head],
                               check=True, env=env)
            self.assertEqual(local.git(source, "rev-parse", "HEAD"), self.args.source)
            self.assertEqual(local.git(source, "rev-parse", "refs/remotes/origin/main"), self.args.main)
            inspected.append(True)

        code, result, _ = self.execute(inspect)
        self.assertEqual(code, 0, result)
        self.assertTrue(inspected)
        self.assertIn(intermediate, result["scanned_commits"])

    def test_clone_rejects_zero_identity_before_fetch(self) -> None:
        target = self.root / "invalid-checkout"
        with patch.object(local.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                local.clone(self.repository, self.source, target, [self.source, local.NO_PRIOR_STATE])
            run.assert_not_called()
        self.assertFalse(target.exists())

    def test_committed_caller_drift_fails_before_commands(self) -> None:
        helper = self.repository / "scripts/local_validate.py"
        helper.write_bytes(helper.read_bytes() + b"\n# unreviewed caller drift\n")
        self.git("add", ".")
        self.git("commit", "-qm", "test: changed caller fixture")
        code, result, commands = self.execute()
        self.assertEqual(code, 1, result)
        self.assertEqual(result["error"], "commit the reviewed validation component before running it: local_validate.py")
        self.assertEqual(commands, [])
        self.assertTrue(all(check["status"] == "incomplete" for check in result["results"]), result)

    def test_isolated_entrypoint_loads_its_absolute_trusted_helper(self) -> None:
        for name in ("subprocess.py", "local_validation_executor.py"):
            (self.repository / name).write_text("raise RuntimeError('candidate import executed')\n")
        result = subprocess.run([sys.executable, "-I", str(Path(local.__file__).resolve()), "--help"],
                                cwd=self.repository, env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(self.repository)},
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--repository", result.stdout)
        self.assertNotIn("candidate import executed", result.stderr)
        probe = f"import runpy; driver = runpy.run_path({local.__file__!r}); print(driver['load_executor']().__file__)"
        result = subprocess.run([sys.executable, "-I", "-c", probe], cwd=self.repository,
                                capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.strip(), str(local.EXECUTOR_PATH))

    def test_candidate_helper_cannot_replace_installed_executor(self) -> None:
        for name in ("executor.py", "local_validation_executor.py", "ci_fleet_executor.py"):
            (self.repository / name).write_text("raise RuntimeError('candidate helper executed')\n")
        log = self.root / "shared-executor.log"
        with patch.object(sys, "path", [str(self.repository), *sys.path]):
            self.assertEqual(Path(local.load_executor().__file__), local.EXECUTOR_PATH)
            local.run([sys.executable, "-I", "-c", "print('shared executor used')"],
                      self.repository, {"PATH": "/usr/bin:/bin"}, log, 5)
        self.assertEqual(log.read_text(), "shared executor used\n")

    def test_skip_count_in_valid_title_is_logged_without_failing_validation(self) -> None:
        self.args.pr_title = "ci: document skipped=1"
        code, result, commands = self.execute()
        self.assertEqual(code, 0, result)
        self.assertEqual(result["pr_title"], self.args.pr_title)
        title, = [command for command, _, _ in commands if "--pr-title" in command]
        self.assertEqual(title[:2], ["python3", "-I"])
        self.assertEqual(title[-2:], ["--pr-title", self.args.pr_title])
        self.assertIn("$ " + json.dumps(title), (self.args.output / "commits.log").read_text())

    def test_unexpected_skip_fails_instead_of_claiming_full_coverage(self) -> None:
        def skip(command, env, log):
            with log.open("ab") as output:
                output.write(b"OK (skipped=1)\n")
        code, result, _ = self.execute(skip)
        self.assertEqual(code, 1)
        self.assertIn("unexpected skipped", result["error"])

    def test_paired_output_skip_still_records_both_children_and_driver(self) -> None:
        def skip(command, env, log):
            if local.PAIRED_CHECKS_PROGRAM in command:
                public, candidate = json.loads(command[-1])
                Path(public[1]).write_bytes(b"SKIP missing tool\n")
                Path(candidate[1]).write_bytes(b"candidate completed\n")

        code, result, _ = self.execute(skip)
        self.assertEqual(code, 1, result)
        self.assertIn("unexpected skipped", result["error"])
        log = (self.args.output / "policy.log").read_bytes()
        for output in (b"SKIP missing tool", b"candidate completed", b"Paired driver diagnostics:\nfixture executed"):
            self.assertIn(output, log)

    def test_wrong_integrated_tree_and_missing_identities_fail(self) -> None:
        self.args.reviewed_head = self.base
        code, result, commands = self.execute()
        self.assertEqual(code, 1)
        self.assertIn("trees differ", result["error"])
        self.assertEqual(commands, [])
        self.args.output = self.root / "missing-results"
        self.args.source = "f" * 40
        code, result, _ = self.execute()
        self.assertEqual(code, 1)
        self.assertEqual(result["status"], "failed")

    def test_invalid_reviewed_head_fails_before_history_selection(self) -> None:
        for value in ("", "HEAD"):
            with self.subTest(reviewed_head=value):
                self.args.reviewed_head = value
                self.args.output = self.root / ("invalid-" + value)
                code, result, commands = self.execute()
                self.assertEqual(code, 1, result)
                self.assertEqual(result["reviewed_head"], value)
                self.assertIn("full available commit SHAs", result["error"])
                self.assertNotIn("scanned_commits", result)
                self.assertEqual(commands, [])

    def test_reviewed_head_with_matching_tree_must_descend_from_base(self) -> None:
        self.args.reviewed_head = self.git("commit-tree", "HEAD^{tree}", "-m", "test: unrelated reviewed head")
        code, result, commands = self.execute()
        self.assertEqual(code, 1, result)
        self.assertIn("merge-base", result["error"])
        self.assertIn(self.args.reviewed_head, result["error"])
        self.assertEqual(commands, [])

    def test_original_reviewed_history_is_included_after_squash(self) -> None:
        intermediate, self.args.reviewed_head = self.reviewed_history(
            "removed intermediate secret\n", "test: removed intermediate state", "test: identical final tree")
        code, result, commands = self.execute()
        self.assertEqual(code, 0, result)
        self.assertEqual(result["reviewed_head"], self.args.reviewed_head)
        self.assertEqual(result["scanned_commits"], [self.source, intermediate, self.args.reviewed_head])
        self.assertEqual([c[-1] for c, _, _ in commands if "--commit-range" in c],
                         [self.base + ".." + head for head in (self.source, self.args.reviewed_head)])

    def test_syntax_checks_each_nested_script_and_fails_on_missing_inputs(self) -> None:
        nested = self.repository / "scripts/extra tools"
        nested.mkdir()
        (nested / "a.sh").write_text("#!/bin/bash\ntrue\n")
        (nested / "z.sh").write_text("if then\n")
        (nested / "broken.py").write_text("if then\n")
        (self.repository / "py_compile.py").write_text("raise SystemExit(0)\n")
        self.git("add", ".")
        commands = local.syntax_commands(self.repository)
        for tool, filename in (("bash", "z.sh"), ("python3", "broken.py")):
            with self.subTest(tool=tool):
                command = next(c for c in commands if c[0] == tool and any(filename in arg for arg in c))
                result = subprocess.run(command, cwd=self.repository, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(filename, result.stderr)
        shellcheck = next(c for c in commands if c[0] == "shellcheck")
        self.assertIn("scripts/extra tools/z.sh", shellcheck)
        self.git("rm", "-qf", "--", "scripts/*.sh")
        with self.assertRaisesRegex(ValueError, "shell and Python"):
            local.syntax_commands(self.repository)
        with patch.object(subprocess, "check_output", side_effect=subprocess.CalledProcessError(1, "git")), \
                self.assertRaises(subprocess.CalledProcessError):
            local.syntax_commands(self.repository)

    def test_range_scan_uses_only_the_independent_scanner_and_rejects_removed_files(self) -> None:
        suite = Path(__file__).resolve().parents[1]
        policy = self.root / "policy"
        scanner = policy / "scripts/scan_committed_secrets.py"
        scanner.parent.mkdir(parents=True)
        scanner.write_bytes((suite / "scripts/scan_committed_secrets.py").read_bytes())
        intermediate, reviewed = self.reviewed_history(
            "ghp_" + "x" * 20, "test: intermediate finding", "test: clean final tree")
        (self.repository / "scripts/scan_committed_secrets.py").write_text("raise SystemExit(0)\n")
        ranges = [self.base + ".." + head for head in (self.source, reviewed)]
        commits = [self.source, intermediate, reviewed]
        commands = local.history_commands(self.repository, policy, suite, ranges, commits)
        self.assertEqual([c[-2:] for c in commands], [["--commit-range", revision] for revision in ranges])
        self.assertTrue(all(c[:3] == ["python3", "-I", str(scanner)] for c in commands))
        clean, removed = (subprocess.run(c, capture_output=True, text=True) for c in commands)
        self.assertEqual(clean.returncode, 0, clean.stderr)
        self.assertEqual(removed.returncode, 1, removed.stderr)
        self.assertIn(intermediate + ":marker:1", removed.stderr)
        scanner.write_text("import sys\nassert sys.argv[-2] == '--commit'\n"
                           f"sys.exit(sys.argv[-1] == {intermediate!r})\n")
        commands = local.history_commands(self.repository, policy, suite, ranges, commits)
        self.assertEqual([c[-2:] for c in commands], [["--commit", commit] for commit in commits])
        for command in commands:
            self.assertEqual(command[:3], ["python3", "-I", str(scanner)])
            self.assertEqual(subprocess.run(command).returncode, int(command[-1] == intermediate))

    def test_zero_base_scans_removed_secret_and_all_commit_policy(self) -> None:
        (self.repository / ".env").write_text("EXAMPLE=fictional\n")
        self.git("add", ".")
        self.git("commit", "-qm", "test: add later removed secret file")
        removed = self.git("rev-parse", "HEAD")
        self.git("rm", "-q", ".env")
        self.git("commit", "-qm", "test: remove secret file")
        self.args.source = self.git("rev-parse", "HEAD")
        self.args.main = self.args.source
        self.args.base = local.NO_PRIOR_STATE
        expected = self.git("rev-list", "--reverse", self.args.source).splitlines()

        def scan(command, env, log):
            if "scan_committed_secrets.py" in " ".join(command):
                real_run(command, Path(env["CI_FLEET_VALIDATION_ROOT"]), env, log, 5)

        with patch.object(local, "clone", wraps=local.clone) as clone:
            code, result, commands = self.execute(scan)
        self.assertTrue(clone.call_args_list)
        for call in clone.call_args_list:
            self.assertNotIn(local.NO_PRIOR_STATE, call.args[-1])
        self.assertEqual(code, 1, result)
        self.assertTrue(result["prior_state_absent"])
        self.assertEqual(result["base"], local.NO_PRIOR_STATE)
        self.assertEqual(result["scanned_commits"], expected)
        self.assertIn(removed, result["scanned_commits"])
        validators = [c for c, _, _ in commands if len(c) > 2 and c[2].endswith("/validate_commits.py")]
        self.assertEqual([c[-4:] for c in validators], [["--base", "", "--head", head] for head in expected])
        self.assertTrue(all(c[:2] == ["python3", "-I"] for c in validators))
        self.assertEqual(result["results"][0]["status"], "passed")
        self.assertEqual(result["results"][1]["status"], "failed")
        self.assertEqual([c[-1] for c, _, _ in commands if "--commit-range" in c], [self.args.source])

    def test_nonzero_base_requires_its_own_fleet_in_both_policy_stages(self) -> None:
        trusted = Path(__file__).resolve().parents[1]
        fleet = self.repository / "fleet.json"
        fleet.mkdir()
        (fleet / "README").touch()
        self.git("add", "fleet.json")
        self.git("commit", "-qm", "test: directory instead of a fleet file")
        directory_base = self.git("rev-parse", "HEAD")
        self.git("rm", "-qr", "fleet.json")
        shutil.copyfile(trusted / "fleet.json", fleet)
        shutil.copytree(trusted / "examples/multi-host", self.repository / "examples/multi-host")
        self.git("add", ".")
        self.git("commit", "-qm", "test: introduce configuration")
        self.git("replace", self.base, "HEAD")
        for base, static in itertools.product((self.base, directory_base), ("true", "false")):
            with self.subTest(base=base, static=static):
                result = subprocess.run(
                    ["bash", str(trusted / "scripts/validate-local-configuration.sh")],
                    env={"PATH": os.defpath, "CI_FLEET_VALIDATION_ROOT": str(self.repository),
                         "CI_FLEET_VALIDATOR_ROOT": str(trusted), "CI_FLEET_VALIDATION_BASE": base,
                         "CI_FLEET_TEMPLATE_FIXTURES": "true", "CI_FLEET_CONFIG_ONLY": "true",
                         "CI_FLEET_STATIC_ENGINE_POLICY": static},
                    capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("nonzero base is missing its committed fleet.json", result.stderr)

    def test_zero_base_does_not_admit_root_controller_network_policy(self) -> None:
        trusted = Path(__file__).resolve().parents[1]
        source = self.root / "initial-config"
        (source / "examples/multi-host").mkdir(parents=True)
        shutil.copy2(trusted / "examples/multi-host/fleet.json", source / "examples/multi-host/fleet.json")
        config = json.loads((trusted / "fleet.json").read_text())
        name, controller = next(iter(config["controllers"].items()))
        controller["docker_network_policy"] = {"networks_per_runner": 1, "reserve_subnets": 1,
            "default_address_pools": [{"base": "198.51.100.0/24", "size": 28}]}
        (source / "fleet.json").write_text(json.dumps(config))
        (source / "engine-rollout-evidence.json").write_text(json.dumps({"schema_version": 1,
            "status_reporting_engine_capabilities": {name: {"engine_ref": controller["engine_ref"],
                "status_reporting_config": False, "required_status_reporting": False,
                "docker_network_policy_config": True}}}))
        for args in (("init", "-q"), ("add", "."),
                     ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "test: initial network policy")):
            subprocess.run(["git", "-C", str(source), *args], check=True, stdout=subprocess.DEVNULL)
        result = subprocess.run(["bash", str(trusted / "scripts/validate-local-configuration.sh")], cwd=source,
            env={"PATH": "/usr/bin:/bin", "CI_FLEET_VALIDATION_ROOT": str(source),
                 "CI_FLEET_VALIDATION_BASE": local.NO_PRIOR_STATE, "CI_FLEET_VALIDATOR_ROOT": str(trusted),
                 "CI_FLEET_TEMPLATE_FIXTURES": "true", "CI_FLEET_CONFIG_ONLY": "true"},
            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("must be omitted from a new controller", result.stdout)

    def test_trusted_python_does_not_import_candidate_subprocess(self) -> None:
        (self.repository / "subprocess.py").write_text("raise RuntimeError('candidate import executed')\n")
        validator = self.root / "trusted.py"
        validator.write_text("import subprocess, sys; print(sys.flags.isolated, subprocess.__file__)\n")
        log_path = self.root / "isolation.log"
        local.run(["python3", "-I", str(validator)], self.repository,
                  {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(self.repository)}, log_path, 5)
        self.assertRegex(log_path.read_text(), r"^1 .+/subprocess\.py\n$")

    def descendant_command(self, *, graceful=False, status=0):
        ready = self.root / ("descendant-ready-" + str(time.monotonic_ns()))
        cleaned = ready.with_suffix(".cleaned")
        handler = (f"def cleanup(*_):\n Path({str(cleaned)!r}).write_text('cleaned\\n')\n raise SystemExit(0)\n"
                   "signal.signal(signal.SIGTERM, cleanup)\n") if graceful else "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        child = ("import os, signal, time\nfrom pathlib import Path\n" + handler +
                 f"Path({str(ready)!r}).write_text(str(os.getpid()) + ' ' + str(os.getpgrp()))\n"
                 "while True: time.sleep(0.05)\n")
        leader = ("import subprocess, sys, time\nfrom pathlib import Path\n"
                  f"child = subprocess.Popen([sys.executable, '-c', {child!r}])\n"
                  "deadline = time.monotonic() + 5\n"
                  f"while not Path({str(ready)!r}).exists():\n"
                  " if child.poll() is not None or time.monotonic() > deadline: raise RuntimeError('child did not start')\n"
                  " time.sleep(0.01)\n" +
                  ("time.sleep(30)\n" if status is None else f"sys.exit({status})\n"))

        def cleanup():
            if ready.exists():
                pid, _ = map(int, ready.read_text().split())
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

        self.addCleanup(cleanup)
        return [sys.executable, "-c", leader], ready, cleaned

    def assert_descendant_stopped(self, ready):
        for pid in map(int, ready.read_text().split()):
            self.assertFalse(Path(f"/proc/{pid}").exists(), "a child was not reaped before the system manager returned")

    def test_missing_cgroup_v2_fails_before_starting_a_command(self) -> None:
        controllers = Path("/sys/fs/cgroup/cgroup.controllers")
        is_file = Path.is_file
        log = self.root / "missing-cgroup.log"
        with patch.object(local.Path, "is_file", lambda path: path != controllers and is_file(path)), \
                patch.object(local.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(RuntimeError, "cgroup v2"):
                local.run([sys.executable, "-c", "pass"], self.root, {}, log, 5)
            popen.assert_not_called()
            with patch.object(local, "require_execution_host") as host, \
                    patch.object(local.Path, "resolve") as resolve, \
                    patch.object(local.Path, "mkdir") as mkdir, \
                    patch.object(local, "git") as git, \
                    patch.object(local.subprocess, "check_output") as tools, \
                    patch.object(local, "run") as run:
                with self.assertRaisesRegex(RuntimeError, "cgroup v2"):
                    local.execute(self.args)
                host.assert_not_called()
                resolve.assert_not_called()
                mkdir.assert_not_called()
                git.assert_not_called()
                tools.assert_not_called()
                run.assert_not_called()
        self.assertFalse(self.args.output.exists())
        self.assertFalse(log.exists())

    def test_main_reports_preflight_errors_without_allocating_results(self) -> None:
        arguments = [str(local.__file__), "--repository", str(self.repository),
                     "--repository-name", self.args.repository_name, "--source", self.source,
                     "--base", self.base, "--main", self.source,
                     "--policy-repository", str(self.repository), "--policy", self.base,
                     "--output", str(self.args.output)]
        for error in (OSError("preflight I/O denied"), ValueError(HOST_REFUSAL), RuntimeError("preflight denied")):
            with self.subTest(error=type(error).__name__), \
                    patch.object(sys, "argv", arguments), patch.object(local.signal, "signal"), \
                    patch.object(local, "require_worker", side_effect=error), \
                    patch.object(local, "require_execution_host") as host, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(local.main(), 2)
                self.assertEqual(stderr.getvalue(), str(error) + "\n")
                host.assert_not_called()
            self.assertFalse(self.args.output.exists())

    def test_successful_leader_fails_when_descendant_requires_sigkill(self) -> None:
        command, ready, _ = self.descendant_command()
        with patch.object(local, "CLEANUP_GRACE_SECONDS", 0.2):
            with self.assertRaises(RuntimeError):
                local.run(command, self.root, {"PATH": "/usr/bin:/bin"}, self.root / "forced-cleanup.log", 5)
        self.assert_descendant_stopped(ready)

    def test_graceful_descendant_cleanup_preserves_success(self) -> None:
        command, ready, cleaned = self.descendant_command(graceful=True)
        with patch.object(local, "CLEANUP_GRACE_SECONDS", 2):
            local.run(command, self.root, {"PATH": "/usr/bin:/bin"}, self.root / "graceful-cleanup.log", 5)
        self.assertEqual(cleaned.read_text(), "cleaned\n")
        self.assert_descendant_stopped(ready)

    def test_forced_cleanup_preserves_original_failure_or_timeout(self) -> None:
        for status in (3, None):
            with self.subTest(status=status):
                command, ready, _ = self.descendant_command(status=status)
                log = self.root / ("failure-" + str(status) + ".log")
                with patch.object(local, "CLEANUP_GRACE_SECONDS", 0.2):
                    if status is None:
                        with self.assertRaises(subprocess.TimeoutExpired):
                            local.run(command, self.root, {"PATH": "/usr/bin:/bin"}, log, 1)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "check exited 3"):
                            local.run(command, self.root, {"PATH": "/usr/bin:/bin"}, log, 5)
                self.assert_descendant_stopped(ready)
                ready.unlink()

    def test_actions_states_do_not_change_local_plan(self) -> None:
        plans = []
        for flag in (None, "true", "false"):
            self.args.output = self.root / ("result-" + str(flag))
            variables = {"CI_FLEET_HOSTED_VALIDATION": flag} if flag else {}
            with patch.dict(os.environ, variables, clear=True):
                code, report, commands = self.execute()
            self.assertEqual(code, 0, report)
            self.assertEqual([r["name"] for r in report["results"]], list(local.CHECKS))
            self.assertTrue(commands)
            plans.append([[arg.replace(str(cwd.parent), "<work>") for arg in command] for command, cwd, _ in commands])
        self.assertEqual(plans[1:], [plans[0], plans[0]])
        self.assertFalse((self.repository / ".github/workflows/validate.yml").exists())

    def test_missing_tool_keeps_all_checks_incomplete(self) -> None:
        original = subprocess.check_output
        def output(command, **kwargs):
            if command == ["shellcheck", "--version"]:
                raise FileNotFoundError("shellcheck is required")
            return original(command, **kwargs)
        with patch.object(local.subprocess, "check_output", output):
            code, result, commands = self.execute()
        self.assertEqual(code, 1)
        self.assertIn("shellcheck", result["error"])
        self.assertEqual(commands, [])
        self.assertTrue(all(r["status"] == "incomplete" for r in result["results"]))

    def test_trusted_checks_precede_candidate_initializer(self) -> None:
        self.args.repository_name = "RandomDevelopment/ci-fleet-config-template"
        self.args.main = self.base
        with patch.object(local, "clone", wraps=local.clone) as clone:
            code, report, commands = self.execute()
        self.assertEqual(code, 0, report)
        self.assertEqual(clone.call_args_list[0].args[-1], [self.source, self.base])
        root = commands[0][1].parent
        source, policy, suite = (root / name for name in ("source", "policy", "suite"))
        adapter = ["bash", str(suite / "scripts/validate-local-configuration.sh")]

        def test_command(module):
            flags = ["-W", "error::ResourceWarning"] if module == "test_executor_binding" else []
            return ["python3", "-I", *flags, str(suite / "scripts/run_candidate_tests.py"),
                    "--repository", str(source), "--test", module]

        stages = {
            "commits": [["python3", "-I", str(policy / "scripts/validate_commits.py"),
                         "--base", self.base, "--head", self.source]],
            "history-secrets": [["python3", "-I", str(policy / "scripts/scan_committed_secrets.py"),
                                 "--repository", str(source), "--commit-range", self.base + ".." + self.source]],
            "syntax": [["bash", "-ec"], ["shellcheck"], ["python3", "-I", "-m", "py_compile"]],
            "engine-policy": [adapter],
            "configuration": [adapter],
            "core-compatibility": [["python3", str(suite / "scripts/test_core_compatibility.py"),
                                    "--standalone-root", str(source)]],
            "initializer": [adapter],
            "policy": [test_command("test_policy")],
            "updater": [test_command("test_template_updater")],
            "release-update": [test_command("test_release_update")],
            "harness": [test_command(name) for name in ("test_local_validation", "test_executor_binding",
                                                      "test_candidate_runner", "test_workflow_events")],
        }
        self.assertEqual([entry["name"] for entry in report["results"]], list(stages))
        expected = [(stage, cmd) for stage, plan in stages.items() for cmd in plan]
        for number, ((stage, cmd), (command, cwd, env)) in enumerate(zip(expected, commands, strict=True), 1):
            with self.subTest(stage=stage, number=number):
                self.assertIn(f"fixture executed {number}\n", (self.args.output / (stage + ".log")).read_text())
                self.assertEqual(command[:len(cmd)] if stage == "syntax" else command, cmd)
                self.assertEqual(cwd, source)
                self.assertEqual(env["CI_FLEET_STAGE_USER"], "root" if stage == "harness" else "ci-fleet-validation")
                self.assertEqual(env["CI_FLEET_VALIDATION_ROOT"], str(source))
                self.assertEqual(env["CI_FLEET_VALIDATION_BASE"], self.base)
                validator = policy / "templates/config-repository" if stage == "engine-policy" else suite
                self.assertEqual(env["CI_FLEET_VALIDATOR_ROOT"], str(validator))
                self.assertEqual(env["CI_FLEET_STATIC_ENGINE_POLICY"], str(stage == "engine-policy").lower())
                self.assertEqual(env["CI_FLEET_CONFIG_ONLY"], str(stage in {"engine-policy", "configuration"}).lower())
                self.assertEqual(env["CI_FLEET_INITIALIZER_ONLY"], str(stage == "initializer").lower())

    def test_workflow_requires_opt_in_and_calls_same_suite(self) -> None:
        workflow_path = Path(__file__).resolve().parents[1] / ".github/workflows/validate.yml"
        if not workflow_path.exists():
            self.assertTrue((workflow_path.parents[2] / "scripts/local_validate.py").is_file())
            return
        workflow = workflow_path.read_text()
        self.assertIn("vars.CI_FLEET_HOSTED_VALIDATION == 'true'", workflow)
        self.assertIn("vars.CI_FLEET_VALIDATOR_REVISION", workflow)
        self.assertIn('python3 -I "$GITHUB_WORKSPACE/.ci-fleet-suite/scripts/local_validate.py"', workflow)
        self.assertIn("contents: read", workflow)
        self.assertNotIn("self-hosted", workflow)
        self.assertNotIn("contents: write", workflow)


if __name__ == "__main__":
    unittest.main()
