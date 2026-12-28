#!/usr/bin/env python3
"""Focused updater tests using fictional releases and unrelated adopters."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

import update_template as updater

ROOT = Path(__file__).resolve().parents[1]


class WorkflowTests(unittest.TestCase):
    def test_absent_token_skips_and_configured_token_runs_updater(self) -> None:
        workflow = (ROOT / ".github/workflows/template-update.yml").read_text()
        self.assertNotIn("continue-on-error:", workflow)
        opt_in = workflow.split("      - name: Check updater opt-in\n", 1)[1].split("      - name: ", 1)[0]
        admission = textwrap.dedent(opt_in.split("        run: |\n", 1)[1])
        checkout = workflow.split("      - name: Check out the adopter's default branch\n", 1)[1].split("      - name: ", 1)[0]
        proposal = workflow.split("      - name: Propose a template release update\n", 1)[1]
        self.assertIn("        id: opt-in\n", opt_in)
        for step in (opt_in, proposal):
            self.assertIn("        env:\n          GH_TOKEN: ${{ secrets.TEMPLATE_UPDATER_TOKEN }}\n", step)
        for step in (checkout, proposal):
            self.assertIn("        if: steps.opt-in.outputs.enabled == 'true'\n", step)
        self.assertIn("        uses: actions/checkout@", checkout)
        self.assertIn("          ref: ${{ github.event.repository.default_branch }}\n", checkout)
        self.assertIn("          persist-credentials: false\n", checkout)
        script = textwrap.dedent(proposal.split("        run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "calls"
            for name in ("gh", "git", "python3"):
                stub = root / name
                stub.write_text(f"#!/bin/sh\nprintf '%s\\n' {name} \"$@\" >> '{marker}'\n")
                stub.chmod(0o755)
            commands = ["gh", "auth", "setup-git", "git", "config", "user.name", "Template updater",
                        "git", "config", "user.email", "template-updater@users.noreply.github.com",
                        "python3", "scripts/update_template.py"]
            for token, expected in (("", []), ("configured", commands)):
                with self.subTest(configured=bool(token)):
                    marker.unlink(missing_ok=True)
                    output = root / "outputs"
                    output.unlink(missing_ok=True)
                    env = {**os.environ, "GH_TOKEN": token, "PATH": f"{root}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(output)}
                    result = subprocess.run(["bash", "-e", "-c", admission], env=env, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(output.read_text(), "enabled=" + ("true" if token else "false") + "\n")
                    self.assertFalse(marker.exists(), "opt-in check invoked a checkout or updater tool")
                    if output.read_text() == "enabled=true\n":
                        result = subprocess.run(["bash", "-e", "-c", script], env=env, capture_output=True, text=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                    calls = marker.read_text().splitlines() if marker.exists() else []
                    self.assertEqual(calls, expected)
                    if not token:
                        self.assertIn("Template updates are disabled", result.stdout)
                        result = subprocess.run(["bash", "-e", "-c", script], env=env, capture_output=True, text=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertFalse(marker.exists(), "proposal ran tools without its own token")


class UpdaterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.template = self.directory / "template"
        self.adopter = self.directory / "adopter"
        self.addCleanup(os.chdir, Path.cwd())
        for repository in (self.template, self.adopter):
            repository.mkdir()
            os.chdir(repository)
            updater.git("init", "-q", "-b", "main")
            updater.git("config", "user.name", "Updater test")
            updater.git("config", "user.email", "updater@example.invalid")
        self.compatibility = json.loads((ROOT / "template-compatibility.json").read_text())
        self.write(self.template, "template-compatibility.json", self.compatibility)
        self.write(self.template, "fleet.json", {
            "schema_version": 3,
            "organization": {"slug": "fictional-template"},
            "controllers": {"ci": {"engine_ref": "2" * 40}},
            "environments": {"production": {"automatic": False, "requires_approval": True,
                                            "required_secret_names": ["DEPLOY_AUTH"]}},
        })
        self.write(self.template, "engine-rollout-evidence.json", {"template": True})
        self.write(self.template, "validator.txt", "original\n")
        self.write(self.template, "delivery/policy.json", {"automatic": False})
        self.baseline = self.release("v1.2.0")
        for path in self.template.rglob("*"):
            if path.is_file() and ".git" not in path.parts:
                relative = path.relative_to(self.template)
                self.write(self.adopter, str(relative), path.read_text())
        fleet = json.loads((self.adopter / "fleet.json").read_text())
        fleet["organization"]["slug"] = "fictional-adopter"
        next(iter(fleet["controllers"].values()))["engine_ref"] = "1" * 40
        fleet["environments"]["production"]["required_secret_names"] = ["CUSTOM_DEPLOY_AUTH"]
        self.write(self.adopter, "fleet.json", fleet)
        self.write(self.adopter, "engine-rollout-evidence.json", {"adopter": "active"})
        self.write(self.adopter, "next-engine-rollout-evidence.json", {"adopter": "next"})
        self.write(self.adopter, "delivery/policy.json", {"automatic": False, "owner": "adopter"})
        self.write(self.adopter, "delivery-policy.json", {"owner": "adopter"})
        self.write(self.adopter, ".github/template-updater.json", {"preserve": ["delivery", "delivery-policy.json"]})
        self.write(self.adopter, "TEMPLATE_RELEASE", f"v1.2.0 {self.baseline['oid']}\n")
        self.write(self.adopter, "adopter-only.txt", "keep me\n")
        os.chdir(self.adopter)
        self.head = self.commit_adopter("unrelated adopter")

    def commit_adopter(self, message: str) -> str:
        updater.git("add", ".")
        updater.git("commit", "-qm", message)
        return updater.git("rev-parse", "HEAD")

    def branch_protection(self) -> dict:
        return {"required_pull_request_reviews": {"required_approving_review_count": 1, "dismiss_stale_reviews": True},
                "enforce_admins": {"enabled": True},
                "required_status_checks": {"strict": True, "checks": [{"context": "validate"}]}}

    def assert_manual_report(self, proposed: str, head: str) -> dict:
        entries = updater.tree(proposed)
        self.assertIn(updater.STATUS, entries)
        del entries[updater.STATUS]
        self.assertEqual(entries, updater.tree(head))
        report = json.loads(updater.read_file(proposed, updater.STATUS))
        self.assertTrue(report["manual_handling"])
        return report["release"]

    def write(self, root: Path, name: str, value) -> None:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps(value) + "\n")

    def release(self, tag: str) -> dict:
        os.chdir(self.template)
        updater.git("add", ".")
        updater.git("commit", "--allow-empty", "-qm", tag)
        updater.git("tag", "-a", tag, "-m", tag)
        commit = updater.git("rev-parse", "HEAD")
        oid = updater.git("rev-parse", tag)
        os.chdir(self.adopter)
        updater.git("fetch", "--no-tags", str(self.template), f"refs/tags/{tag}")
        return {"tag": tag, "commit": commit, "oid": oid,
                "core": self.compatibility["reviewed_core"]["commit"],
                "compatibility": json.loads(json.dumps(self.compatibility))}

    def metadata(self, release: dict) -> dict:
        metadata = {"tag_name": release["tag"], "draft": False, "prerelease": False,
                "published_at": "2026-10-11T00:00:00Z", "body":
                f"- Annotated tag object ID: `{release['oid']}`\n"
                f"- Template commit: `{release['commit']}`\n"
                f"- Reviewed ci-fleet commit: `{release['core']}`\n"}
        boundary = release["compatibility"].get("deployment_policy_boundary")
        if boundary and boundary["version"] >= 2:
            deployer_core = boundary["standalone_deployer"]["reviewed_core"]["commit"]
            metadata["body"] += f"- Reviewed deployer ci-fleet commit: `{deployer_core}`\n"
        return metadata

    def test_initial_release_without_boundary_requires_manual_migration(self):
        # Published v1.0.0 predates the deployment policy boundary.
        self.compatibility = {
            "schema_version": 1,
            "reviewed_core": {
                "repository": "RandomDevelopment/ci-fleet",
                "commit": "0aed0d7e85e10050028b7d11fb12b84b3619e638",
                "embedded_template_path": "templates/config-repository",
            },
            "template_contract": {
                "fleet_schema_version": 3, "schema": "fleet.schema.json", "validator": "scripts/validate.py",
                "initializer": "scripts/init.py", "rollout_evidence": "engine-rollout-evidence.json",
            },
        }
        self.write(self.template, "template-compatibility.json", self.compatibility)
        original = self.release("v1.0.0")
        with patch.object(updater, "SOURCE", str(self.template)):
            with self.assertRaisesRegex(ValueError, "rewritten"):
                updater.verify_release(self.metadata(original))
            with patch.object(updater, "INITIAL_OID", original["oid"]):
                verified = updater.verify_release(self.metadata(original), original["oid"])
            proposed, reasons = updater.prepare_tree(self.head, verified, self.baseline)
            self.assertTrue(any("Deployment policy" in reason for reason in reasons), reasons)
            self.assert_manual_report(proposed, self.head)
            later = self.release("v1.3.0")
            with self.assertRaisesRegex(ValueError, "boundary"):
                updater.verify_release(self.metadata(later))

    def test_publish_uses_conventional_commit_and_pr_subjects(self):
        for reasons in ([], ["manual migration"]):
            with self.subTest(reasons=reasons), patch.object(updater, "run") as gh, \
                    patch.object(updater, "git", return_value="commit") as git:
                updater.publish("fictional/config", "main", self.head, None, "tree", self.baseline, reasons, None)
                title = gh.call_args.args[gh.call_args.args.index("--title") + 1]
                self.assertRegex(title, r"^chore: [a-z].* v1\.2\.0$")
                git.assert_any_call("commit-tree", "tree", "-p", self.head, "-m", title)

    def test_update_preserves_fleet_policy_evidence_and_extra_files_without_ancestry(self) -> None:
        self.write(self.template, "validator.txt", "updated\n")
        self.write(self.template, "fleet.json", {"schema_version": 3, "controllers": {"template": {}}})
        (self.template / "engine-rollout-evidence.json").unlink()
        self.write(self.template, "next-engine-rollout-evidence.json", {"template": "replace"})
        self.write(self.template, "delivery/policy.json", {"automatic": True})
        self.write(self.template, "delivery-policy.json", {"owner": "template"})
        self.write(self.template, ".github/template-updater.json", {"preserve": []})
        self.write(self.template, "new-script.txt", "new\n")
        sentinel = self.directory / "imported-code-ran"
        self.write(self.template, "scripts/validate.sh", f"#!/bin/sh\ntouch '{sentinel}'\n")
        script = "scripts/validate.sh"
        (self.template / script).chmod(0o755)
        target = self.release("v1.3.0")
        proposed, reasons = updater.prepare_tree(self.head, self.baseline, target)
        actual, expected = updater.tree(proposed), updater.tree(self.head)
        self.assertEqual(actual[script][0], "100755")
        self.assertEqual(actual[script], updater.tree(target["commit"])[script])
        self.assertEqual(reasons, [])
        for path in ("fleet.json", "engine-rollout-evidence.json", "next-engine-rollout-evidence.json",
                     ".github/template-updater.json", "delivery/policy.json", "delivery-policy.json", "adopter-only.txt"):
            self.assertEqual(actual[path], expected[path], path)
        self.assertEqual(updater.read_file(proposed, "validator.txt"), "updated")
        self.assertEqual(updater.read_file(proposed, "new-script.txt"), "new")
        self.assertEqual(updater.release_records(proposed),
                         {"v1.2.0": self.baseline["oid"], "v1.3.0": target["oid"]})
        self.assertEqual(updater.git("status", "--porcelain"), "")
        self.assertEqual((self.adopter / "validator.txt").read_text(), "original\n")
        self.assertFalse(sentinel.exists())

    def check_manual_migration(self, field: str, value: str, validator: str) -> None:
        self.write(self.template, "template-compatibility.json", self.compatibility)
        baseline = self.release("v1.3.0")
        self.compatibility["template_contract"][field] = value
        self.write(self.template, "template-compatibility.json", self.compatibility)
        self.write(self.template, "validator.txt", validator)
        target = self.release("v1.4.0")
        proposed, reasons = updater.prepare_tree(self.head, baseline, target)
        self.assertTrue(any("Managed-image policy changed" in reason for reason in reasons), reasons)
        self.assert_manual_report(proposed, self.head)

    def test_managed_image_contract_change_requires_manual_migration_with_schema_v3(self) -> None:
        self.compatibility["template_contract"].pop("managed_images")
        self.check_manual_migration(
            "managed_images", "required-for-fresh-strict-configurations", "must not import a partial migration\n")

    def test_managed_image_identity_semantics_require_manual_import(self) -> None:
        self.compatibility["template_contract"].pop("managed_image_identity", None)
        self.check_manual_migration(
            "managed_image_identity", "runtime-source-capability", "portable identity migration\n")

    def test_three_way_merge_keeps_nonconflicting_local_edits_and_template_deletions(self) -> None:
        self.write(self.template, "shared.txt", "first\nmiddle\nlast\n")
        self.write(self.template, "removed.txt", "remove in next release\n")
        baseline = self.release("v1.3.0")
        self.write(self.adopter, "shared.txt", "local\nmiddle\nlast\n")
        self.write(self.adopter, "removed.txt", "remove in next release\n")
        self.write(self.adopter, "TEMPLATE_RELEASE", f"v1.2.0 {self.baseline['oid']}\nv1.3.0 {baseline['oid']}\n")
        head = self.commit_adopter("local changes")
        self.write(self.template, "shared.txt", "first\nmiddle\nupstream\n")
        (self.template / "removed.txt").unlink()
        target = self.release("v1.4.0")
        proposed, reasons = updater.prepare_tree(head, baseline, target)
        self.assertFalse(reasons)
        self.assertEqual(updater.read_file(proposed, "shared.txt"), "local\nmiddle\nupstream")
        self.assertNotIn("removed.txt", updater.tree(proposed))

    def test_delivery_policy_is_private_without_updater_settings(self):
        path = "delivery-policy.json"
        (self.adopter / updater.SETTINGS).unlink()
        self.write(self.template, path, {"owner": "template"})
        target = self.release("v1.3.0")
        for present in (True, False):
            with self.subTest(present=present):
                if not present:
                    (self.adopter / path).unlink()
                head = self.commit_adopter("local delivery policy")
                proposed, reasons = updater.prepare_tree(head, self.baseline, target)
                self.assertFalse(reasons)
                self.assertEqual(updater.tree(proposed).get(path), updater.tree(head).get(path))

    def test_absent_owned_evidence_stays_absent(self) -> None:
        (self.adopter / "next-engine-rollout-evidence.json").unlink()
        head = self.commit_adopter("no staged evidence")
        self.write(self.template, "next-engine-rollout-evidence.json", {"template": True})
        target = self.release("v1.3.0")
        proposed, reasons = updater.prepare_tree(head, self.baseline, target)
        self.assertFalse(reasons)
        self.assertNotIn("next-engine-rollout-evidence.json", updater.tree(proposed))

    def test_owned_file_directory_swaps_and_adopter_rename_preserve_exact_entries(self) -> None:
        self.write(self.template, "delivery-policy.json", {"owner": "template"})
        self.write(self.template, "notes.txt", "first\nsecond\nthird\n")
        baseline = self.release("v1.3.0")
        self.write(self.adopter, "delivery/notes.txt", "first\nsecond\nthird\n")
        self.write(self.adopter, "TEMPLATE_RELEASE", f"v1.2.0 {self.baseline['oid']}\nv1.3.0 {baseline['oid']}\n")
        head = self.commit_adopter("move notes into delivery")
        (self.template / "delivery/policy.json").unlink()
        (self.template / "delivery").rmdir()
        self.write(self.template, "delivery", "replacement\n")
        (self.template / "delivery-policy.json").unlink()
        self.write(self.template, "delivery-policy.json/new", "replacement\n")
        self.write(self.template, "notes.txt", "upstream\nsecond\nthird\n")
        self.write(self.template, "delivery-extra/new", "imported\n")
        target = self.release("v1.4.0")
        proposed, reasons = updater.prepare_tree(head, baseline, target)
        self.assertFalse(reasons)
        expected = updater.tree(head)
        actual = updater.tree(proposed)
        self.assertEqual(actual.pop("delivery-extra/new"), updater.tree(target["commit"])["delivery-extra/new"])
        del actual["TEMPLATE_RELEASE"], expected["TEMPLATE_RELEASE"]
        self.assertEqual(actual, expected)

    def test_release_history_keeps_original_bytes_and_mode(self) -> None:
        target = self.release("v1.3.0")
        path = self.adopter / "TEMPLATE_RELEASE"
        for ending in (b"\r\n", b""):
            with self.subTest(ending=ending):
                original = f"  v1.2.0\t{self.baseline['oid']}  ".encode() + ending
                path.write_bytes(original)
                path.chmod(0o755)
                head = self.commit_adopter("format release record")
                proposed, reasons = updater.prepare_tree(head, self.baseline, target)
                self.assertFalse(reasons)
                self.assertEqual(updater.tree(proposed)["TEMPLATE_RELEASE"][0], "100755")
                self.assertEqual(updater.run("git", "show", f"{proposed}:TEMPLATE_RELEASE"),
                                 original + (b"" if ending else b"\n") + f"v1.3.0 {target['oid']}\n".encode())
        path.write_bytes(original + b"\n \t\n")
        head = self.commit_adopter("blank line in release history")
        with self.assertRaisesRegex(ValueError, "TEMPLATE_RELEASE line 2"):
            updater.release_records(head)

    def test_missing_fleet_stops_before_merge(self) -> None:
        (self.adopter / "fleet.json").unlink()
        head = self.commit_adopter("remove fleet")
        with self.assertRaisesRegex(ValueError, "initialize fleet.json"):
            updater.prepare_tree(head, self.baseline, self.release("v1.3.0"))

    def test_conflict_creates_only_manual_report_without_partial_update(self) -> None:
        self.write(self.adopter, "validator.txt", "adopter override\n")
        head = self.commit_adopter("custom validator")
        self.write(self.template, "validator.txt", "upstream change\n")
        self.write(self.template, "new-script.txt", "must not import\n")
        target = self.release("v1.3.0")
        proposed, reasons = updater.prepare_tree(head, self.baseline, target)
        self.assertEqual(reasons, ["Merge conflict in validator.txt"])
        self.assert_manual_report(proposed, head)

    def test_split_directory_conflict_without_paths_creates_only_a_draft_report(self) -> None:
        self.write(self.template, "commands/build", "build\n")
        self.write(self.template, "commands/test", "test\n")
        baseline = self.release("v1.3.0")
        self.write(self.adopter, "ci/build", "build\n")
        self.write(self.adopter, "local/test", "test\n")
        self.write(self.adopter, "TEMPLATE_RELEASE", f"v1.2.0 {self.baseline['oid']}\nv1.3.0 {baseline['oid']}\n")
        updater.git("config", "merge.renames", "true")
        updater.git("config", "merge.directoryRenames", "conflict")
        updater.git("add", ".")
        updater.git("commit", "-qm", "split commands between two directories")
        head = updater.git("rev-parse", "HEAD")
        self.write(self.template, "commands/deploy", "deploy\n")
        target = self.release("v1.4.0")

        proposed, reasons = updater.prepare_tree(head, baseline, target)
        self.assertEqual(reasons, ["Git reported a merge conflict without naming a path."])
        self.assertEqual(updater.git("diff", "--name-status", head, proposed), f"A\t{updater.STATUS}")
        self.assertEqual(json.loads(updater.read_file(proposed, updater.STATUS))["manual_handling"], reasons)
        with patch.object(updater, "run", return_value=b"PR") as command:
            updater.publish("fictional/config", "main", head, None, proposed, target, reasons, None)
            self.assertIn("--draft", command.call_args.args)

    def test_schema_and_policy_changes_require_manual_handling(self) -> None:
        target = self.release("v1.3.0")
        for change in ("schema", "policy"):
            with self.subTest(change=change):
                compatibility = json.loads(json.dumps(self.compatibility))
                if change == "schema":
                    compatibility["template_contract"]["fleet_schema_version"] = 4
                else:
                    compatibility["deployment_policy_boundary"]["version"] += 1
                proposed, reasons = updater.prepare_tree(self.head, self.baseline,
                                                        {**target, "compatibility": compatibility})
                self.assertEqual(len(reasons), 1)
                self.assert_manual_report(proposed, self.head)

    def test_v1_to_v2_and_deployer_pin_changes_import_only_manual_report(self) -> None:
        with patch.object(updater, "SOURCE", str(self.template)):
            target = updater.verify_release(self.metadata(self.release("v1.3.0")))
        for change in ("v1-to-v2", "deployer-pin"):
            with self.subTest(change=change):
                baseline = json.loads(json.dumps(self.baseline))
                if change == "v1-to-v2":
                    baseline["compatibility"]["deployment_policy_boundary"] = {
                        "version": 1, "status": "logical-inventory-only",
                        "supported_executable_roles": ["ordinary-ci"], "approval_validation": False,
                    }
                else:
                    previous_deployer = baseline["compatibility"]["deployment_policy_boundary"]["standalone_deployer"]
                    previous_deployer["reviewed_core"]["commit"] = "689c7c00deb0eebcb25f2284334a9f7168a25575"
                proposed, reasons = updater.prepare_tree(self.head, baseline, target)
                self.assertEqual(reasons, ["Deployment policy compatibility changed; review the new boundary manually."])
                release = self.assert_manual_report(proposed, self.head)
                self.assertEqual(release["deployer_core"], target["deployer_core"])

    def test_tag_verification_detects_message_rewrite_and_wrong_identities(self) -> None:
        target = self.release("v1.3.0")
        metadata = self.metadata(target)
        with patch.object(updater, "SOURCE", str(self.template)):
            self.assertEqual(updater.verify_release(metadata, target["oid"])["commit"], target["commit"])
            for key in ("oid", "commit", "core"):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    updater.verify_release(self.metadata({**target, key: "f" * 40}), target["oid"])
            os.chdir(self.template)
            updater.git("tag", "-f", "-a", target["tag"], "-m", "rewritten message")
            changed_oid = updater.git("rev-parse", target["tag"])
            os.chdir(self.adopter)
            with self.assertRaisesRegex(ValueError, "tag object"):
                updater.verify_release(metadata, target["oid"])
            with self.assertRaisesRegex(ValueError, "rewritten"):
                updater.verify_release(self.metadata({**target, "oid": changed_oid}), target["oid"])
        self.assertEqual(updater.git("for-each-ref", "refs/template-updater/"), "")

    def test_lightweight_unpublished_and_ambiguous_release_notes_are_rejected(self) -> None:
        target = self.release("v1.3.0")
        with patch.object(updater, "SOURCE", str(self.template)):
            unpublished = self.metadata(target)
            del unpublished["published_at"]
            for metadata in (unpublished, {**unpublished, "published_at": None},
                             {**self.metadata(target), "draft": True}, {**self.metadata(target), "prerelease": True}):
                with self.subTest(metadata=metadata), self.assertRaisesRegex(ValueError, "published stable"):
                    updater.verify_release(metadata)
            os.chdir(self.template)
            updater.git("tag", "-f", target["tag"], target["commit"])
            os.chdir(self.adopter)
            with self.assertRaisesRegex(ValueError, "annotated tag"):
                updater.verify_release(self.metadata({**target, "oid": target["commit"]}))

    def test_published_tags_have_independently_known_identities(self) -> None:
        for tag, oid in (("v1.0.0", "0e54aaa09d0565ce103035f213953639fc068a73"),
                         ("v1.1.0", "a963f867ca5f9a968d7cb57088870e7cd8f5824e")):
            with self.subTest(tag=tag), patch.object(updater, "SOURCE", str(self.template)):
                self.assertEqual(updater.records(f"{tag} {oid}"), {tag: oid})
                with self.assertRaisesRegex(ValueError, "rewritten"):
                    updater.records(f"{tag} {'f' * 40}")
                with self.assertRaisesRegex(ValueError, "rewritten"):
                    updater.verify_release(self.metadata(self.release(tag)))

    def test_null_boundary_is_not_the_original_omission(self) -> None:
        self.compatibility["deployment_policy_boundary"] = None
        self.write(self.template, "template-compatibility.json", self.compatibility)
        original = self.release("v1.0.0")
        with patch.object(updater, "SOURCE", str(self.template)), patch.object(updater, "INITIAL_OID", original["oid"]):
            with self.assertRaisesRegex(ValueError, "invalid deployment policy boundary"):
                updater.verify_release(self.metadata(original))

    def test_duplicate_release_identities_include_malformed_values(self) -> None:
        target = self.release("v1.3.0")
        with patch.object(updater, "SOURCE", str(self.template)):
            notes = self.metadata(target)
            for line in notes["body"].splitlines(keepends=True):
                label = line.split(":", 1)[0]
                for extra in (line, f"{label}: invalid\n", f"{label}:\n"):
                    with self.subTest(extra=extra), self.assertRaises(ValueError):
                        updater.verify_release({**notes, "body": notes["body"] + extra})

    def test_v2_release_requires_exact_deployer_identity_and_v1_still_verifies(self) -> None:
        target = self.release("v1.3.0")
        metadata = self.metadata(target)
        line = metadata["body"].splitlines(keepends=True)[-1]
        deployer_core = self.compatibility["deployment_policy_boundary"]["standalone_deployer"]["reviewed_core"]["commit"]
        with patch.object(updater, "SOURCE", str(self.template)):
            verified = updater.verify_release(metadata)
            self.assertEqual(verified["deployer_core"], deployer_core)
            for body in (
                metadata["body"].replace(line, ""),
                metadata["body"] + line,
                metadata["body"] + line.replace(deployer_core, "main"),
                metadata["body"].replace(line, line.replace(deployer_core, "f" * 40)),
                metadata["body"].replace(line, line.replace(deployer_core, "main")),
            ):
                with self.subTest(body=body), self.assertRaisesRegex(ValueError, "deployer"):
                    updater.verify_release({**metadata, "body": body})
            self.compatibility["deployment_policy_boundary"] = {
                "version": 1, "status": "logical-inventory-only", "approval_validation": False,
            }
            self.write(self.template, "template-compatibility.json", self.compatibility)
            legacy = self.release("v1.4.0")
            notes = self.metadata(legacy)
            notes["body"] = notes["body"].replace("\n", " \r\n")
            self.assertNotIn("deployer_core", updater.verify_release(notes))
            notes["body"] += "- Template commit: invalid\n"
            with self.assertRaises(ValueError):
                updater.verify_release(notes)

    def test_origin_accepts_github_https_and_ssh_for_the_same_repository(self) -> None:
        updater.git("remote", "add", "origin", "https://github.com/Fictional/Config")
        updater.require_origin("fictional/config")
        for push in ("git@github.com:fictional/config.git", "ssh://git@github.com/fictional/config"):
            with self.subTest(push=push):
                updater.git("config", "remote.origin.pushurl", push)
                updater.require_origin("fictional/config")

    def test_github_cli_does_not_default_to_a_saved_enterprise_host(self) -> None:
        updater.git("remote", "add", "origin", "https://github.com/fictional/config")
        gh = self.directory / "gh"
        gh.write_text('#!/bin/sh\nprintf "%s" "$GH_HOST" > "$0.host"\nexit 1\n')
        gh.chmod(0o755)
        with patch.dict(os.environ, GITHUB_REPOSITORY="fictional/config", PATH=f"{self.directory}:{os.environ['PATH']}"):
            os.environ.pop("GH_HOST", None)
            with self.assertRaisesRegex(RuntimeError, "gh api failed"):
                updater.main()
        self.assertEqual(gh.with_suffix(".host").read_text(), "github.com")

    def test_invalid_github_identity_stops_before_git_or_api_calls(self) -> None:
        for repository, host, reason in (
            (updater.UPSTREAM.lower(), "github.com", "public template"),
            ("fictional/..", "github.com", "GITHUB_REPOSITORY"),
            ("fictional/config.git", "github.com", "GITHUB_REPOSITORY"),
            ("fictional/config", "other.example", "github.com"),
        ):
            with self.subTest(repository=repository, host=host), \
                    patch.dict(os.environ, {"GITHUB_REPOSITORY": repository, "GH_HOST": host}), \
                    patch.object(updater, "run", side_effect=AssertionError), self.assertRaisesRegex(ValueError, reason):
                updater.main()

    def test_wrong_or_ambiguous_origin_stops_before_remote_access(self) -> None:
        url = "https://github.com/fictional/config"
        other = "https://github.com/other/config"
        fetch, push = "remote.origin.url", "remote.origin.pushurl"
        config = self.adopter / ".git/config"
        initial = config.read_bytes()
        real_run = updater.run

        def local_only(*args):
            self.assertIn(args[:2], (("git", "status"), ("git", "remote")))
            return real_run(*args)

        for settings in (
            [(fetch, other)],
            [(fetch, other), (push, url)],
            [(fetch, url), (push, other)],
            [(fetch, url), (push, url), (push, other)],
            [(fetch, url), (fetch, other), (push, url)],
            [(fetch, url), (f"url.{other}.insteadOf", url)],
            [(fetch, url), (f"url.{other}.pushInsteadOf", url)],
            [(fetch, url), (push, "https://do-not-log@github.com/fictional/config")],
            [(fetch, url), (push, "https://github.com.example/fictional/config")],
        ):
            with self.subTest(settings=settings):
                config.write_bytes(initial)
                for key, value in settings:
                    updater.git("config", "--add", key, value)
                with patch.dict(os.environ, {"GITHUB_REPOSITORY": "fictional/config"}), \
                        patch.object(updater, "run", side_effect=local_only), \
                        self.assertRaisesRegex(ValueError, "origin") as error:
                    updater.main()
                self.assertNotIn("do-not-log", str(error.exception))

    def test_review_gate_fails_closed(self) -> None:
        protection = self.branch_protection()
        with patch.object(updater, "api", return_value=protection):
            updater.require_review("fictional/config", "main")
        for key in protection:
            with self.subTest(key=key), patch.object(updater, "api", return_value={
                    k: v for k, v in protection.items() if k != key}), self.assertRaises(ValueError):
                updater.require_review("fictional/config", "main")
        for section, field, value in (
            ("required_pull_request_reviews", "required_approving_review_count", 0),
            ("required_pull_request_reviews", "dismiss_stale_reviews", False),
            ("required_pull_request_reviews", "bypass_pull_request_allowances", {"apps": ["bot"]}),
            ("enforce_admins", "enabled", False),
            ("required_status_checks", "strict", False),
            ("required_status_checks", "checks", [{"context": "hosted-validation"}]),
        ):
            invalid = {**protection, section: {**protection[section], field: value}}
            with self.subTest(field=field), patch.object(updater, "api", return_value=invalid), self.assertRaises(ValueError):
                updater.require_review("fictional/config", "main")

    def test_weekly_refresh_uses_one_pr_latest_stable_and_checks_pending_identity(self) -> None:
        remote = self.directory / "origin.git"
        subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
        updater.git("remote", "add", "origin", str(remote))
        updater.git("push", "-q", "origin", "HEAD:main")
        earlier = self.release("v1.3.0")
        self.write(self.template, "validator.txt", "updated\n")
        target = self.release("v1.10.0")
        releases = [[self.metadata(self.baseline), self.metadata(earlier),
                     {**self.metadata(target), "tag_name": "v9.0.0", "prerelease": True}], [self.metadata(target)]]
        calls = []
        pushes = []
        real_run = updater.run
        pr = None

        def fake_api(path):
            if path == "repos/fictional/config":
                return {"default_branch": "main"}
            self.assertEqual(path, "repos/fictional/config/branches/main/protection")
            return protection

        def fake_run(*args, **kwargs):
            if args[:3] == ("git", "remote", "get-url"):
                return b"https://github.com/fictional/config.git\n"
            if args[0] != "gh":
                if args[:2] == ("git", "push"):
                    pushes.append(args[2:])
                if args[:2] == ("git", "commit-tree") and args[3:5] == ("-p", self.head):
                    calls.append(args)
                return real_run(*args, **kwargs)
            calls.append(args)
            if args[1:3] == ("api", f"repos/{updater.UPSTREAM}/releases?per_page=100"):
                self.assertEqual(args[3:], ("--paginate", "--slurp"))
                return json.dumps(releases).encode()
            if args[1:3] == ("pr", "list"):
                return json.dumps([pr] if pr else []).encode()
            return b"https://github.com/fictional/config/pull/1\n"

        with patch.object(updater, "run", side_effect=fake_run), patch.object(updater, "api", side_effect=fake_api), patch.object(
                updater, "SOURCE", str(self.template)), patch.dict(os.environ, {"GITHUB_REPOSITORY": "fictional/config"}):
            branch = "refs/heads/automation/template-update"
            protection = {}
            with self.assertRaisesRegex(ValueError, "default branch must require review"):
                updater.main()
            self.assertFalse(pushes)
            protection = self.branch_protection()
            updater.main()
            first = updater.git("ls-remote", "--heads", "origin", branch).split()[0]
            self.assertEqual(pushes, [("origin", f"--force-with-lease={branch}:", f"{first}:{branch}")])
            pr = {"number": 1, "isDraft": False, "isCrossRepository": False}
            legacy = updater.git("commit-tree", first + "^{tree}", "-p", self.head, "-m", "Update template to v1.10.0")
            updater.git("push", "origin", f"+{legacy}:{branch}")
            pushes.clear()
            updater.main()
            refreshed = updater.git("ls-remote", "--heads", "origin", branch).split()[0]
            self.assertNotEqual(refreshed, legacy)
            self.assertEqual(updater.git("show", "-s", "--format=%s", refreshed), "chore: update template to v1.10.0")
            self.assertEqual(pushes, [("origin", f"--force-with-lease={branch}:{legacy}", f"{refreshed}:{branch}")])
            pushes.clear()
            before = len(calls)
            updater.main()
            self.assertFalse(pushes)
            self.assertFalse(any(call[:2] == ("git", "commit-tree") for call in calls[before:]))
            second = updater.git("ls-remote", "--heads", "origin", branch).split()[0]
            self.assertEqual(refreshed, second)
            self.assertEqual(sum(call[1:3] == ("pr", "create") for call in calls), 1)
            self.assertEqual(sum(call[1:3] == ("pr", "edit") for call in calls), 2)
            releases[1][0] = self.metadata({**target, "oid": "f" * 40})
            with self.assertRaisesRegex(ValueError, "rewritten"):
                updater.main()
            releases[1][0] = self.metadata(target)
            # Once merged, a weekly run must not create another PR for the same release.
            updater.git("push", "origin", f"{second}:refs/heads/main")
            pr = None
            updater.main()
            self.assertEqual(sum(call[1:3] in (("pr", "create"), ("pr", "edit")) for call in calls), 3)

    def test_manual_pr_is_draft_and_existing_pr_is_converted_to_draft(self) -> None:
        with patch.object(updater, "run", return_value=b"PR") as command:
            updater.publish("fictional/config", "main", self.head, None, "tree", self.baseline, ["conflict"], None)
            self.assertIn("--draft", command.call_args.args)
            command.reset_mock()
            updater.publish("fictional/config", "main", self.head, "old", "tree", self.baseline, ["conflict"],
                            {"number": 1, "isDraft": False})
            writes = [call.args for call in command.call_args_list if call.args[:2] in (("gh", "pr"), ("git", "push"))]
            self.assertEqual(writes[0], ("gh", "pr", "ready", "1", "--undo", "--repo", "fictional/config"))
            self.assertEqual(writes[1][:2], ("git", "push"))
            self.assertEqual(writes[2][:3], ("gh", "pr", "edit"))

    def test_failed_draft_conversion_leaves_branch_untouched(self) -> None:
        def fail_conversion(*args, **kwargs):
            if args[:3] == ("gh", "pr", "ready"):
                raise RuntimeError("cannot convert")
            return b"commit"

        with patch.object(updater, "run", side_effect=fail_conversion) as command:
            with self.assertRaisesRegex(RuntimeError, "cannot convert"):
                updater.publish("fictional/config", "main", self.head, "old", "tree", self.baseline, ["conflict"],
                                {"number": 1, "isDraft": False})
            self.assertFalse(any(call.args[:2] == ("git", "push") or call.args[:3] == ("gh", "pr", "edit")
                                 for call in command.call_args_list))

    def test_proposal_names_only_verified_deployer_and_keeps_existing_draft(self) -> None:
        with patch.object(updater, "SOURCE", str(self.template)):
            target = updater.verify_release(self.metadata(self.baseline))

        def inspect(*args, **kwargs):
            if args[:2] == ("gh", "pr"):
                self.assertEqual(args[2], "edit")
                body = Path(args[args.index("--body-file") + 1]).read_text()
                if "deployer_core" in release:
                    self.assertIn(f"- Reviewed deployer ci-fleet commit: `{target['deployer_core']}`", body)
                else:
                    self.assertNotIn("Reviewed deployer", body)
            return b"commit"

        with patch.object(updater, "run", side_effect=inspect) as command:
            for release in (target, self.baseline):
                for reasons in ([], ["migration"]):
                    updater.publish("fictional/config", "main", self.head, "old", "tree", release, reasons,
                                    {"number": 1, "isDraft": True})
                    self.assertEqual(command.call_args.args[:3], ("gh", "pr", "edit"))

    def test_invalid_records_and_preserve_paths_fail_closed(self) -> None:
        for raw in ("", "v1.0.0 " + "f" * 40, "v1.2.0 bad", "v1.2.0 " + "f" * 40 + "\nv1.1.0 " + "f" * 40):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                updater.records(raw)
        paths = ("/tmp/file", "../fleet.json", ".git/config", "delivery/", 1, "delivery/*.json", "p?th", "[ab]",
                 "TEMPLATE_RELEASE", "TEMPLATE_RELEASE/child", ".github", ".github/template-update-status.json")
        for settings in (None, ["preserve"], {"preserve": None}, *({"preserve": [path]} for path in paths)):
            self.write(self.adopter, updater.SETTINGS, settings)
            head = self.commit_adopter("invalid settings")
            with self.subTest(settings=settings), self.assertRaisesRegex(ValueError, "preserve"):
                updater.preserved_paths(head)


if __name__ == "__main__":
    unittest.main()
