#!/usr/bin/env python3
"""Regression tests for ci-fleet's non-negotiable configuration policies."""

from __future__ import annotations

import copy
import http.client
import ipaddress
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from test_core_compatibility import is_upstream_repository, prepare_compatibility_inputs, verify_deployer_contract, main as compatibility_main
from validate import RFC_5737_NETWORKS, Validation, load_json, scan_secret_material, scan_tree_path_list, validate_config, validate_docker_network_policy, validate_rollout_evidence, validate_transition


ROOT = Path(__file__).resolve().parents[1]
CANDIDATE_ROOT = globals().get("CANDIDATE_ROOT", ROOT)
IMAGE_ARGS = ("--architecture", "amd64", "--controller-image-digest", "sha256:" + "a" * 64,
              "--runner-image-digest", "sha256:" + "b" * 64)



def reference_config() -> dict:
    config = json.loads((ROOT / "fleet.json").read_text(encoding="utf-8"))
    config["managed_images"].update({
        digit * 40: {"amd64": {"controller": "sha256:" + "a" * 64, "runner": "sha256:" + "b" * 64}}
        for digit in ("1", "2", "3")
    })
    return config


def contract_schema() -> dict:
    return json.loads((ROOT / "fleet.schema.json").read_text(encoding="utf-8"))


def schema_accepts_engine_ref(value: str) -> bool:
    pattern = contract_schema()["$defs"]["controller"]["properties"]["engine_ref"]["pattern"]
    return re.fullmatch(pattern, value) is not None


def schema_accepts_delivery_engine(value: str) -> bool:
    contract = contract_schema()["properties"]["organization"]["properties"]["delivery_engine"]
    return contract.get("const") == value


def errors_for(config: dict, *, strict: bool = False) -> list[str]:
    validation = Validation()
    scan_secret_material(config, validation)
    validate_config(config, validation, strict)
    return validation.errors


def first_project(config: dict) -> dict:
    return next(iter(config["projects"].values()))


def first_controller(config: dict) -> dict:
    return next(iter(config["controllers"].values()))


def documented_artifact_errors(root: Path) -> list[str]:
    allowed_external = {
        "TEMPLATE_RELEASE",
        "next-engine-rollout-evidence.json",
        "scripts/ci/plan.json",
        "scripts/ci/run.sh",
        "scripts/install-worker-controller.sh",
        "scripts/migrate-v<old>-to-v<new>.py",
    }
    token = re.compile(
        r"`(?:python3 )?(?:\./)?((?:scripts|docs|examples)/[A-Za-z0-9_./<>-]+|"
        r"fleet(?:\.schema)?\.json|template-compatibility\.json|"
        r"(?:next-engine-rollout-evidence|engine-rollout-evidence)\.json|AGENTS\.md|SECURITY\.md|"
        r"THIRD_PARTY_NOTICES\.md|LICENSE|TEMPLATE_RELEASE)"
    )
    errors = []
    for path in (*root.glob("*.md"), *root.glob("docs/*.md")):
        document = path.relative_to(root)
        text = path.read_text(encoding="utf-8")
        for relative in token.findall(text):
            if relative not in allowed_external and not (root / relative).is_file():
                errors.append(f"{document}: documented path does not exist: {relative}")
        for link in re.findall(r"\]\(([^)\s]+)\)", text):
            if ":" in link:
                continue
            relative, _, fragment = link.partition("#")
            target = (path.parent / relative if relative else path).resolve()
            if target.is_relative_to(root.resolve()) and target.is_file():
                if not fragment:
                    continue
                headings = re.findall(r"^#+ (.+)$", target.read_text(encoding="utf-8"), re.M)
                if any(re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") == fragment for h in headings):
                    continue
            errors.append(f"{document}: broken link: {link}")
    return sorted(set(errors))


def superseded_engine_doc_links(root: Path) -> list[str]:
    record = json.loads((root / "template-compatibility.json").read_text(encoding="utf-8"))
    ordinary_pin = record["reviewed_core"]["commit"]
    deployer_pin = record["deployment_policy_boundary"]["standalone_deployer"]["reviewed_core"]["commit"]
    documentation_pins = record.get("documentation_pins", {"later_commits": []})
    later_commits = documentation_pins.get("later_commits") if isinstance(documentation_pins, dict) else None
    if not isinstance(later_commits, list) or any(
        not isinstance(commit, str) or not re.fullmatch(r"(?!0{40}$)[0-9a-f]{40}", commit)
        for commit in later_commits
    ) or later_commits != sorted(set(later_commits)) or {ordinary_pin, deployer_pin}.intersection(later_commits):
        return ["template-compatibility.json documentation_pins.later_commits must be a sorted list "
                "of full lowercase commit SHAs disjoint from both reviewed core pins"]

    deployer_docs = ("docs/DEPLOYER-HOST.md", "docs/STAGING-QUICKSTART.md")
    documents = (
        "README.md", "AGENTS.md", "docs/UPDATING.md", "docs/DEPLOYMENT-POLICY.md",
        "docs/MANAGED-IMAGES.md", "docs/APT-CACHE.md", "docs/LOCAL-VALIDATION.md", "SECURITY.md",
        *deployer_docs,
    )
    link = re.compile(r"https?://github\.com/RandomDevelopment/ci-fleet/(?:blob|tree)/([^/#?\s<>()\"'`]+)/?([^#?\s<>()\"'`]*)")
    errors = []
    for document in documents:
        path = root / document
        if not path.is_file():
            continue
        for commit, target in link.findall(path.read_text(encoding="utf-8")):
            pin = ordinary_pin
            key = "reviewed_core.commit"
            if target in deployer_docs:
                pin = deployer_pin
                key = f"deployment_policy_boundary.standalone_deployer.{key}"
            if commit != pin and commit not in later_commits:
                errors.append(f"{document}: ci-fleet {target or '/'} is linked at {commit[:8]}…; "
                              f"use {pin[:8]}… from template-compatibility.json {key}")
    return sorted(set(errors))


SCANNER = ROOT / "scripts" / "scan_committed_secrets.py"


def scan_repository(repository: Path, *args: str, env=None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCANNER), "--repository", str(repository), *args],
        capture_output=True, text=True, env=env,
    )


def scanner_base(repository: Path) -> str:
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    git = ["git", "-C", str(repository)]
    subprocess.run([*git, "config", "user.name", "Policy Test"], check=True)
    subprocess.run([*git, "config", "user.email", "policy@example.invalid"], check=True)
    (repository / "README.md").write_text("clean\n", encoding="utf-8")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)
    return subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()


def initialize_sample(output: Path) -> dict:
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "init.py"), *IMAGE_ARGS,
         "--organization", "sample-org", "--project", "sample-app",
         "--engine-ref", "1" * 40, "--output", str(output)],
        check=True, stdout=subprocess.DEVNULL,
    )
    return json.loads(output.read_text(encoding="utf-8"))


class PolicyTests(unittest.TestCase):
    def test_portable_image_capability_is_boolean_in_active_and_pending_evidence(self):
        for source in ("engine-rollout-evidence.json", "next-engine-rollout-evidence.json",
                       "previous engine-rollout-evidence.json", "previous next-engine-rollout-evidence.json"):
            for value in (False, True, 0, 1, None, "true", []):
                with self.subTest(source=source, value=value):
                    validation = Validation()
                    records = validate_rollout_evidence({"schema_version": 1,
                        "status_reporting_engine_capabilities": {"example-ci-01": {
                            "engine_ref": "a" * 40, "status_reporting_config": False,
                            "required_status_reporting": False, "portable_managed_image_ids": value,
                        }}}, validation, source)
                    self.assertEqual(bool(validation.errors), type(value) is not bool)
                    if type(value) is bool:
                        self.assertIs(records["example-ci-01"]["portable_managed_image_ids"], value)

    def pending_rollout(self):
        previous = reference_config()
        first_controller(previous).pop("status_reporting", None)
        previous["managed_images"] = {ref: {"amd64": {"controller": "sha256:" + "a" * 64,
                                                     "runner": "sha256:" + "b" * 64}}
                                      for ref in previous["managed_images"]}
        previous["organization"].update(slug="sample-org", registry="ghcr.io/sample-org")
        project = first_project(previous)
        previous["runner_pools"][project["ci_pool"]]["allowed_repositories"] = ["sample-org/sample-app"]
        project.update(repository="sample-org/sample-app", image="ghcr.io/sample-org/sample-app")
        name = next(iter(previous["controllers"]))
        first_controller(previous)["docker_network_policy"] = {
            "networks_per_runner": 1, "reserve_subnets": 1,
            "default_address_pools": [{"base": "10.64.0.0/24", "size": 28}],
        }
        incumbent = first_controller(previous)["engine_ref"]
        record = dict(engine_ref=incumbent, status_reporting_config=True, required_status_reporting=True,
                      docker_network_policy_config=True, docker_default_bridge_cidr_config=True)
        active = {name: record}
        pending = {name: {**record, "engine_ref": "a" * 40, "portable_managed_image_ids": True}}
        return previous, name, active, pending

    def rollout_cli(self, previous, current, active=None, current_active=None,
                    pending=None, current_pending=None, *, strict=True):
        with tempfile.TemporaryDirectory() as directory:
            command = [sys.executable, str(ROOT / "scripts/validate.py"), "--skip-path-scan"]
            if strict:
                command.append("--strict")

            def write(option, value):
                path = Path(directory) / option
                path.write_text(json.dumps(value))
                command.extend(("--" + option, str(path)))

            if previous is not None:
                write("previous-config", previous)
            write("config", current)
            for option, records in (
                ("previous-rollout-evidence", active), ("rollout-evidence", current_active),
                ("previous-next-engine-rollout-evidence", pending), ("next-engine-rollout-evidence", current_pending),
            ):
                if records is not None:
                    write(option, {"schema_version": 1, "status_reporting_engine_capabilities": records})
            return subprocess.run(command, capture_output=True, text=True)

    def test_observer_requires_integrated_evidence_before_activation(self):
        previous, name, active, pending = self.pending_rollout()
        pending[name]["endpoint_observation_ui"] = True
        result = self.rollout_cli(previous, previous, active, active, current_pending=pending)
        self.assertEqual(result.returncode, 0, result.stderr)
        current = copy.deepcopy(previous)
        current["controllers"][name]["engine_ref"] = pending[name]["engine_ref"]
        current["managed_images"]["a" * 40] = copy.deepcopy(next(iter(previous["managed_images"].values())))
        result = self.rollout_cli(previous, current, active, pending, pending)
        self.assertEqual(result.returncode, 0, result.stderr)
        enabled = copy.deepcopy(current)
        enabled["controllers"][name]["endpoint_ui"] = {"enabled": True, "access_file": "/etc/ci-fleet/observer/access.json"}
        result = self.rollout_cli(current, enabled, pending, pending)
        self.assertEqual(result.returncode, 0, result.stderr)
        incumbent = copy.deepcopy(previous)
        incumbent["controllers"][name]["endpoint_ui"] = enabled["controllers"][name]["endpoint_ui"]
        supported = {name: {**active[name], "endpoint_observation_ui": True}}
        result = self.rollout_cli(incumbent, enabled, supported, pending, pending)
        self.assertEqual(result.returncode, 0, result.stderr)
        incumbent["controllers"][name]["endpoint_ui"] = None
        result = self.rollout_cli(incumbent, enabled, supported, pending, pending)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("endpoint_ui: requires prior rollout evidence", result.stderr)
        validation = Validation()
        validate_transition(current, enabled, pending, validation)
        self.assertTrue(any("endpoint_ui: requires prior rollout evidence" in error for error in validation.errors))
        for prior in ({}, active, {name: {**pending[name], "endpoint_observation_ui": False}}):
            with self.subTest(prior=prior):
                result = self.rollout_cli(current, enabled, prior, pending)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("requires prior rollout evidence", result.stderr)
        result = self.rollout_cli(current, enabled, pending, {})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires worker observer capability evidence", result.stderr)
        result = self.rollout_cli(previous, enabled, active, pending, pending)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires prior rollout evidence", result.stderr)
        result = self.rollout_cli(enabled, previous, pending, active, active)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be removed in an earlier commit", result.stderr)
        result = self.rollout_cli(enabled, current, pending, pending)
        self.assertEqual(result.returncode, 0, result.stderr)
        validation = Validation()
        validate_transition({"controllers": {}}, enabled, pending, validation)
        self.assertTrue(any("endpoint_ui: must be omitted" in error for error in validation.errors))

    def test_observer_requires_boolean_evidence_and_fixed_access(self):
        config, name, active, pending = self.pending_rollout()
        for record in (active, pending):
            record[name]["endpoint_observation_ui"] = 1
            result = self.rollout_cli(config, config, {}, record if record is active else {},
                                      current_pending=record if record is pending else None)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("endpoint_observation_ui: must be a boolean", result.stderr)
        controller = config["controllers"][name]
        controller["endpoint_ui"] = {"enabled": 1, "access_file": "untrusted.json"}
        self.assert_rejected(config, "endpoint_ui.enabled: must be true")
        self.assert_rejected(config, "endpoint_ui.access_file: must use the fixed")
        del config["managed_images"]
        self.assert_rejected(config, "endpoint_ui: requires image-enforced desired state")

    def test_cli_fictional_pin_updates_keep_strict_and_optional_evidence_guards(self):
        previous, name, active, pending = self.pending_rollout()
        network = previous["controllers"][name].pop("docker_network_policy")
        current = copy.deepcopy(previous)
        current["controllers"][name]["engine_ref"] = "a" * 40
        current["managed_images"]["a" * 40] = copy.deepcopy(next(iter(previous["managed_images"].values())))
        result = self.rollout_cli(previous, current, {}, {}, strict=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.rollout_cli(previous, current, {}, {})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires next-engine capability evidence", result.stderr)
        result = self.rollout_cli(previous, current, {}, pending, pending)
        self.assertEqual(result.returncode, 0, result.stderr)
        for field, value in (("docker_network_policy", network),
                             ("status_reporting", {"enabled": False, "config_file": "/etc/ci-fleet/monitoring.env"})):
            before, after = copy.deepcopy(previous), copy.deepcopy(current)
            before["controllers"][name][field] = value
            after["controllers"][name][field] = value
            result = self.rollout_cli(before, after, active, pending, strict=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("requires next-engine capability evidence", result.stderr)

    def test_pending_record_must_be_integrated_before_ordinary_selection(self):
        previous, name, active, pending = self.pending_rollout()
        current = copy.deepcopy(previous)
        current["controllers"][name]["engine_ref"] = "a" * 40
        current["managed_images"]["a" * 40] = copy.deepcopy(next(iter(current["managed_images"].values())))
        result = self.rollout_cli(previous, current, active, pending, pending)
        self.assertEqual(result.returncode, 0, result.stderr)
        for prior in (None, {name: {**pending[name], "engine_ref": "b" * 40}},
                      {name: {**pending[name], "required_status_reporting": False}}):
            result = self.rollout_cli(previous, current, active, pending, prior)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("requires promotion of the matching managed-image engine evidence", result.stderr)

    def test_manager_bootstrap_retains_active_and_pending_through_image_introduction(self):
        previous, name, active, pending = self.pending_rollout()
        images = previous.pop("managed_images")
        staged = copy.deepcopy(previous)
        staged["controllers"][name]["engine_ref"] = "a" * 40
        result = self.rollout_cli(previous, staged, active, active, pending, pending)
        self.assertEqual(result.returncode, 0, result.stderr)
        for prior, next_record, evidence in ((None, pending, active), (pending, None, active),
                                             (pending, {name: {**pending[name], "required_status_reporting": False}}, active),
                                             (pending, None, pending)):
            result = self.rollout_cli(previous, staged, active, evidence, prior, next_record)
            self.assertNotEqual(result.returncode, 0)
        introduced = copy.deepcopy(staged)
        introduced["managed_images"] = {"a" * 40: next(iter(images.values()))}
        result = self.rollout_cli(staged, introduced, active, active, pending, pending)
        self.assertEqual(result.returncode, 0, result.stderr)
        promoted = self.rollout_cli(introduced, introduced, active, pending, pending)
        self.assertEqual(promoted.returncode, 0, promoted.stderr)
        changed = copy.deepcopy(introduced)
        changed["controllers"][name]["state"] = "drained"
        result = self.rollout_cli(introduced, changed, active, pending, pending)
        self.assertNotEqual(result.returncode, 0)
        result = self.rollout_cli(staged, introduced, active, pending, pending)
        self.assertNotEqual(result.returncode, 0)

    def test_pending_contract_preserves_no_change_image_free_rejection(self):
        previous, _, active, pending = self.pending_rollout()
        previous.pop("managed_images")
        result = self.rollout_cli(previous, previous, active, active, pending, pending)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("at least one engine_ref change", result.stderr)

    def test_cli_pending_contract_with_and_without_optional_features(self):
        for optional in (False, True):
            with self.subTest(optional=optional):
                previous, name, active, pending = self.pending_rollout()
                if optional:
                    previous["controllers"][name]["status_reporting"] = {
                        "enabled": True, "config_file": "/etc/ci-fleet/monitoring.env"}
                else:
                    previous["controllers"][name].pop("docker_network_policy")
                    for records in (active, pending):
                        for key in records[name]:
                            if key != "engine_ref":
                                records[name][key] = False
                ordinary = copy.deepcopy(previous)
                ordinary["controllers"][name]["engine_ref"] = "a" * 40
                ordinary["managed_images"]["a" * 40] = copy.deepcopy(next(iter(previous["managed_images"].values())))
                result = self.rollout_cli(previous, ordinary, active, pending, pending)
                self.assertEqual(result.returncode, 0, result.stderr)
                wrong = {name: {**pending[name], "engine_ref": "b" * 40}}
                changed = {name: {**pending[name], "required_status_reporting": not pending[name]["required_status_reporting"]}}
                for prior, selected, current_pending in ((None, pending, pending), (wrong, pending, None),
                                                          (pending, changed, None)):
                    self.assertNotEqual(self.rollout_cli(previous, ordinary, active, selected, prior, current_pending).returncode, 0)
                images = previous.pop("managed_images")
                staged = copy.deepcopy(previous)
                staged["controllers"][name]["engine_ref"] = "a" * 40
                introduced = copy.deepcopy(staged)
                introduced["managed_images"] = {"a" * 40: next(iter(images.values()))}
                for before, after in ((previous, staged), (staged, introduced)):
                    result = self.rollout_cli(before, after, active, active, pending, pending)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    for prior, current in ((None, None), (None, pending), (wrong, wrong), (pending, changed)):
                        self.assertNotEqual(self.rollout_cli(before, after, active, active, prior, current).returncode, 0)
                    self.assertNotEqual(self.rollout_cli(before, after, active, pending, pending).returncode, 0)
                result = self.rollout_cli(introduced, introduced, active, pending, pending)
                self.assertEqual(result.returncode, 0, result.stderr)

    def image_free_bootstrap(self, portable):
        fleet, name, active, pending = self.pending_rollout()
        fleet["controllers"][name].pop("docker_network_policy")
        for records in (active, pending):
            for key in records[name]:
                if key != "engine_ref":
                    records[name][key] = False
        pending[name]["portable_managed_image_ids"] = portable
        images = fleet.pop("managed_images")
        staged = copy.deepcopy(fleet)
        staged["controllers"][name]["engine_ref"] = pending[name]["engine_ref"]
        introduced = copy.deepcopy(staged)
        introduced["managed_images"] = {pending[name]["engine_ref"]: next(iter(images.values()))}
        wrong = {name: {**pending[name], "engine_ref": "b" * 40}}
        changed = {name: {**pending[name], "status_reporting_config": True}}
        return fleet, staged, introduced, active, pending, wrong, changed

    def test_cli_image_free_incumbent_preparation_requires_a_change(self):
        fleet, _, _, active, *_ = self.image_free_bootstrap(portable=False)
        result = self.rollout_cli(fleet, fleet, {}, active)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.rollout_cli(fleet, fleet, active, active)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("at least one engine_ref change", result.stderr)

    def test_additive_image_free_preparation_does_not_authorize_manager_selection(self):
        fleet, staged, _, active, pending, *_ = self.image_free_bootstrap(portable=False)
        for incumbent in ({}, active):
            with self.subTest(incumbent=bool(incumbent)):
                result = self.rollout_cli(fleet, fleet, {}, incumbent, None, pending)
                self.assertEqual(result.returncode, 0, result.stderr)
                result = self.rollout_cli(fleet, staged, {}, incumbent, None, pending)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("manager bootstrap must retain pending next-engine evidence", result.stderr)

    def test_cli_image_free_evidence_preparation_uses_each_immediate_predecessor(self):
        for portable in (False, True):
            with self.subTest(portable=portable):
                fleet, staged, introduced, active, pending, wrong, _ = self.image_free_bootstrap(portable)
                for before, after, selected, prior, current in (
                    (fleet, fleet, active, None, pending),
                    (fleet, staged, active, pending, pending),
                    (staged, introduced, active, pending, pending),
                    (introduced, introduced, pending, pending, None),
                ):
                    result = self.rollout_cli(before, after, active, selected, prior, current)
                    self.assertEqual(result.returncode, 0, result.stderr)
                changed = copy.deepcopy(fleet)
                first_controller(changed)["state"] = "drained"
                empty = copy.deepcopy(fleet)
                empty["controllers"] = {}
                for case in (
                    (fleet, changed, active, active, None, pending),
                    (fleet, staged, {}, active, None, pending),
                    (fleet, staged, active, active, None, pending),
                    (fleet, staged, active, pending, pending, None),
                    (fleet, fleet, {}, pending, None, pending),
                    (fleet, fleet, active, pending, None, pending),
                    (fleet, staged, active, active, wrong, pending),
                    (staged, staged, active, pending, pending, None),
                    (staged, introduced, active, pending, pending, None),
                    (introduced, staged, pending, pending, None, None),
                    (empty, fleet, {}, active, None, pending),
                ):
                    result = self.rollout_cli(*case)
                    self.assertNotEqual(result.returncode, 0, result.stdout)

    def test_cli_unused_image_free_pending_evidence_can_be_canceled_or_retargeted(self):
        fleet, name, active, pending = self.pending_rollout()
        images = fleet.pop("managed_images")
        replacement = {name: {**pending[name], "engine_ref": "b" * 40}}
        for selected in (None, replacement):
            result = self.rollout_cli(fleet, fleet, active, active, pending, selected)
            self.assertEqual(result.returncode, 0, result.stderr)
        result = self.rollout_cli(fleet, fleet, active, active, None, replacement)
        self.assertEqual(result.returncode, 0, result.stderr)
        selected = copy.deepcopy(fleet)
        selected["controllers"][name]["engine_ref"] = replacement[name]["engine_ref"]
        result = self.rollout_cli(fleet, selected, active, active, replacement, replacement)
        self.assertEqual(result.returncode, 0, result.stderr)

        changed = copy.deepcopy(fleet)
        changed["controllers"][name]["state"] = "drained"
        staged = copy.deepcopy(fleet)
        staged["controllers"][name]["engine_ref"] = pending[name]["engine_ref"]
        introduced = copy.deepcopy(staged)
        introduced["managed_images"] = {pending[name]["engine_ref"]: next(iter(images.values()))}
        changed_active = {name: {**active[name], "required_status_reporting": False}}
        for before, after, old_active, new_active, target in (
            (fleet, changed, active, active, replacement),
            (fleet, fleet, active, changed_active, replacement),
            (fleet, fleet, {}, {}, replacement),
            (staged, staged, active, active, replacement),
            (staged, introduced, active, active, replacement),
            (fleet, staged, active, active, replacement),
            (fleet, fleet, active, active, {name: {**replacement[name], "engine_ref": active[name]["engine_ref"]}}),
            (fleet, fleet, active, active, {name: {**replacement[name], "portable_managed_image_ids": "true"}}),
            ({}, fleet, active, active, replacement),
        ):
            result = self.rollout_cli(before, after, old_active, new_active, pending, target)
            self.assertNotEqual(result.returncode, 0, result.stdout)
        unknown = copy.deepcopy(fleet)
        unknown["controllers"]["sample-ci-02"] = {**unknown["controllers"][name], "scale_set_name": "sample-ci-02"}
        unknown["controllers"]["sample-ci-02"].pop("docker_network_policy")
        first_pool = next(iter(unknown["runner_pools"].values()))
        first_pool["capacity_budget"] += unknown["controllers"][name]["max_runners"]
        result = self.rollout_cli(unknown, unknown, active, active, pending, replacement)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("manager-only staging requires at least one engine_ref change", result.stderr)
        self.assertNotIn("requires Docker network policy", result.stderr)
        all_active = {**active, "sample-ci-02": {**active[name]}}
        result = self.rollout_cli(unknown, unknown, all_active, all_active, pending, replacement)
        self.assertEqual(result.returncode, 0, result.stderr)
        fleet["controllers"][name].pop("docker_network_policy")
        inactive = {name: {key: value if key == "engine_ref" else False for key, value in active[name].items()}}
        result = self.rollout_cli(fleet, fleet, inactive, inactive, pending, replacement)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_empty_pending_sidecar_is_rejected(self):
        validation = Validation()
        validate_rollout_evidence({"schema_version": 1, "status_reporting_engine_capabilities": {}},
                                  validation, "next-engine-rollout-evidence.json")
        self.assertTrue(any("remove the sidecar" in error for error in validation.errors))

    def test_cli_image_free_bootstrap_requires_explicit_incumbent_records(self):
        for portable in (False, True):
            previous, staged, introduced, _, pending, wrong, changed = self.image_free_bootstrap(portable)
            for before, after in ((previous, staged), (staged, introduced)):
                for prior, current in ((pending, pending), (None, None), (wrong, wrong), (pending, changed)):
                    with self.subTest(portable=portable, introducing=after is introduced, pending=prior):
                        result = self.rollout_cli(before, after, {}, {}, prior, current)
                        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertIn("requires explicit incumbent runtime capability evidence", result.stderr)

    def test_cli_all_false_incumbent_bootstrap_retains_pending_until_promotion(self):
        for portable in (False, True):
            previous, staged, introduced, active, pending, wrong, changed = self.image_free_bootstrap(portable)
            for before, after in ((previous, staged), (staged, introduced)):
                with self.subTest(portable=portable, introducing=after is introduced):
                    result = self.rollout_cli(before, after, active, active, pending, pending)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    for prior, current in ((None, None), (None, pending), (wrong, wrong),
                                           (pending, changed), (pending, None)):
                        self.assertNotEqual(self.rollout_cli(before, after, active, active, prior, current).returncode, 0)
                    self.assertNotEqual(self.rollout_cli(before, after, active, pending, pending).returncode, 0)
            result = self.rollout_cli(introduced, introduced, active, pending, pending)
            self.assertEqual(result.returncode, 0, result.stderr)
            for selected, prior, current in ((pending, None, None), (pending, wrong, None),
                                              (changed, pending, None), (pending, pending, pending)):
                self.assertNotEqual(self.rollout_cli(introduced, introduced, active, selected, prior, current).returncode, 0)

    @classmethod
    def compatibility_roots(cls) -> tuple[Path, Path]:
        if not hasattr(cls, "_compatibility_roots"):
            temporary = tempfile.TemporaryDirectory(prefix="ci-fleet-reviewed-inputs-")
            cls.addClassCleanup(temporary.cleanup)
            cls._compatibility_roots = prepare_compatibility_inputs(Path(temporary.name))
        return cls._compatibility_roots

    def test_managed_image_contract_rejects_missing_malformed_and_unreviewed_ids(self) -> None:
        config = reference_config()
        ref = first_controller(config)["engine_ref"]
        reviewed = {"amd64": {"controller": "sha256:" + "a" * 64, "runner": "sha256:" + "b" * 64}}
        for value, error in (
            (None, "null is not"), ([], "non-empty object"), ({}, "non-empty object"),
            ({"0" * 40: reviewed}, "nonzero full"), ({ref: {"ppc64": reviewed["amd64"]}}, "unsupported architecture"),
            ({ref: {"amd64": {"controller": "sha256:" + "a" * 64}}}, "missing keys: runner"),
        ):
            with self.subTest(value=value):
                config["managed_images"] = value
                self.assert_rejected(config, error)
        for digest in ("sha256:" + "0" * 64, "sha256:" + "A" * 64, "latest", [], {}, None):
            config["managed_images"] = {ref: copy.deepcopy(reviewed)}
            config["managed_images"][ref]["amd64"]["controller"] = digest
            self.assert_rejected(config, "nonzero sha256 image digest", strict=True)
        config["managed_images"] = {ref: copy.deepcopy(reviewed)}
        config["managed_images"][ref]["amd64"]["runner"] = "sha256:" + "a" * 64
        self.assert_rejected(config, "image IDs must differ")
        config["managed_images"] = {"1" * 40: reviewed}
        self.assert_rejected(config, "must have reviewed controller and runner digests")
        config.pop("managed_images")
        self.assert_rejected(config, "initial strict configuration requires reviewed image IDs", strict=True)
        self.assertEqual(errors_for(config), [])
        fixture = reference_config()
        fixture["managed_images"][ref] = {"amd64": {"controller": "sha256:" + "1" * 64, "runner": "sha256:" + "2" * 64}}
        self.assert_rejected(fixture, "replace the fixture image digest", strict=True)

    def test_initializer_only_replaces_the_unmodified_example_without_force(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(ROOT / "scripts", root / "scripts")
            shutil.copy2(ROOT / "fleet.schema.json", root)
            command = [sys.executable, str(root / "scripts/init.py"), *IMAGE_ARGS,
                       "--organization", "sample-org", "--project", "sample-app", "--engine-ref", "1" * 40]
            output = root / "fleet.json"
            edited = json.loads((ROOT / "fleet.json").read_bytes())
            first_controller(edited)["location"] = "second-site"
            custom = root / "custom.json"
            for path, args in ((output, []), (custom, ["--output", str(custom)])):
                with self.subTest(path=path):
                    original = json.dumps(edited).encode()
                    path.write_bytes(original)
                    result = subprocess.run(command + args, capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("--force", result.stderr)
                    self.assertEqual(path.read_bytes(), original)
                    subprocess.run(command + args + ["--force"], check=True)
                    self.assertEqual(json.loads(path.read_bytes())["organization"]["slug"], "sample-org")
            if not is_upstream_repository(ROOT):
                return
            original = (ROOT / "fleet.json").read_bytes()
            custom.write_bytes(original)
            result = subprocess.run([*command, "--output", str(custom)], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("--force", result.stderr)
            self.assertEqual(custom.read_bytes(), original)
            shutil.copy2(ROOT / "fleet.json", output)
            subprocess.run(command, check=True)
            self.assertEqual(json.loads(output.read_bytes())["organization"]["slug"], "sample-org")

    def test_initializer_requires_reviewed_images_before_replacing_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "fleet.json"
            command = [sys.executable, str(ROOT / "scripts/init.py"), "--organization", "sample-org",
                       "--project", "sample-app", "--engine-ref", "1" * 40, "--output", str(output), "--force"]
            output.write_text("preserve existing configuration\n")
            for arguments in ([], list(IMAGE_ARGS[:-2]),
                              [*IMAGE_ARGS[:3], "sha256:" + "0" * 64, *IMAGE_ARGS[4:]],
                              [*IMAGE_ARGS[:3], "sha256:" + "b" * 64, *IMAGE_ARGS[4:]],
                              [*IMAGE_ARGS[:3], "sha256:" + "1" * 64, *IMAGE_ARGS[4:]],
                              ["--architecture", "ppc64", *IMAGE_ARGS[2:]]):
                with self.subTest(arguments=arguments):
                    result = subprocess.run([*command, *arguments], capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(output.read_text(), "preserve existing configuration\n")
            subprocess.run([*command, *IMAGE_ARGS], check=True, stdout=subprocess.DEVNULL)
            config = json.loads(output.read_text())
            self.assertEqual(errors_for(config, strict=True), [])
            self.assertEqual(config["managed_images"]["1" * 40]["amd64"]["runner"], "sha256:" + "b" * 64)

    def test_managed_image_bootstrap_preserves_runtime_and_rejects_shortcuts(self) -> None:
        previous = reference_config()
        previous.pop("managed_images")
        name = next(iter(previous["controllers"]))
        previous["controllers"] = {name: previous["controllers"][name]}
        first_controller(previous)["engine_ref"] = "1" * 40
        first_controller(previous).pop("docker_network_policy", None)
        first_controller(previous).pop("docker_storage_retention", None)
        first_controller(previous)["status_reporting"] = {"enabled": True, "config_file": "/etc/ci-fleet/monitoring.env"}
        previous["organization"]["slug"] = "sample-org"
        project = first_project(previous)
        project["repository"] = "sample-org/sample-app"
        previous["runner_pools"][project["ci_pool"]]["allowed_repositories"] = [project["repository"]]
        active = {
            name: {"engine_ref": "1" * 40, "status_reporting_config": True, "required_status_reporting": True}
        }
        staged = copy.deepcopy(previous)
        first_controller(staged)["engine_ref"] = "2" * 40
        enforced = copy.deepcopy(staged)
        enforced["managed_images"] = {"2" * 40: {"amd64": {
            "controller": "sha256:" + "a" * 64, "runner": "sha256:" + "b" * 64
        }}}
        for before, after in ((previous, staged), (staged, enforced)):
            result = self.rollout_cli(before, after, active, active)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("requires next-engine capability evidence from the previous integrated sidecar", result.stderr)
        for before, after, error in (
            (previous, previous, "requires at least one engine_ref change"),
            (previous, enforced, "image-policy introduction must retain all manager-staging settings"),
            (enforced, staged, "cannot be removed after image enforcement"),
            ({"controllers": {}}, staged, "initial strict configuration requires reviewed image IDs"),
        ):
            with self.subTest(error=error):
                result = self.rollout_cli(before, after, active, active)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)
        unrelated = copy.deepcopy(staged)
        first_controller(unrelated)["max_runners"] += 1
        result = self.rollout_cli(previous, unrelated, active, active)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("manager-only staging may change only engine_ref", result.stderr)
        unrelated = copy.deepcopy(staged)
        unrelated["runner_pools"][project["ci_pool"]]["capacity_budget"] += 1
        result = self.rollout_cli(previous, unrelated, active, active)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("manager-only staging may change only controller engine_ref values", result.stderr)
        result = self.rollout_cli(previous, staged, active, {})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must retain incumbent runtime capability evidence", result.stderr)
        promoted = copy.deepcopy(active)
        promoted[name]["engine_ref"] = "2" * 40
        for before, after in ((previous, staged), (staged, enforced)):
            result = self.rollout_cli(before, after, active, active, promoted, promoted)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = self.rollout_cli(before, after, active, active, current_pending=promoted)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("requires next-engine capability evidence from the previous integrated sidecar", result.stderr)
        result = self.rollout_cli(previous, staged, active, active, promoted)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must retain pending next-engine evidence", result.stderr)
        admitted = copy.deepcopy(previous)
        first_controller(admitted)["docker_storage_retention"] = {"exclusive_fleet_daemon": True}
        admitted_staging = copy.deepcopy(staged)
        first_controller(admitted_staging)["docker_storage_retention"] = {"exclusive_fleet_daemon": True}
        result = self.rollout_cli(admitted, admitted_staging, active, active)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be removed in an earlier commit before changing engine_ref", result.stderr)
        result = self.rollout_cli(enforced, enforced, active, promoted, promoted)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_bootstrap_requires_target_capabilities_before_staging_and_activation(self) -> None:
        for settings, capabilities in (
            ({"status_reporting": {"enabled": False}}, {"status_reporting_config": True}),
            ({"status_reporting": {"enabled": True}}, {"status_reporting_config": True, "required_status_reporting": True}),
            ({"docker_network_policy": {}}, {"docker_network_policy_config": True}),
            ({"docker_network_policy": {"default_bridge_cidr": "192.0.2.0/24"}},
             {"docker_network_policy_config": True, "docker_default_bridge_cidr_config": True}),
            ({}, {}),
        ):
            previous = {"controllers": {"worker": {"engine_ref": "1" * 40, **settings}}}
            staged = {"controllers": {"worker": {"engine_ref": "2" * 40, **settings}}}
            enforced = {**staged, "managed_images": {"2" * 40: {}}}
            active = {"worker": {"engine_ref": "1" * 40, **capabilities}}
            target = {"engine_ref": "2" * 40, **capabilities}
            for before, after in ((previous, staged), (staged, enforced)):
                records = [(None, True), ({**target, "engine_ref": "3" * 40}, True), (target, False)]
                records.extend(({**target, key: False}, True) for key in capabilities)
                for record, rejected in records:
                    with self.subTest(settings=settings, activation="managed_images" in after, record=record):
                        validation = Validation()
                        validate_transition(before, after, active, validation, active,
                                            {"worker": record} if record is not None else {})
                        self.assertEqual(bool(validation.errors), rejected, validation.errors)

    def test_deployment_boundary_supports_only_external_staging_adoption(self) -> None:
        record = json.loads((ROOT / "template-compatibility.json").read_text(encoding="utf-8"))
        boundary = record["deployment_policy_boundary"]
        self.assertEqual(boundary["version"], 2)
        self.assertEqual(boundary["status"], "external-host-policy")
        self.assertFalse(boundary["approval_validation"])
        self.assertEqual(boundary["supported_executable_roles"], ["ordinary-ci"])
        self.assertEqual(boundary["supported_external_roles"], ["standalone-staging-deployer"])
        self.assertEqual(set(boundary["excluded_executable_roles"]), {
            "persistent-tester", "image-builder", "development-deployer",
            "production-deployer", "deploy-ref-writer",
        })
        deployer = boundary["standalone_deployer"]
        self.assertEqual(deployer["contract"], "docs/DEPLOYER-HOST.md")
        self.assertEqual(deployer["installer"], "scripts/install-deployer.sh")
        self.assertEqual(deployer["supported_environment"], "staging")
        self.assertEqual(deployer["production_operations"], "disabled")
        self.assertEqual(deployer["deploy_ref_writer"], "excluded")
        self.assertEqual(deployer["host_policy_schema_version"], 1)
        self.assertEqual(deployer["fleet_fields"], [])
        self.assertFalse(deployer["host_policy_in_git"])
        self.assertFalse(deployer["approval_evidence_in_git"])

    def test_deployer_pin_and_core_bytes_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            record = json.loads((ROOT / "template-compatibility.json").read_text())
            for key, values in (
                ("commit", ("main", "v1.0.0", "c67d18d", "0" * 40, "1" * 40,
                            "689c7c00deb0eebcb25f2284334a9f7168a25575")),
                ("repository", ("example-org/ci-fleet",)),
            ):
                for value in values:
                    candidate = copy.deepcopy(record)
                    candidate["deployment_policy_boundary"]["standalone_deployer"]["reviewed_core"][key] = value
                    (root / "template-compatibility.json").write_text(json.dumps(candidate))
                    with patch("test_core_compatibility.urllib.request.urlopen") as fetch:
                        with self.assertRaisesRegex(RuntimeError, "exact reviewed merged core pin"):
                            verify_deployer_contract(root)
                        fetch.assert_not_called()
            for version in (2, "1", True):
                with self.subTest(host_policy_schema_version=version):
                    candidate = copy.deepcopy(record)
                    candidate["deployment_policy_boundary"]["standalone_deployer"]["host_policy_schema_version"] = version
                    (root / "template-compatibility.json").write_text(json.dumps(candidate))
                    with patch("test_core_compatibility.urllib.request.urlopen") as fetch:
                        with self.assertRaisesRegex(RuntimeError, "host policy schema version 1"):
                            verify_deployer_contract(root)
                        fetch.assert_not_called()
            (root / "template-compatibility.json").write_text(json.dumps(record))
            with patch("test_core_compatibility.urllib.request.urlopen") as fetch:
                fetch.return_value.__enter__.return_value.read.return_value = b"corrupt core bytes"
                with self.assertRaisesRegex(RuntimeError, "reviewed deployer core bytes differ"):
                    verify_deployer_contract(root)

    def test_deployer_policy_and_privileged_routing_cannot_enter_inventory(self) -> None:
        for strict in (False, True):
            for section, key, value in (
                ("root", "deployer", {"core_ref": "main"}),
                ("controller", "deployer", {"artifact": "example/app:latest"}),
                ("pool", "role", "standalone-staging-deployer"),
                ("host_group", "runner_group", "ordinary-ci"),
                ("host_group", "routing_labels", ["ordinary-ci"]),
                ("environment", "deployer_conf", "deployer.conf"),
                ("environment", "source_commit", "main"),
                ("environment", "artifact_image", "example/app:latest"),
                ("environment", "checkpoint_evidence", "checkpoint-example"),
                ("environment", "ROLLBACK_EXCLUSIVE_SERVICES", "scheduler"),
                ("environment", "ROLLBACK_STOP_TIMEOUT_SECONDS", "120"),
                ("environment", "ROLLBACK_STOP_SIGNAL", "SIGTERM"),
                ("project", "deploy_ref_writer", True),
            ):
                with self.subTest(strict=strict, section=section, key=key):
                    config = reference_config()
                    targets = {
                        "root": config,
                        "controller": first_controller(config),
                        "pool": next(iter(config["runner_pools"].values())),
                        "host_group": config["host_groups"]["production-apps"],
                        "environment": config["environments"]["production"],
                        "project": first_project(config),
                    }
                    targets[section][key] = value
                    self.assert_rejected(config, f"unknown keys: {key}", strict=strict)

    def test_derived_repository_cannot_skip_deployer_verification(self) -> None:
        with patch("test_core_compatibility.is_upstream_repository", side_effect=lambda root: False if root == ROOT else is_upstream_repository(root)), \
                patch("test_core_compatibility.verify_deployer_contract", side_effect=RuntimeError("unreviewed deployer pin")) as verify, \
                patch.object(sys, "argv", ["test_core_compatibility.py"]):
            self.assertEqual(compatibility_main(), 1)
            verify.assert_called_once_with(ROOT, None)

    def test_explicit_derived_mode_checks_the_selected_repository_pin(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            record = json.loads((ROOT / "template-compatibility.json").read_text())
            record["deployment_policy_boundary"]["standalone_deployer"]["reviewed_core"]["commit"] = "1" * 40
            (Path(directory) / "template-compatibility.json").write_text(json.dumps(record))
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts/test_core_compatibility.py"), "--derived",
                 "--standalone-root", directory, "--deployer-core-root", directory],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("standalone deployer must use the exact reviewed merged core pin", result.stderr)

    def test_unsupported_approval_evidence_fails_in_every_mode(self) -> None:
        for evidence in (
            "system:circleci/pipelines/123",
            "url:data:text/plain,password=fake-value",
            "url:file:///home/deployer/.ssh/config",
            "url:https://approvals.example/RT?auth=fake-value",
            "url:https://approvals.example/RT?authorization=fake-value",
            "the exact reviewed commit SHA was approved: yes",
            "ticket:RT-1042",
            None,
        ):
            for strict in (False, True):
                for explicit in (False, True):
                    with self.subTest(evidence=evidence, strict=strict, explicit=explicit):
                        config = reference_config()
                        environment = config["environments"]["production"]
                        environment["approval_evidence"] = evidence
                        if explicit:
                            environment["approval_mechanism"] = "manual-external"
                        self.assert_rejected(config, "unknown keys: approval", strict=strict)

    def test_plan_and_approval_mechanisms_are_not_supported(self) -> None:
        schema = contract_schema()
        self.assertFalse(schema["properties"]["organization"]["additionalProperties"])
        self.assertNotIn("github_plan", schema["properties"]["organization"]["properties"])
        self.assertFalse(schema["$defs"]["environment"]["additionalProperties"])
        for key in ("approval_mechanism", "approval_evidence"):
            self.assertNotIn(key, schema["$defs"]["environment"]["properties"])
        for strict in (False, True):
            for plan in ("free", "team", "enterprise", None):
                config = reference_config()
                config["organization"]["github_plan"] = plan
                self.assert_rejected(config, "unknown keys: github_plan", strict=strict)
            for mechanism in ("github-environment", "manual-external", None):
                config = reference_config()
                config["environments"]["production"]["approval_mechanism"] = mechanism
                self.assert_rejected(config, "unknown keys: approval_mechanism", strict=strict)

    def test_privileged_role_extensions_are_not_supported(self) -> None:
        schema = contract_schema()["$defs"]["host_group"]["properties"]["role"]
        self.assertEqual(schema, {"const": "deployment"})
        for role in ("persistent-testing", "image-build", "standalone-staging-deployer", "production-deployer", "deploy-ref-writer"):
            for strict in (False, True):
                config = reference_config()
                config["host_groups"]["production-apps"]["role"] = role
                self.assert_rejected(config, "must equal deployment", strict=strict)

    def test_malformed_controllers_with_approval_evidence_do_not_crash(self) -> None:
        for controllers in ([], None, "invalid", 1):
            for strict in (False, True):
                config = reference_config()
                config["controllers"] = controllers
                config["environments"]["production"]["approval_evidence"] = "ticket:RT-1042"
                self.assert_rejected(config, "$.controllers: must be a non-empty object", strict=strict)

    def test_malformed_host_groups_report_structural_errors(self) -> None:
        for value in ([], None, "invalid", 1):
            for strict in (False, True):
                config = reference_config()
                config["host_groups"]["production-apps"] = value
                self.assert_rejected(config, "$.host_groups.production-apps: must be an object", strict=strict)

    def test_non_string_enum_values_report_structural_errors(self) -> None:
        valid, name, _, _ = self.pending_rollout()
        self.assertEqual(errors_for(valid, strict=True), [])
        for section, key, field in (
            ("controllers", name, "state"),
            ("controllers", name, "lifecycle"),
            ("host_groups", "production-apps", "role"),
            ("host_groups", "production-apps", "environment_class"),
            ("organization", None, "github_plan"),
            ("environments", "production", "approval_mechanism"),
        ):
            for value in ([], {}, None, 1):
                config = copy.deepcopy(valid)
                target = config[section] if key is None else config[section][key]
                path = f"$.{section}" if key is None else f"$.{section}.{key}"
                expected = f"{path}.{field}:" if field in target else f"{path}: unknown keys: {field}"
                target[field] = value
                for strict in (False, True):
                    with self.subTest(field=field, value=value, strict=strict):
                        self.assert_rejected(config, expected, strict=strict)

    def assert_rejected(self, config: dict, expected: str, *, strict: bool = False) -> None:
        errors = errors_for(config, strict=strict)
        self.assertTrue(any(expected in error for error in errors), errors)

    def assert_engine_ref_contract(self, value: str, accepted: bool) -> None:
        config = reference_config()
        first_controller(config)["engine_ref"] = value
        self.assertEqual(schema_accepts_engine_ref(value), accepted)
        if accepted:
            self.assertEqual(errors_for(config), [])
        else:
            name = next(iter(config["controllers"]))
            self.assert_rejected(config, f"$.controllers.{name}.engine_ref: must be a nonzero full lowercase commit SHA")

    def assert_delivery_engine_contract(self, value: str, accepted: bool) -> None:
        config = reference_config()
        config["organization"]["delivery_engine"] = value
        self.assertEqual(schema_accepts_delivery_engine(value), accepted)
        self.assertEqual(errors_for(config) == [], accepted)

    def test_reference_configuration_is_valid(self) -> None:
        self.assertEqual(errors_for(reference_config()), [])

    def test_schema_defines_optional_controller_capabilities(self) -> None:
        controller = contract_schema()["$defs"]["controller"]
        self.assertNotIn("docker_network_policy", controller["required"])
        self.assertNotIn("status_reporting", controller["required"])
        self.assertNotIn("docker_storage_retention", controller["required"])
        self.assertNotIn("endpoint_ui", controller["required"])
        observer = controller["properties"]["endpoint_ui"]
        self.assertFalse(observer["additionalProperties"])
        self.assertEqual(observer["required"], ["enabled", "access_file"])
        self.assertIs(observer["properties"]["enabled"]["const"], True)
        self.assertEqual(observer["properties"]["access_file"]["const"], "/etc/ci-fleet/observer/access.json")
        retention = controller["properties"]["docker_storage_retention"]
        self.assertFalse(retention["additionalProperties"])
        self.assertEqual(retention["required"], ["exclusive_fleet_daemon"])
        self.assertIs(retention["properties"]["exclusive_fleet_daemon"]["const"], True)
        self.assertEqual(controller["if"], {"required": ["docker_storage_retention"]})
        self.assertEqual(controller["then"]["properties"]["state"]["enum"], ["active", "drained"])
        network = controller["properties"]["docker_network_policy"]
        self.assertEqual(
            network["required"],
            ["default_address_pools", "networks_per_runner", "reserve_subnets"],
        )
        self.assertEqual(network["properties"]["default_address_pools"]["maxItems"], 64)
        self.assertEqual(network["properties"]["default_bridge_cidr"], {"type": "string"})
        self.assertEqual(
            network["properties"]["default_address_pools"]["items"]["properties"]["size"]["maximum"],
            29,
        )
        reporting = controller["properties"]["status_reporting"]
        self.assertEqual(reporting["required"], ["enabled", "config_file"])
        self.assertEqual(
            reporting["properties"]["config_file"]["const"],
            "/etc/ci-fleet/monitoring.env",
        )

    def test_optional_docker_network_policy_enforces_core_semantics(self) -> None:
        config = reference_config()
        controller = first_controller(config)
        controller["max_runners"] = 1
        policy = {
            "networks_per_runner": 1,
            "reserve_subnets": 1,
            "default_address_pools": [{"base": "198.51.100.0/24", "size": 28}],
        }
        controller["docker_network_policy"] = policy
        self.assertEqual(errors_for(config), [])

        cases = (
            ({**policy, "extra": True}, "unknown keys: extra"),
            (None, "must be an object"),
            ({**policy, "default_address_pools": [{"base": "2001:db8::/64", "size": 28}]}, "IPv4"),
            ({**policy, "default_address_pools": [{"base": "198.51.100.1/24", "size": 28}]}, "malformed"),
            ({**policy, "default_address_pools": [{"base": "198.51.100.0/24", "size": 23}]}, "impossible subnet count"),
            ({**policy, "default_address_pools": [{"base": "198.51.100.0/24", "size": 30}]}, "between 0 and 29"),
            ({**policy, "default_address_pools": [
                {"base": "198.51.100.0/24", "size": 28},
                {"base": "198.51.100.128/25", "size": 28},
            ]}, "overlaps"),
            ({**policy, "default_address_pools": [{"base": "198.51.100.0/24", "size": 29}] * 65}, "must not exceed 64"),
            ({**policy, "default_address_pools": [{"base": "198.51.100.0/29", "size": 29}]}, "controller Compose network"),
        )
        for value, expected in cases:
            with self.subTest(expected=expected):
                controller["docker_network_policy"] = value
                self.assert_rejected(config, expected)

        controller["state"] = "disabled"
        controller["max_runners"] = 100
        controller["docker_network_policy"] = {
            **policy,
            "networks_per_runner": 100,
            "default_address_pools": [{"base": "198.51.100.0/28", "size": 29}],
        }
        self.assertEqual(errors_for(config), [])
        self.assert_rejected(config, "reviewed operational Docker pool CIDR", strict=True)

    def test_standalone_docker_network_policy_requires_current_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "fleet.json"
            config = initialize_sample(config_path)
            first_controller(config).pop("status_reporting", None)
            first_controller(config)["docker_network_policy"] = {
                "networks_per_runner": 1,
                "reserve_subnets": 1,
                "default_address_pools": [{"base": "10.255.255.0/24", "size": 28}],
                "default_bridge_cidr": "10.255.254.1/24",
            }
            result = self.rollout_cli(None, config)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(
                "requires Docker network policy configuration capability evidence for this controller and engine_ref",
                result.stderr,
            )
            record = {
                "engine_ref": "1" * 40,
                "status_reporting_config": False,
                "required_status_reporting": False,
                "docker_network_policy_config": True,
            }
            evidence = {next(iter(config["controllers"])): record}
            missing_bridge = self.rollout_cli(None, config, current_active=evidence)
            self.assertNotEqual(missing_bridge.returncode, 0)
            self.assertIn("requires default bridge CIDR capability evidence", missing_bridge.stderr)
            record["docker_default_bridge_cidr_config"] = True
            accepted = self.rollout_cli(None, config, current_active=evidence)
            self.assertEqual(accepted.returncode, 0, accepted.stderr)

    def test_default_bridge_policy_rejects_unusable_overlap_and_insufficient_capacity(self) -> None:
        config = reference_config()
        controller = first_controller(config)
        controller["max_runners"] = 1
        policy = {
            "networks_per_runner": 1,
            "reserve_subnets": 1,
            "default_address_pools": [{"base": "198.51.100.0/24", "size": 28}],
            "default_bridge_cidr": "203.0.113.1/24",
        }
        controller["docker_network_policy"] = policy
        self.assertEqual(errors_for(config), [])
        for bridge, expected in (
            (None, "must be an IPv4 interface CIDR"),
            (True, "must be an IPv4 interface CIDR"),
            ("invalid", "malformed IPv4 interface CIDR"),
            ("2001:db8::1/64", "must be an IPv4 interface CIDR"),
            ("203.0.113.1/30", "at least six usable addresses"),
            ("203.0.113.0/24", "usable host address"),
            ("203.0.113.255/24", "usable host address"),
            ("198.51.100.1/24", "must not overlap"),
        ):
            with self.subTest(bridge=bridge):
                policy["default_bridge_cidr"] = bridge
                self.assert_rejected(config, expected)

        policy["default_bridge_cidr"] = "203.0.113.1/29"
        controller["max_runners"] = 5
        config["runner_pools"][controller["pool"]]["capacity_budget"] = 5
        self.assert_rejected(config, "max_runners + reserve_subnets usable container addresses")
        controller["state"] = "disabled"
        self.assertEqual(errors_for(config), [])

        policy["default_address_pools"] = [{"base": "10.255.255.0/24", "size": 28}]
        self.assert_rejected(config, "reviewed operational Docker bridge CIDR", strict=True)

    def test_bridge_review_example_is_valid_only_before_strict_operational_adoption(self) -> None:
        policy = json.loads((ROOT / "examples" / "docker-network-policy.json").read_text())
        networks = [ipaddress.ip_network(pool["base"]) for pool in policy["default_address_pools"]]
        networks.append(ipaddress.ip_interface(policy["default_bridge_cidr"]).network)
        for network in networks:
            self.assertTrue(any(network.subnet_of(block) for block in RFC_5737_NETWORKS), network)
        validation = Validation()
        validate_docker_network_policy(policy, "docker_network_policy", 1, validation)
        self.assertEqual(validation.errors, [])
        validate_docker_network_policy(policy, "docker_network_policy", 1, validation, strict=True)
        self.assertTrue(any("reviewed operational Docker pool CIDR" in error for error in validation.errors))
        policy["default_address_pools"] = [{"base": "10.255.255.0/24", "size": 28}]
        validation = Validation()
        validate_docker_network_policy(policy, "docker_network_policy", 1, validation, strict=True)
        self.assertTrue(any("reviewed operational Docker bridge CIDR" in error for error in validation.errors))

    def bridge_record(self):
        return {
            "engine_ref": "1" * 40,
            "status_reporting_config": False,
            "required_status_reporting": False,
            "docker_network_policy_config": True,
            "docker_default_bridge_cidr_config": True,
        }

    def test_bridge_capability_evidence_is_typed_for_active_and_next_records(self) -> None:
        for source in ("engine-rollout-evidence.json", "next-engine-rollout-evidence.json"):
            record = self.bridge_record()
            evidence = {"schema_version": 1, "status_reporting_engine_capabilities": {"ci-01": record}}
            validation = Validation()
            parsed = validate_rollout_evidence(evidence, validation, source)
            self.assertEqual(validation.errors, [])
            self.assertEqual(parsed["ci-01"], record)
            for invalid in (1, "true", None):
                with self.subTest(source=source, invalid=invalid):
                    record["docker_default_bridge_cidr_config"] = invalid
                    validation = Validation()
                    self.assertEqual(validate_rollout_evidence(evidence, validation, source), {})
                    self.assertTrue(any("docker_default_bridge_cidr_config: must be a boolean" in error for error in validation.errors))

    def test_bridge_activation_on_existing_pools_through_cli(self):
        previous, name, supported, _ = self.pending_rollout()
        current = copy.deepcopy(previous)
        current["controllers"][name]["docker_network_policy"]["default_bridge_cidr"] = "10.65.0.1/24"
        pools_only = copy.deepcopy(supported)
        del pools_only[name]["docker_default_bridge_cidr_config"]
        bridge_only = copy.deepcopy(supported)
        bridge_only[name]["docker_network_policy_config"] = False
        path = f"$.controllers.{name}.docker_network_policy"
        bridge = f"{path}.default_bridge_cidr"
        network_error = f"{path}: requires Docker network policy configuration capability evidence"
        for strict in (True, False):
            with self.subTest(strict=strict):
                invalid = self.rollout_cli(None, previous, current_active=bridge_only, strict=strict)
                self.assertEqual(invalid.returncode, 1)
                self.assertIn(network_error, invalid.stderr)
                pools = self.rollout_cli(None, previous, current_active=pools_only, strict=strict)
                self.assertEqual(pools.returncode, 0, pools.stderr)
                staged = self.rollout_cli(previous, previous, pools_only, supported, strict=strict)
                self.assertEqual(staged.returncode, 0, staged.stderr)
                activated = self.rollout_cli(previous, current, supported, supported, strict=strict)
                self.assertEqual(activated.returncode, 0, activated.stderr)
            for prior, active, error in (
                (pools_only, supported, f"{bridge}: requires reviewed evidence from the previous integrated state"),
                (supported, pools_only, f"{bridge}: requires default bridge CIDR capability evidence"),
                (supported, bridge_only, network_error),
            ):
                with self.subTest(strict=strict, error=error):
                    result = self.rollout_cli(previous, current, prior, active, strict=strict)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn(error, result.stderr)

    def test_default_bridge_introduction_and_removal_require_separate_engine_changes(self) -> None:
        previous = reference_config()
        name = next(iter(previous["controllers"]))
        controller = first_controller(previous)
        previous["controllers"] = {name: controller}
        controller.pop("status_reporting", None)
        controller["engine_ref"] = "1" * 40
        controller["docker_network_policy"] = {
            "networks_per_runner": 1,
            "reserve_subnets": 1,
            "default_address_pools": [{"base": "198.51.100.0/24", "size": 28}],
        }
        current = copy.deepcopy(previous)
        first_controller(current)["docker_network_policy"]["default_bridge_cidr"] = "203.0.113.1/24"
        record = self.bridge_record()
        validation = Validation()
        validate_transition(previous, current, {name: record}, validation, {name: record})
        self.assertEqual(validation.errors, [])

        validation = Validation()
        validate_transition(previous, current, {name: record}, validation, {
            name: {**record, "docker_default_bridge_cidr_config": False},
        })
        self.assertTrue(any("previous integrated state" in error and "default bridge CIDR" in error for error in validation.errors))

        first_controller(current)["engine_ref"] = "2" * 40
        promoted = {name: {**record, "engine_ref": "2" * 40}}
        validation = Validation()
        validate_transition(previous, current, promoted, validation, {name: record}, promoted)
        self.assertTrue(any("later commit" in error and "default_bridge_cidr" in error for error in validation.errors))

        first_controller(current)["engine_ref"] = "1" * 40
        validation = Validation()
        validate_transition(current, previous, {name: record}, validation, {name: record})
        self.assertEqual(validation.errors, [])
        first_controller(previous)["engine_ref"] = "2" * 40
        validation = Validation()
        validate_transition(current, previous, promoted, validation, {name: record}, promoted)
        self.assertTrue(any("must be removed before changing engine_ref" in error for error in validation.errors))

    def test_storage_retention_admits_only_explicit_exclusive_daemon(self) -> None:
        config = reference_config()
        controller = first_controller(config)
        controller["docker_storage_retention"] = {"exclusive_fleet_daemon": True}
        self.assertEqual(errors_for(config), [])
        for value, expected in (
            (None, "must be an object"),
            (False, "must be an object"),
            ([], "must be an object"),
            ({}, "missing keys: exclusive_fleet_daemon"),
            ({"exclusive_fleet_daemon": False}, "shared daemons are not admitted"),
            ({"exclusive_fleet_daemon": 1}, "shared daemons are not admitted"),
            ({"exclusive_fleet_daemon": "true"}, "shared daemons are not admitted"),
            ({"exclusive_fleet_daemon": True, "extra": True}, "unknown keys: extra"),
        ):
            with self.subTest(value=value):
                controller["docker_storage_retention"] = value
                self.assert_rejected(config, expected)
        controller.pop("docker_storage_retention")
        self.assertEqual(errors_for(config), [])

    def test_storage_retention_engine_first_admission_through_cli(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base_path = root / "base.json"
            base = initialize_sample(base_path)
            base["managed_images"]["2" * 40] = copy.deepcopy(base["managed_images"]["1" * 40])
            controller = first_controller(base)
            self.assertNotIn("docker_storage_retention", controller)
            controller.pop("status_reporting", None)
            controller.pop("docker_network_policy", None)
            admitted = copy.deepcopy(base)
            first_controller(admitted)["docker_storage_retention"] = {"exclusive_fleet_daemon": True}
            new_engine = copy.deepcopy(base)
            first_controller(new_engine)["engine_ref"] = "2" * 40
            admitted_new_engine = copy.deepcopy(admitted)
            first_controller(admitted_new_engine)["engine_ref"] = "2" * 40
            controller_name = next(iter(base["controllers"]))
            cases = (
                ("default omission", {"controllers": {}}, base, None),
                ("new controller admission", {"controllers": {}}, admitted, "new controller"),
                ("null predecessor", {"controllers": {controller_name: None}}, admitted, "new controller"),
                ("list predecessor", {"controllers": {controller_name: []}}, admitted, "new controller"),
                ("predecessor without engine", {"controllers": {controller_name: {}}}, admitted, "later commit"),
                ("admission with pin change", base, admitted_new_engine, "later commit"),
                ("later same-engine admission", base, admitted, None),
                ("retained admission", admitted, admitted, None),
                ("retained admission with pin change", admitted, admitted_new_engine,
                 "must be removed in an earlier commit before changing engine_ref"),
                ("removal with pin change", admitted, new_engine,
                 "must be removed in an earlier commit before changing engine_ref"),
                ("same-engine removal", admitted, base, None),
                ("pin change after removal", base, new_engine, None),
                ("later admission on new engine", new_engine, admitted_new_engine, None),
            )
            target = {controller_name: {"engine_ref": "2" * 40,
                                        "status_reporting_config": False, "required_status_reporting": False}}
            for name, previous, current, rejection in cases:
                with self.subTest(case=name):
                    evidence = target if name == "pin change after removal" else None
                    result = self.rollout_cli(previous, current, current_active=evidence, pending=evidence)
                    if rejection is None:
                        self.assertEqual(result.returncode, 0, result.stderr)
                    else:
                        self.assertNotEqual(result.returncode, 0, result.stdout)
                        self.assertIn("docker_storage_retention", result.stderr)
                        self.assertIn(rejection, result.stderr)

            with self.subTest(case="next-engine evidence cannot attest storage retention"):
                result = self.rollout_cli(admitted, admitted_new_engine, current_active=target, pending=target)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("docker_storage_retention", result.stderr)
                self.assertIn("must be removed in an earlier commit before changing engine_ref", result.stderr)

    def test_storage_retention_cli_requires_deployed_predecessor_and_current_states(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            current_path = root / "current.json"
            base = initialize_sample(current_path)

            for old_retention, new_retention in ((False, False), (False, True), (True, False), (True, True)):
                for old_state in ("active", "drained", "disabled"):
                    for new_state in ("active", "drained", "disabled"):
                        with self.subTest(old_retention=old_retention, new_retention=new_retention,
                                          old_state=old_state, new_state=new_state):
                            previous = copy.deepcopy(base)
                            current = copy.deepcopy(base)
                            first_controller(previous)["state"] = old_state
                            first_controller(current)["state"] = new_state
                            if old_retention:
                                first_controller(previous)["docker_storage_retention"] = {"exclusive_fleet_daemon": True}
                            if new_retention:
                                first_controller(current)["docker_storage_retention"] = {"exclusive_fleet_daemon": True}
                            result = self.rollout_cli(previous, current)
                            accepted = not new_retention or (old_state != "disabled" and new_state != "disabled")
                            self.assertEqual(result.returncode, 0 if accepted else 1, result.stdout + result.stderr)
                            if not accepted:
                                self.assertIn("docker_storage_retention", result.stderr)
                                self.assertNotIn("Traceback", result.stderr)

            admitted = copy.deepcopy(base)
            first_controller(admitted)["docker_storage_retention"] = {"exclusive_fleet_daemon": True}
            for old_retention in (False, True):
                for old_state in (None, [], {}, True, "invalid", "MISSING"):
                    with self.subTest(old_retention=old_retention, malformed_state=old_state):
                        previous = copy.deepcopy(admitted if old_retention else base)
                        if old_state == "MISSING":
                            first_controller(previous).pop("state")
                        else:
                            first_controller(previous)["state"] = old_state
                        result = self.rollout_cli(previous, admitted)
                        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                        self.assertIn("docker_storage_retention", result.stderr)
                        self.assertNotIn("Traceback", result.stderr)

            disabled_admission = copy.deepcopy(admitted)
            first_controller(disabled_admission)["state"] = "disabled"
            result = self.rollout_cli(None, disabled_admission)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("docker_storage_retention", result.stderr)
            self.assertTrue(any("docker_storage_retention" in error for error in errors_for(disabled_admission)))

    def test_rollout_cli_rejects_missing_or_malformed_previous_controllers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            current_path = root / "current.json"
            previous_path = root / "previous.json"
            current = initialize_sample(current_path)
            first_controller(current)["docker_storage_retention"] = {"exclusive_fleet_daemon": True}
            current_path.write_text(json.dumps(current))
            for previous in (None, [], {}, {"controllers": None}, {"controllers": []}, {"controllers": "invalid"}):
                with self.subTest(previous=previous):
                    previous_path.write_text(json.dumps(previous))
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "scripts" / "validate.py"),
                         "--strict", "--skip-path-scan", "--config", str(current_path),
                         "--previous-config", str(previous_path)],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                    )
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn("--previous-config: must contain a controllers object for rollout validation", result.stderr)
                    self.assertNotIn("Traceback", result.stderr)

    def test_optional_capabilities_require_previous_integrated_engine_evidence(self) -> None:
        previous = reference_config()
        controller_name = next(iter(previous["controllers"]))
        previous["controllers"] = {controller_name: previous["controllers"][controller_name]}
        previous_controller = first_controller(previous)
        previous_controller["engine_ref"] = "1" * 40
        previous_controller.pop("status_reporting", None)
        previous_controller.pop("docker_network_policy", None)
        current = copy.deepcopy(previous)
        controller = first_controller(current)
        controller["engine_ref"] = "2" * 40
        controller["max_runners"] = 1
        controller["status_reporting"] = {
            "enabled": False,
            "config_file": "/etc/ci-fleet/monitoring.env",
        }
        controller["docker_network_policy"] = {
            "networks_per_runner": 1,
            "reserve_subnets": 1,
            "default_address_pools": [{"base": "198.51.100.0/24", "size": 28}],
        }
        evidence = {
            controller_name: {
                "engine_ref": "2" * 40,
                "status_reporting_config": True,
                "required_status_reporting": False,
                "docker_network_policy_config": True,
            }
        }
        result = self.rollout_cli(previous, current, {}, evidence, strict=False)
        self.assertNotEqual(result.returncode, 0)
        for field in ("status_reporting", "docker_network_policy"):
            self.assertIn(f"$.controllers.{controller_name}.{field}: must be introduced in a later commit", result.stderr)

        previous = copy.deepcopy(current)
        first_controller(previous).pop("status_reporting")
        first_controller(previous).pop("docker_network_policy")
        result = self.rollout_cli(previous, current, evidence, evidence, strict=False)
        self.assertEqual(result.returncode, 0, result.stderr)

        invalid = copy.deepcopy(current)
        first_controller(invalid)["status_reporting"] = None
        self.assert_rejected(invalid, "must be an object")

    def test_engine_upgrade_requires_previously_staged_next_engine_evidence(self) -> None:
        previous = reference_config()
        controller_name = next(iter(previous["controllers"]))
        previous_controller = first_controller(previous)
        previous_controller["engine_ref"] = "1" * 40
        previous_controller["status_reporting"] = {
            "enabled": True,
            "config_file": "/etc/ci-fleet/monitoring.env",
        }
        previous_controller["docker_network_policy"] = {
            "networks_per_runner": 1,
            "reserve_subnets": 1,
            "default_address_pools": [{"base": "198.51.100.0/24", "size": 28}],
        }
        current = copy.deepcopy(previous)
        first_controller(current)["engine_ref"] = "2" * 40

        def evidence(engine_ref: str) -> dict:
            return {
                controller_name: {
                    "engine_ref": engine_ref,
                    "status_reporting_config": True,
                    "required_status_reporting": True,
                    "docker_network_policy_config": True,
                }
            }

        active = evidence("1" * 40)
        target = evidence("2" * 40)
        result = self.rollout_cli(previous, current, active, target, current_pending=target, strict=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "requires next-engine capability evidence from the previous integrated sidecar",
            result.stderr,
        )

        path = f"$.controllers.{controller_name}"
        self.assertIn(f"{path}.docker_network_policy: requires Docker network policy configuration capability evidence",
                      result.stderr)
        self.assertIn(f"{path}.status_reporting: requires status-reporting configuration capability evidence", result.stderr)

    def test_staged_next_engine_evidence_permits_later_promotion(self) -> None:
        previous = reference_config()
        controller_name = next(iter(previous["controllers"]))
        previous["controllers"] = {controller_name: previous["controllers"][controller_name]}
        controller = first_controller(previous)
        controller["engine_ref"] = "1" * 40
        controller["max_runners"] = 1
        controller["status_reporting"] = {
            "enabled": True,
            "config_file": "/etc/ci-fleet/monitoring.env",
        }
        controller["docker_network_policy"] = {
            "networks_per_runner": 1,
            "reserve_subnets": 1,
            "default_address_pools": [{"base": "198.51.100.0/24", "size": 28}],
            "default_bridge_cidr": "203.0.113.1/24",
        }
        promoted = copy.deepcopy(previous)
        first_controller(promoted)["engine_ref"] = "2" * 40
        active = {
            "engine_ref": "1" * 40,
            "status_reporting_config": True,
            "required_status_reporting": True,
            "docker_network_policy_config": True,
            "docker_default_bridge_cidr_config": True,
        }
        incumbent = {controller_name: active}
        target = {controller_name: {**active, "engine_ref": "2" * 40}}
        staging = self.rollout_cli(previous, previous, incumbent, incumbent, current_pending=target, strict=False)
        self.assertEqual(staging.returncode, 0, staging.stderr)
        promotion = self.rollout_cli(previous, promoted, incumbent, target, target, strict=False)
        self.assertEqual(promotion.returncode, 0, promotion.stderr)

        empty = self.rollout_cli(previous, promoted, incumbent, target, target, {}, strict=False)
        self.assertNotEqual(empty.returncode, 0)
        self.assertIn("must contain at least one staged record", empty.stderr)

        retained = self.rollout_cli(previous, promoted, incumbent, target, target, target, strict=False)
        self.assertNotEqual(retained.returncode, 0)
        self.assertIn("remove the promoted record from the sidecar", retained.stderr)

        missing = self.rollout_cli(previous, promoted, incumbent, target, strict=False)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("previous integrated sidecar", missing.stderr)

        invalid = copy.deepcopy(incumbent)
        invalid[controller_name]["engine_ref"] = "9" * 40
        nonintegrated = self.rollout_cli(previous, promoted, invalid, target, target, strict=False)
        self.assertNotEqual(nonintegrated.returncode, 0)
        self.assertIn("must match the previous integrated controller engine_ref", nonintegrated.stderr)

        for capability, expected in (
            ("engine_ref", "requires next-engine capability evidence from the previous integrated sidecar"),
            ("status_reporting_config", "requires status-reporting configuration capability evidence"),
            ("required_status_reporting", "requires required status-reporting rollout evidence"),
            ("docker_network_policy_config", "requires Docker network policy configuration capability evidence"),
            ("docker_default_bridge_cidr_config", "requires default bridge CIDR capability evidence"),
        ):
            with self.subTest(capability=capability):
                invalid = copy.deepcopy(target)
                record = invalid[controller_name]
                record[capability] = "3" * 40 if capability == "engine_ref" else False
                insufficient = self.rollout_cli(previous, promoted, incumbent, target, invalid, strict=False)
                self.assertNotEqual(insufficient.returncode, 0)
                self.assertIn(expected, insufficient.stderr)

    def test_network_only_staged_next_engine_evidence_permits_later_promotion(self) -> None:
        previous = reference_config()
        controller_name = next(iter(previous["controllers"]))
        previous["controllers"] = {controller_name: previous["controllers"][controller_name]}
        controller = first_controller(previous)
        controller["engine_ref"] = "1" * 40
        controller["max_runners"] = 1
        controller.pop("status_reporting", None)
        controller["docker_network_policy"] = {
            "networks_per_runner": 1,
            "reserve_subnets": 1,
            "default_address_pools": [{"base": "198.51.100.0/24", "size": 28}],
        }
        promoted = copy.deepcopy(previous)
        first_controller(promoted)["engine_ref"] = "2" * 40
        active = {
            "engine_ref": "1" * 40,
            "status_reporting_config": False,
            "required_status_reporting": False,
            "docker_network_policy_config": True,
        }
        incumbent = {controller_name: active}
        target = {controller_name: {**active, "engine_ref": "2" * 40}}
        before_network = copy.deepcopy(previous)
        first_controller(before_network).pop("docker_network_policy")
        rejected = self.rollout_cli(before_network, previous, {}, incumbent, strict=False)
        self.assertEqual(rejected.returncode, 1, rejected.stderr)
        path = f"$.controllers.{controller_name}.docker_network_policy"
        self.assertIn(f"{path}: requires reviewed evidence from the previous integrated state", rejected.stderr)
        self.assertIn(f"{path}: requires Docker network policy configuration capability evidence", rejected.stderr)
        accepted = self.rollout_cli(before_network, previous, incumbent, incumbent, strict=False)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        staging = self.rollout_cli(previous, previous, incumbent, incumbent, current_pending=target, strict=False)
        self.assertEqual(staging.returncode, 0, staging.stderr)
        promotion = self.rollout_cli(previous, promoted, incumbent, target, target, strict=False)
        self.assertEqual(promotion.returncode, 0, promotion.stderr)

    def test_status_only_disabled_staged_next_engine_evidence_permits_later_promotion(self) -> None:
        previous = reference_config()
        controller_name = next(iter(previous["controllers"]))
        previous["controllers"] = {controller_name: previous["controllers"][controller_name]}
        controller = first_controller(previous)
        controller["engine_ref"] = "1" * 40
        controller.pop("docker_network_policy", None)
        controller["status_reporting"] = {
            "enabled": False,
            "config_file": "/etc/ci-fleet/monitoring.env",
        }
        promoted = copy.deepcopy(previous)
        first_controller(promoted)["engine_ref"] = "2" * 40

        def evidence(engine_ref: str) -> dict:
            return {
                controller_name: {
                    "engine_ref": engine_ref,
                    "status_reporting_config": True,
                    "required_status_reporting": False,
                }
            }

        incumbent = evidence("1" * 40)
        target = evidence("2" * 40)
        staging = self.rollout_cli(previous, previous, incumbent, incumbent, current_pending=target, strict=False)
        self.assertEqual(staging.returncode, 0, staging.stderr)
        promotion = self.rollout_cli(previous, promoted, incumbent, target, target, strict=False)
        self.assertEqual(promotion.returncode, 0, promotion.stderr)

    def test_rollout_fixtures_ignore_additional_adopter_controllers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            derived = Path(directory) / "derived"
            shutil.copytree(
                ROOT,
                derived,
                ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"),
            )
            config_path = derived / "fleet.json"
            config = json.loads(config_path.read_text(encoding="utf-8"))
            config["organization"]["slug"] = "derived-org"
            project = first_project(config)
            project["repository"] = "derived-org/derived-app"
            config["runner_pools"][project["ci_pool"]]["allowed_repositories"] = [project["repository"]]
            controller = first_controller(config)
            controller["max_runners"] = 20
            config["runner_pools"][controller["pool"]]["capacity_budget"] = 20
            controller.pop("status_reporting", None)
            controller.pop("docker_network_policy", None)
            extra = copy.deepcopy(controller)
            extra.update({
                "location": "derived-site-b",
                "state": "disabled",
                "scale_set_name": "derived-ci-02",
                "engine_ref": "3" * 40,
                "status_reporting": {
                    "enabled": False,
                    "config_file": "/etc/ci-fleet/monitoring.env",
                },
            })
            config["controllers"]["derived-ci-02"] = extra
            config["managed_images"] = {
                c["engine_ref"]: {"amd64": {"controller": "sha256:" + "a" * 64, "runner": "sha256:" + "b" * 64}}
                for c in config["controllers"].values()
            }
            config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
            evidence = {
                "schema_version": 1,
                "status_reporting_engine_capabilities": {
                    "derived-ci-02": {
                        "engine_ref": "3" * 40,
                        "status_reporting_config": True,
                        "required_status_reporting": False,
                    }
                },
            }
            (derived / "engine-rollout-evidence.json").write_text(
                json.dumps(evidence, indent=2) + "\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "init", "-q", str(derived)], check=True)
            subprocess.run(
                [
                    "git", "-C", str(derived), "remote", "add", "origin",
                    "https://github.com/derived-org/derived-config.git",
                ],
                check=True,
            )
            strict = subprocess.run(
                [str(derived / "scripts" / "validate.sh"), "--strict"],
                cwd=derived,
                capture_output=True, text=True,
            )
            self.assertEqual(strict.returncode, 0, strict.stderr)
            result = subprocess.run(
                [
                    sys.executable,
                    str(derived / "scripts" / "test_policy.py"),
                    "PolicyTests.test_optional_capabilities_require_previous_integrated_engine_evidence",
                    "PolicyTests.test_staged_next_engine_evidence_permits_later_promotion",
                    "PolicyTests.test_network_only_staged_next_engine_evidence_permits_later_promotion",
                    "PolicyTests.test_status_only_disabled_staged_next_engine_evidence_permits_later_promotion",
                ],
                cwd=derived,
                capture_output=True, text=True,
            )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_primary_rollout_evidence_rejects_nested_next_engine(self) -> None:
        validation = Validation()
        validate_rollout_evidence(
            {
                "schema_version": 1,
                "status_reporting_engine_capabilities": {
                    "example-ci-01": {
                        "engine_ref": "1" * 40,
                        "status_reporting_config": False,
                        "required_status_reporting": False,
                        "next_engine": {
                            "engine_ref": "2" * 40,
                            "status_reporting_config": False,
                            "required_status_reporting": False,
                        },
                    }
                },
            },
            validation,
        )
        self.assertTrue(any("unknown keys: next_engine" in error for error in validation.errors), validation.errors)

    def test_malformed_current_controllers_with_next_engine_sidecar_fails_cleanly(self) -> None:
        config = reference_config()
        controller_name = next(iter(config["controllers"]))
        engine_ref = first_controller(config)["engine_ref"]
        config["controllers"] = []

        def evidence(ref: str) -> dict:
            return {controller_name: {
                "engine_ref": ref, "status_reporting_config": False, "required_status_reporting": False,
            }}

        result = self.rollout_cli(None, config, current_active=evidence(engine_ref),
                                  current_pending=evidence("1" * 40), strict=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("AttributeError", result.stderr)
        self.assertIn("$.controllers: must be a non-empty object", result.stderr)
        self.assertIn("FAILED:", result.stderr)

    def test_malformed_previous_controllers_with_next_engine_sidecar_fails_cleanly(self) -> None:
        config = reference_config()
        controller_name = next(iter(config["controllers"]))
        engine_ref = first_controller(config)["engine_ref"]
        previous = copy.deepcopy(config)
        previous["controllers"] = []

        evidence = {
            controller_name: {
                "engine_ref": engine_ref,
                "status_reporting_config": False,
                "required_status_reporting": False,
            }
        }
        result = self.rollout_cli(previous, config, evidence, evidence, evidence, strict=False)

        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("AttributeError", result.stderr)
        self.assertIn("must reference a previous integrated controller", result.stderr)
        self.assertIn("FAILED:", result.stderr)

    def test_new_controller_cannot_introduce_docker_network_policy(self) -> None:
        previous = reference_config()
        current = copy.deepcopy(previous)
        controller = copy.deepcopy(first_controller(current))
        controller["state"] = "disabled"
        controller["scale_set_name"] = "new-ci-02"
        controller["docker_network_policy"] = {
            "networks_per_runner": 1,
            "reserve_subnets": 1,
            "default_address_pools": [{"base": "198.51.100.0/24", "size": 28}],
        }
        current["controllers"]["new-ci-02"] = controller
        validation = Validation()

        validate_transition(previous, current, {}, validation, {})

        self.assertTrue(any(
            "new-ci-02.docker_network_policy" in error and "new controller" in error
            for error in validation.errors
        ), validation.errors)

    def test_initializer_omits_optional_capabilities_without_engine_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "fleet.json"
            config = initialize_sample(output)
            self.assertEqual(output.stat().st_mode & 0o777, 0o644)
            subprocess.run(
                [
                    str(ROOT / "scripts" / "validate.sh"),
                    "--strict",
                    "--skip-path-scan",
                    "--config", str(output),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
            )
        controller = first_controller(config)
        self.assertNotIn("status_reporting", controller)
        self.assertNotIn("endpoint_ui", controller)
        self.assertNotIn("docker_network_policy", controller)
        self.assertNotIn("docker_storage_retention", controller)
        self.assertEqual(errors_for(config), [])

    def test_initializer_bridge_fragment_keeps_optional_policy_out_of_base_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "fleet.json"
            base = Path(directory) / "base.json"
            command = [
                sys.executable, str(ROOT / "scripts" / "init.py"), *IMAGE_ARGS,
                "--organization", "sample-org", "--project", "sample-app",
                "--engine-ref", "1" * 40,
            ]
            subprocess.run([*command, "--output", str(base)], check=True, stdout=subprocess.DEVNULL)
            result = subprocess.run(
                [*command, "--output", str(output), "--default-bridge-cidr", "203.0.113.1/24"],
                check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertEqual(output.read_bytes(), base.read_bytes())
            self.assertIn("Review-only docker_network_policy fragment, not added to fleet.json", result.stdout)
            self.assertIn("stage per-controller engine capability evidence before manual insertion", result.stdout)
            fragment = json.loads(result.stdout[result.stdout.index("{\n"):])
            self.assertEqual(fragment["docker_network_policy"]["default_bridge_cidr"], "203.0.113.1/24")
            validation = Validation()
            validate_docker_network_policy(fragment["docker_network_policy"], "docker_network_policy", 1, validation)
            self.assertEqual(validation.errors, [])
            self.assertEqual(errors_for(json.loads(output.read_text()), strict=True), [])
            self.assertFalse(any(key in first_controller(json.loads(output.read_text())) for key in (
                "docker_network_policy", "status_reporting", "docker_storage_retention",
            )))
            for bridge in ("invalid", "198.51.100.1/24", "203.0.113.0/24", "203.0.113.1/30"):
                with self.subTest(bridge=bridge):
                    rejected = subprocess.run(
                        [*command, "--output", str(output), "--force", "--default-bridge-cidr", bridge],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                    )
                    self.assertNotEqual(rejected.returncode, 0)
                    self.assertEqual(output.read_bytes(), base.read_bytes())
                    self.assertNotIn("Review-only", rejected.stdout)
            absent = Path(directory) / "absent.json"
            rejected = subprocess.run(
                [*command, "--output", str(absent), "--default-bridge-cidr", "invalid"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(rejected.returncode, 0)
            self.assertFalse(absent.exists())

    def test_initializer_bridge_fragment_sizes_pool_and_limits_only_review_mode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "fleet.json"
            command = [
                sys.executable, str(ROOT / "scripts" / "init.py"), *IMAGE_ARGS,
                "--organization", "sample-org", "--project", "sample-app",
                "--engine-ref", "1" * 40, "--output", str(output), "--force",
            ]
            for maximum, expected_size in ((14, 28), (15, 29), (30, 29)):
                with self.subTest(maximum=maximum):
                    result = subprocess.run(
                        [*command, "--capacity-budget", str(maximum), "--max-runners", str(maximum),
                         "--default-bridge-cidr", "203.0.113.1/24"],
                        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                    )
                    policy = json.loads(result.stdout[result.stdout.index("{\n"):])["docker_network_policy"]
                    self.assertEqual(policy["default_address_pools"][0]["size"], expected_size)
                    validation = Validation()
                    validate_docker_network_policy(policy, "docker_network_policy", maximum, validation)
                    self.assertEqual(validation.errors, [])
            previous = output.read_bytes()
            too_large = [*command, "--capacity-budget", "31", "--max-runners", "31"]
            with_bridge = [*too_large, "--default-bridge-cidr", "203.0.113.1/24"]
            rejected = subprocess.run(with_bridge, capture_output=True, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("at most 30 runners", rejected.stderr)
            self.assertIn("larger Docker network policies require manual review", rejected.stderr)
            self.assertEqual(output.read_bytes(), previous)
            output.unlink()
            rejected = subprocess.run(with_bridge, capture_output=True, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertFalse(output.exists())
            subprocess.run(too_large, check=True, stdout=subprocess.DEVNULL)
            controller = first_controller(json.loads(output.read_text()))
            self.assertEqual(controller["max_runners"], 31)
            self.assertNotIn("docker_network_policy", controller)

    def test_initializer_rejects_strict_placeholders_without_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "fleet.json"
            command = [sys.executable, str(ROOT / "scripts/init.py"), *IMAGE_ARGS,
                       "--project", "sample-app", "--engine-ref", "2" * 40, "--output", str(output)]
            for options, error in (
                (["--organization", "example-org"], "$.organization.slug: replace the example organization"),
                (["--organization", "sample-org", "--repository", "example-org/example-app"],
                 "$.projects.sample-app.repository: replace the example repository"),
                (["--organization", "sample-org", "--registry", "ghcr.io"],
                 "$.organization.registry: must be a registry namespace"),
            ):
                with self.subTest(options=options):
                    result = subprocess.run([*command, *options], capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(error, result.stderr)
                    self.assertFalse(output.exists())

    def test_old_engine_examples_omit_optional_capabilities(self) -> None:
        upstream = is_upstream_repository(ROOT)
        for path in (ROOT / "fleet.json", ROOT / "examples" / "multi-host" / "fleet.json"):
            with self.subTest(path=path):
                config = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(config["schema_version"], 3)
                for controller in config["controllers"].values():
                    if upstream:
                        self.assertNotIn("docker_network_policy", controller)
                        self.assertNotIn("status_reporting", controller)
                        self.assertNotIn("docker_storage_retention", controller)
                        self.assertNotIn("endpoint_ui", controller)
                        self.assertEqual(
                            controller["engine_ref"],
                            "840fb9be8a1c69404a5eebcf17855eff13c6c928",
                        )
                self.assertEqual(errors_for(config), [])

    def test_compatibility_record_names_exact_core_and_staged_template_contract(self) -> None:
        compatibility = json.loads((ROOT / "template-compatibility.json").read_text(encoding="utf-8"))
        self.assertEqual(set(compatibility), {
            "schema_version",
            "reviewed_core",
            "documentation_pins",
            "template_contract",
            "optional_capabilities",
            "standalone_safety_deltas",
            "example_engine",
            "template_release",
            "deployment_policy_boundary",
        })
        self.assertEqual(
            compatibility["reviewed_core"],
            {
                "repository": "RandomDevelopment/ci-fleet",
                "commit": "840fb9be8a1c69404a5eebcf17855eff13c6c928",
                "embedded_template_path": "templates/config-repository",
            },
        )
        self.assertEqual(compatibility["template_contract"]["fleet_schema_version"], 3)
        self.assertEqual(compatibility["template_contract"]["validator"], "scripts/validate.py")
        self.assertEqual(compatibility["template_contract"]["initializer"], "scripts/init.py")
        self.assertEqual(compatibility["template_contract"]["managed_image_identity"], "runtime-source-capability")
        self.assertEqual(
            set(compatibility["optional_capabilities"]),
            {"status_reporting", "docker_network_policy", "docker_default_bridge_cidr", "docker_storage_retention", "endpoint_ui"},
        )
        self.assertTrue(all(
            value["support"] == "optional-staged"
            for name, value in compatibility["optional_capabilities"].items()
            if name != "docker_storage_retention"
        ))
        self.assertEqual(compatibility["optional_capabilities"]["docker_default_bridge_cidr"]["evidence_key"], "docker_default_bridge_cidr_config")
        self.assertEqual(compatibility["optional_capabilities"]["docker_storage_retention"], {
            "support": "optional-engine-gated", "engine_capability": "docker_storage_retention",
        })
        self.assertEqual(compatibility["optional_capabilities"]["endpoint_ui"], {
            "support": "optional-staged", "evidence_key": "endpoint_observation_ui",
            "reviewed_core": "378cc8292a8203f92c89b6d079a251489907e0d5",
        })
        self.assertEqual(compatibility["standalone_safety_deltas"], [
            {
                "path": "scripts/validate.py",
                "reviewed_core_gap": "malformed referenced host groups and non-string enum values can crash validation",
                "standalone_enforcement": "type-check referenced host groups and enum values and return accumulated validation errors"
            },
            {
                "path": "scripts/init.py",
                "reviewed_core_gap": "initializer emits Docker network policy before per-controller engine evidence",
                "standalone_enforcement": "initializer omits optional fields; explicit bridge input emits a review-only policy fragment"
            },
            {
                "path": "fleet.schema.json",
                "reviewed_core_gap": "storage retention is permitted on disabled controllers",
                "standalone_enforcement": "restrict storage retention declarations to active or drained controllers"
            },
            {
                "path": "scripts/validate.py",
                "reviewed_core_gap": "non-strict network-only CLI validation can omit current capability checks",
                "standalone_enforcement": "require matching current network and bridge evidence in every CLI validation mode"
            },
            {
                "path": "scripts/validate.py",
                "reviewed_core_gap": "non-strict fictional managed-image pin updates require host target-evidence promotion",
                "standalone_enforcement": "enforce managed-image target promotion for strict adopters; retain reporting/network predecessor checks in both modes"
            },
            {
                "path": "scripts/validate.py",
                "reviewed_core_gap": "the baseline rejects worker observer policy and capability evidence",
                "standalone_enforcement": "accept boolean observer evidence independently of activation and require prior and current matching evidence for opt-in"
            },
            {
                "path": "scripts/validate.py",
                "reviewed_core_gap": "production checks depend on host class alone and pool admission checks omit routing and case conflicts",
                "standalone_enforcement": "match named environment classes, require manual production approval, isolate pool labels and reject default groups and case-only repository duplicates"
            },
            {
                "path": "scripts/validate.py",
                "reviewed_core_gap": "malformed inventory lists can crash validation and numeric schema versions can pass with the wrong JSON type",
                "standalone_enforcement": "check element types before membership and uniqueness and require integer schema versions"
            }
        ])
        self.assertEqual(compatibility["example_engine"]["commit"], "840fb9be8a1c69404a5eebcf17855eff13c6c928")
        self.assertEqual(compatibility["example_engine"]["pin_status"], "updated-for-portable-managed-images")
        self.assertEqual(compatibility["template_release"]["state"], "prepared-not-published")

    def test_exact_core_drift_check_is_pinned_and_runnable(self) -> None:
        if not is_upstream_repository(ROOT):
            self.skipTest("ordinary-CI drift probe is upstream-only; CI separately verifies the deployer")
        checker = ROOT / "scripts" / "test_core_compatibility.py"
        text = checker.read_text(encoding="utf-8")
        self.assertIn("840fb9be8a1c69404a5eebcf17855eff13c6c928", text)
        core, deployer = self.compatibility_roots()
        result = subprocess.run(
            [sys.executable, str(checker), "--core-root", str(core), "--deployer-core-root", str(deployer)],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        if CANDIDATE_ROOT != ROOT:
            # The trusted checker above remains authoritative for these inputs.
            result = subprocess.run(
                [sys.executable, "-I", str(CANDIDATE_ROOT / "scripts/test_core_compatibility.py"),
                 "--standalone-root", str(ROOT), "--core-root", str(core), "--deployer-core-root", str(deployer)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("OK: standalone contract matches embedded template", result.stdout)

    def test_exact_core_drift_check_rejects_required_tree_and_allowlisted_hash_drift(self) -> None:
        if not is_upstream_repository(ROOT):
            self.skipTest("exact core compatibility is upstream-only")
        with tempfile.TemporaryDirectory() as directory:
            standalone = Path(directory) / "standalone"
            shutil.copytree(ROOT, standalone, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))
            (standalone / "AGENTS.md").unlink()
            (standalone / "scripts/validate.py").unlink()
            (standalone / "examples/multi-host/fleet.json").write_text("{")
            (standalone / "fleet.json").unlink()
            (standalone / "fleet.json").mkdir()
            with (standalone / "scripts" / "init.py").open("a", encoding="utf-8") as initializer:
                initializer.write("\n# drift\n")
            core, deployer = self.compatibility_roots()
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "test_core_compatibility.py"), "--standalone-root", str(standalone),
                 "--core-root", str(core), "--deployer-core-root", str(deployer)],
                capture_output=True, text=True,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tree membership", result.stderr)
        self.assertIn("scripts/init.py: differs", result.stderr)
        self.assertIn("standalone sha256=", result.stderr)
        for relative in ("scripts/validate.py", "examples/multi-host/fleet.json", "fleet.json"):
            self.assertIn(f"ERROR: {relative}: cannot compare inputs", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_exact_core_drift_check_rejects_corrupt_allowlisted_core_bytes(self) -> None:
        if not is_upstream_repository(ROOT):
            self.skipTest("exact core compatibility is upstream-only")
        with tempfile.TemporaryDirectory() as directory:
            core = Path(directory) / "core"
            reviewed_core, deployer = self.compatibility_roots()
            shutil.copytree(reviewed_core, core)
            with (core / "scripts" / "validate.py").open("ab") as validator:
                validator.write(b"\n# corrupt core bytes\n")
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "test_core_compatibility.py"), "--core-root", str(core),
                 "--deployer-core-root", str(deployer)],
                capture_output=True, text=True,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("scripts/validate.py: reviewed core bytes differ", result.stderr)
        self.assertIn("core sha256=", result.stderr)

    def test_local_validation_includes_release_checks_and_documented_artifacts(self) -> None:
        workflow_path = ROOT / ".github" / "workflows" / "validate.yml"
        workflow = workflow_path.read_text(encoding="utf-8") if workflow_path.exists() else ""
        entrypoint = (ROOT / "scripts" / "local_validate.py").read_text(encoding="utf-8")
        configuration = (ROOT / "scripts" / "validate-local-configuration.sh").read_text(encoding="utf-8")
        if workflow:
            self.assertIn('python3 -I "$GITHUB_WORKSPACE/.ci-fleet-suite/scripts/local_validate.py"', workflow)
        for suite in ("test_core_compatibility.py", "test_release_update"):
            self.assertIn(suite, entrypoint)
        self.assertIn('python3 -I "$validator" --strict', configuration)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        updating = (ROOT / "docs" / "UPDATING.md").read_text(encoding="utf-8")
        for artifact in (
            "template-compatibility.json",
            "engine-rollout-evidence.json",
            "next-engine-rollout-evidence.json",
            "docs/RELEASE.md",
        ):
            self.assertIn(artifact, readme)
        self.assertIn("new higher tag", updating)
        self.assertIn("scripts/migrate-v<old>-to-v<new>.py", updating)

    def test_documented_artifact_check_is_path_aware(self) -> None:
        self.assertEqual(documented_artifact_errors(ROOT), [])
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory) / "standalone"
            shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))
            with (copy / "README.md").open("a", encoding="utf-8") as readme:
                readme.write("\nRun `python3 scripts/missing-required.py`.\n"
                             "[Missing](docs/missing.md) [Bad section](docs/UPDATING.md#gone)\n")
            self.assertEqual(
                documented_artifact_errors(copy),
                ["README.md: broken link: docs/UPDATING.md#gone",
                 "README.md: broken link: docs/missing.md",
                 "README.md: documented path does not exist: scripts/missing-required.py"],
            )

    def test_engine_doc_links_use_reviewed_pins(self) -> None:
        self.assertEqual(superseded_engine_doc_links(ROOT), [])
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "standalone"
            shutil.copytree(ROOT, fixture, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))
            with (fixture / "README.md").open("a", encoding="utf-8") as readme:
                readme.write("[Unpinned](https://github.com/RandomDevelopment/ci-fleet/tree/main)\n")
                readme.write("\n[Capacity telemetry](https://github.com/RandomDevelopment/ci-fleet/blob/"
                             "09cfc64044dfc72e6edb9269090286b4a20fd0a3/docs/CAPACITY-TELEMETRY.md)\n")
            self.assertEqual(
                superseded_engine_doc_links(fixture),
                ["README.md: ci-fleet / is linked at main…; "
                 "use 840fb9be… from template-compatibility.json reviewed_core.commit",
                 "README.md: ci-fleet docs/CAPACITY-TELEMETRY.md is linked at 09cfc640…; "
                 "use 840fb9be… from template-compatibility.json reviewed_core.commit"],
            )

    def test_local_validation_uses_base_fleet_and_rollout_evidence(self) -> None:
        configuration = (ROOT / "scripts" / "validate-local-configuration.sh").read_text(encoding="utf-8")
        for required in (
            'BASE_SHA=${CI_FLEET_VALIDATION_BASE:',
            'git cat-file blob "$BASE_SHA:fleet.json" >"$temporary_directory/previous-fleet.json"',
            '--previous-config "$temporary_directory/previous-fleet.json"',
            'git show "$BASE_SHA:engine-rollout-evidence.json"',
            '--previous-rollout-evidence "$temporary_directory/previous-rollout-evidence.json"',
            'args+=(--next-engine-rollout-evidence "$PWD/next-engine-rollout-evidence.json")',
            'git show "$BASE_SHA:next-engine-rollout-evidence.json"',
            '--previous-next-engine-rollout-evidence "$temporary_directory/previous-next-engine-rollout-evidence.json"',
        ):
            self.assertIn(required, configuration)

    def test_local_validation_rejects_first_state_optional_capabilities(self) -> None:
        current = reference_config()
        controller_name = next(iter(current["controllers"]))
        controller = first_controller(current)
        controller["engine_ref"] = "2" * 40
        controller["status_reporting"] = {
            "enabled": True,
            "config_file": "/etc/ci-fleet/monitoring.env",
        }
        controller["docker_network_policy"] = {
            "networks_per_runner": 1,
            "reserve_subnets": 1,
            "default_address_pools": [{"base": "198.51.100.0/24", "size": 28}],
        }
        evidence = {controller_name: {
            "engine_ref": "2" * 40, "status_reporting_config": True,
            "required_status_reporting": True, "docker_network_policy_config": True,
        }}
        result = self.rollout_cli({"controllers": {}}, current, current_active=evidence, strict=False)
        self.assertNotEqual(result.returncode, 0)
        for field in ("status_reporting", "docker_network_policy"):
            self.assertIn(f"$.controllers.{controller_name}.{field}: must be omitted from a new controller", result.stderr)
        configuration = (ROOT / "scripts" / "validate-local-configuration.sh").read_text(encoding="utf-8")
        self.assertIn("printf '{\"controllers\":{}}\\n'", configuration)
        self.assertIn('args+=(--previous-config "$temporary_directory/previous-fleet.json")', configuration)
        self.assertIn('python3 -I "$validator" "${args[@]}"', configuration)

    def test_local_validation_passes_strict_operational_fixture_and_rejects_rfc_5737_fixture(self) -> None:
        configuration = (ROOT / "scripts" / "validate-local-configuration.sh").read_text(encoding="utf-8")
        self.assertIn('python3 -I "$validator" --strict --skip-path-scan --config "$temporary_directory/fleet.json"', configuration)
        self.assertIn('"base": "198.51.100.0/24"', configuration)
        self.assertIn("grep -F 'reviewed operational Docker pool CIDR'", configuration)
        self.assertNotIn("documentation configuration unexpectedly passed strict validation", configuration)

    def test_documented_first_install_generates_strict_configuration(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        command = readme.split("```bash\n", 1)[1].split("```", 1)[0].replace("\\\n", " ")
        args = shlex.split(command)
        self.assertEqual(args[0], "./scripts/init.sh")
        values = {"sha256:REVIEWED_CONTROLLER_SCALAR": IMAGE_ARGS[3],
                  "sha256:REVIEWED_RUNNER_SCALAR": IMAGE_ARGS[5]}
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "fleet.json"
            subprocess.run([str(ROOT / args[0]), *(values.get(arg, arg) for arg in args[1:]),
                            "--output", str(output)], check=True, stdout=subprocess.DEVNULL)
            config = json.loads(output.read_text())
        self.assertEqual(errors_for(config, strict=True), [])
        record = json.loads((ROOT / "template-compatibility.json").read_text())
        self.assertEqual(first_controller(config)["engine_ref"], record["reviewed_core"]["commit"])

    def test_workflows_pin_external_actions_and_reusable_workflows(self) -> None:
        key = r"""(?:uses|"uses"|'uses')\s*:\s*"""
        block = re.compile(r"^\s*(?:-\s*)?" + key + r"(.*?)(?:\s+#.*)?$")
        # Skip quoted values and comments while looking for keys in flow mappings.
        quoted = r"""(?:^|[\s:,{\[])(?:"(?:[^"\\]|\\.)*"|'(?:[^']|'')*')"""
        flow = re.compile(r"[{,]\s*" + key + r"([^,}]*)|" + quoted + r"|(?<!\S)#.*")
        for path in (CANDIDATE_ROOT / ".github/workflows").glob("*.y*ml"):
            for number, line in enumerate(path.read_text().splitlines(), 1):
                step = block.match(line)
                refs = [step[1]] if step else [m[1] for m in flow.finditer(line) if m[1] is not None]
                for value in refs:
                    ref = value.strip().strip("\"'")
                    if not ref.startswith("./"):
                        self.assertRegex(ref, r"^[^\s@]+@(?!0{40}$)[0-9a-f]{40}$", f"{path.name}:{number}")

    def test_extra_candidate_workflow_rejects_unpinned_actions(self):
        with tempfile.TemporaryDirectory() as directory, patch(__name__ + ".CANDIDATE_ROOT", Path(directory)):
            extra = Path(directory) / ".github/workflows/extra.yml"
            extra.parent.mkdir(parents=True)
            for step in ("- uses: fictional/action@main", "- {uses: fictional/action@main}",
                         '- {name: "Build #1", uses: fictional/action@main}',
                         "- {name: Don't skip checkout, uses: 'fictional/action@main'}",
                         "- {name: example, 'uses': 'fictional/action@main'}"):
                with self.subTest(step=step):
                    extra.write_text(step + "\n")
                    with self.assertRaisesRegex(AssertionError, "extra.yml:1"):
                        self.test_workflows_pin_external_actions_and_reusable_workflows()
                    extra.write_text(step.replace("@main", "@" + "a" * 40) + "\n")
                    self.test_workflows_pin_external_actions_and_reusable_workflows()
            extra.write_text('# - {uses: fictional/action@main}\n- run: echo "{uses: fictional/action@main}"\n')
            self.test_workflows_pin_external_actions_and_reusable_workflows()

    def test_schema_version_two_is_rejected(self) -> None:
        config = reference_config()
        config["schema_version"] = 2
        self.assert_rejected(config, "must equal 3")

    def test_public_repository_access_is_rejected(self) -> None:
        config = reference_config()
        config["runner_pools"]["trusted-ci"]["public_repositories"] = True
        self.assert_rejected(config, "trusted private repositories")

    def test_pool_admission_requires_distinct_labels_and_repositories(self):
        config = reference_config()
        pool = config["runner_pools"]["trusted-ci"]
        other = copy.deepcopy(pool)
        other["runner_group"] = "other-ci"
        config["runner_pools"]["other-ci"] = other
        self.assert_rejected(config, "must be unique across pools")
        other["routing_labels"] = ["other-ci"]
        self.assertEqual(errors_for(config), [])
        other["runner_group"] = "default"
        self.assert_rejected(config, "non-default")
        other["runner_group"] = "other-ci"
        other["allowed_repositories"].append(other["allowed_repositories"][0].upper())
        self.assert_rejected(config, "must contain unique repositories")

    def test_named_environments_cannot_change_class_or_hide_production(self):
        config = reference_config()
        production = config["environments"]["production"]
        config["environments"]["release"] = dict(production, requires_approval=False)
        production.update(host_group=config["environments"]["development"]["host_group"],
                          automatic=True, requires_approval=False)
        self.assert_rejected(config, "production.host_group: must match the named environment class")
        self.assert_rejected(config, "production.automatic: production deployment must not be automatic")
        for name in ("release", "production"):
            self.assert_rejected(config, f"{name}.requires_approval: production deployment must require approval")

    def test_schema_versions_must_be_integers(self):
        config = reference_config()
        config["schema_version"] = 3.0
        self.assert_rejected(config, "$.schema_version")
        for version in (1.0, True):
            validation = Validation()
            validate_rollout_evidence({"schema_version": version, "status_reporting_engine_capabilities": {}}, validation)
            self.assertTrue(any("schema_version" in error for error in validation.errors))

    def test_malformed_inventory_values_report_the_field(self):
        config = reference_config()
        self.assertEqual(errors_for(config), [])
        pool = config["runner_pools"]["trusted-ci"]
        env = config["environments"]["production"]
        for section, field in ((pool, "routing_labels"), (pool, "allowed_repositories"),
                               (env, "required_secret_names"), (first_project(config), "deployments")):
            original = section[field]
            for bad in ([], {}, None, 1):
                with self.subTest(field=field, value=bad):
                    section[field] = [*original, bad]
                    self.assert_rejected(config, f"{field}[{len(original)}]")
            section[field] = [*original, original[0]]
            self.assert_rejected(config, f"{field}: must contain unique")
            section[field] = original
        env["host_group"] = []
        self.assert_rejected(config, "production.host_group:")
        config = reference_config()
        config["runner_pools"]["trusted-ci"] = []
        self.assert_rejected(config, "trusted-ci: must be an object")

    def test_malformed_inventory_lists_report_the_field_through_the_cli(self):
        # Issue #87: vary one list at a time through validate.py itself (not
        # just errors_for) and require the affected field without a traceback.
        previous, _, active, _ = self.pending_rollout()
        targets = (
            ("routing_labels", lambda c: c["runner_pools"]["trusted-ci"]),
            ("allowed_repositories", lambda c: c["runner_pools"]["trusted-ci"]),
            ("required_secret_names", lambda c: c["environments"]["production"]),
            ("deployments", first_project),
        )
        for field, section_of in targets:
            original = section_of(previous)[field]
            cases = (
                ("empty_list_entry", [*original, []], f"{field}[{len(original)}]"),
                ("object_entry", [*original, {}], f"{field}[{len(original)}]"),
                ("null_entry", [*original, None], f"{field}[{len(original)}]"),
                ("int_entry", [*original, 1], f"{field}[{len(original)}]"),
                ("duplicate_entry", [*original, original[0]], f"{field}: must contain unique"),
                ("duplicate_objects", [{}, {}], f"{field}: must contain unique"),
                ("duplicate_lists", [[], []], f"{field}: must contain unique"),
            )
            for label, mutated, expected in cases:
                with self.subTest(field=field, case=label):
                    current = copy.deepcopy(previous)
                    section_of(current)[field] = mutated
                    result = self.rollout_cli(previous, current, active, active, strict=False)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertIn(expected, result.stderr)

    def test_non_string_project_repository_reports_only_format_error(self):
        config = reference_config()
        first_project(config)["repository"] = {"owner": "example-org"}
        errors = errors_for(config)
        self.assertTrue(any(".repository: must be owner/repository" in e for e in errors), errors)
        self.assertFalse(any("explicitly allowed by its CI pool" in e for e in errors), errors)

    def test_duplicate_runner_group_is_rejected(self) -> None:
        config = reference_config()
        duplicate = copy.deepcopy(config["runner_pools"]["trusted-ci"])
        duplicate["routing_labels"] = ["other-ci"]
        config["runner_pools"]["other-ci"] = duplicate
        self.assert_rejected(config, "runner_group: must be unique")

    def test_capacity_overcommit_is_rejected(self) -> None:
        config = reference_config()
        overcommit = config["runner_pools"]["trusted-ci"]["capacity_budget"] + 1
        first_controller(config)["max_runners"] = overcommit
        self.assert_rejected(config, f"must cover {overcommit} runners")

    def test_drained_capacity_remains_reserved(self) -> None:
        config = reference_config()
        overcommit = config["runner_pools"]["trusted-ci"]["capacity_budget"] + 1
        first_controller(config)["state"] = "drained"
        first_controller(config)["max_runners"] = overcommit
        self.assert_rejected(config, f"must cover {overcommit} runners")

    def test_disabled_capacity_is_not_reserved(self) -> None:
        config = reference_config()
        first_controller(config)["state"] = "disabled"
        first_controller(config)["max_runners"] = 100
        self.assertEqual(errors_for(config), [])

    def test_duplicate_scale_set_is_rejected(self) -> None:
        config = reference_config()
        duplicate = copy.deepcopy(first_controller(config))
        duplicate["location"] = "example-site-b"
        config["controllers"]["example-ci-02"] = duplicate
        config["runner_pools"]["trusted-ci"]["capacity_budget"] = 2
        self.assert_rejected(config, "scale_set_name: must be unique")

    def test_scale_set_must_include_controller_id(self) -> None:
        config = reference_config()
        first_controller(config)["scale_set_name"] = "other-scale"
        self.assert_rejected(config, "must include the controller ID")

    def test_routing_label_must_not_equal_scale_set(self) -> None:
        config = reference_config()
        config["runner_pools"]["trusted-ci"]["routing_labels"] = [first_controller(config)["scale_set_name"]]
        self.assert_rejected(config, "must not equal a controller scale-set name")

    def test_controller_pool_must_exist(self) -> None:
        config = reference_config()
        first_controller(config)["pool"] = "missing"
        self.assert_rejected(config, "must reference a declared runner pool")

    def test_controller_pool_must_be_a_string(self) -> None:
        config = reference_config()
        first_controller(config)["pool"] = ["trusted-ci"]
        self.assert_rejected(config, "must reference a declared runner pool")

    def test_delivery_engine_repository_is_fixed_in_schema_and_semantics(self) -> None:
        self.assert_delivery_engine_contract("RandomDevelopment/ci-fleet", True)

    def test_delivery_engine_rejects_another_repository(self) -> None:
        self.assert_delivery_engine_contract("attacker/engine", False)

    def test_delivery_engine_rejects_url_form(self) -> None:
        self.assert_delivery_engine_contract("https://github.com/RandomDevelopment/ci-fleet", False)

    def test_delivery_engine_rejects_credential_form(self) -> None:
        self.assert_delivery_engine_contract("user:password@RandomDevelopment/ci-fleet", False)

    def test_controller_address_is_rejected(self) -> None:
        config = reference_config()
        first_controller(config)["ip_address"] = "192.0.2.10"
        self.assert_rejected(config, "host-local infrastructure details are forbidden")

    def test_full_lowercase_engine_ref_passes_schema_and_semantics(self) -> None:
        self.assert_engine_ref_contract("1" * 40, True)

    def test_uppercase_engine_ref_fails_schema_and_semantics(self) -> None:
        self.assert_engine_ref_contract("A" * 40, False)

    def test_short_engine_ref_fails_schema_and_semantics(self) -> None:
        self.assert_engine_ref_contract("1" * 39, False)

    def test_malformed_engine_ref_fails_schema_and_semantics(self) -> None:
        self.assert_engine_ref_contract("g" * 40, False)

    def test_zero_engine_ref_fails_schema_and_semantics(self) -> None:
        self.assert_engine_ref_contract("0" * 40, False)

    def test_active_controller_minimum_must_be_zero(self) -> None:
        config = reference_config()
        first_controller(config)["min_runners"] = 1
        self.assert_rejected(config, "managed prewarmed runners are not supported")

    def test_drained_controller_minimum_must_be_zero(self) -> None:
        config = reference_config()
        first_controller(config)["state"] = "drained"
        first_controller(config)["min_runners"] = 1
        self.assert_rejected(config, "managed prewarmed runners are not supported")

    def test_application_capacity_control_is_rejected(self) -> None:
        config = reference_config()
        first_project(config)["ci_contract"]["max_parallel"] = 1
        self.assert_rejected(config, "unknown keys: max_parallel")

    def test_pool_must_submit_all_independent_jobs(self) -> None:
        config = reference_config()
        config["runner_pools"]["trusted-ci"]["job_submission_policy"] = "max-parallel"
        self.assert_rejected(config, "leave capacity control to infrastructure")

    def test_automatic_production_is_rejected(self) -> None:
        config = reference_config()
        config["environments"]["production"]["automatic"] = True
        self.assert_rejected(config, "production deployment must not be automatic")

    def test_unapproved_production_is_rejected(self) -> None:
        config = reference_config()
        config["environments"]["production"]["requires_approval"] = False
        self.assert_rejected(config, "production deployment must require approval")

    def test_repository_must_be_in_pool_allowlist(self) -> None:
        config = reference_config()
        config["runner_pools"]["trusted-ci"]["allowed_repositories"] = ["example-org/other-app"]
        self.assert_rejected(config, "explicitly allowed by its CI pool")

    def test_embedded_credential_url_is_rejected(self) -> None:
        config = reference_config()
        config["organization"]["database_url"] = "post" + "gres://user:***@db.example.invalid/app"
        self.assert_rejected(config, "probable secret material")

    def test_secret_value_key_is_rejected(self) -> None:
        config = reference_config()
        config["environments"]["development"]["token"] = "not-a-real-token"
        self.assert_rejected(config, "secret values are forbidden")

    def test_forbidden_paths_match_embedded_template(self) -> None:
        # The ordinary compatibility pin predates the keystore rule in ci-fleet #219.
        commit = "16880ad08ee0c62512101e4e9ee08b4e1de40a86"
        url = f"https://raw.githubusercontent.com/RandomDevelopment/ci-fleet/{commit}/templates/config-repository"
        for script in ("scripts/scan_committed_secrets.py", "scripts/validate.py"):
            try:
                with urllib.request.urlopen(f"{url}/{script}", timeout=30) as response:
                    embedded = response.read()
            except (OSError, http.client.HTTPException) as error:
                reason = f"Cannot fetch ci-fleet {commit} {script} for forbidden path comparison: {error}"
                print(f"Skipping comparison. {reason}", file=sys.stderr)
                self.skipTest(reason)
            standalone = (ROOT / script).read_bytes()
            for name in (b"FORBIDDEN_FILENAMES", b"FORBIDDEN_DIRECTORIES"):
                assignment = re.compile(rb"^" + name + rb" = .+$", re.MULTILINE)
                expected = assignment.findall(embedded)
                self.assertEqual(len(expected), 1, script)
                self.assertEqual(assignment.findall(standalone), expected, script)

    def test_gitignore_covers_secret_bearing_paths(self) -> None:
        previously_ignored = [
            ".env", ".env.local", "id.key", "cert.pem", "store.p12", "store.pfx", "app.keystore",
            "credentials/token", "secrets/token", "private/token",
        ]
        previously_exposed = [
            ".ENV", ".env.example", "nested/.EnV.LoCaL", "host.env", "HOST.ENV", "ci-fleet.env",
            "CI-FLEET.ENV", "nested/host.env", "nested/ci-fleet.env", "nested/HoSt.EnV",
            "nested/Ci-FlEeT.eNv", "id.KEY", "id.kEy", "cert.PEM", "cert.PeM", "store.P12",
            "store.PFX", "store.pFx", "nested/app.KEYSTORE", "app.KeYsToRe",
            "Credentials/token", "nested/SeCrEtS/token", "PrIvAtE/token",
        ]
        allowed = ["README.md", "fleet.json", "scripts/validate.py", "host.env.example",
                   "app.keystore.txt", "docs/private.md", "secrets-guide/token"]
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(["git", "init", "-q", "--template=", directory], check=True)
            ignore = Path(directory) / ".gitignore"
            paths = previously_ignored + previously_exposed
            command = ["git", "-C", directory, "-c", "core.ignoreCase=false", "-c", "core.excludesFile=/dev/null",
                       "check-ignore", "--", *paths, *allowed]
            ignore.write_text(
                ".env\n.env.*\n!.env.example\n*.key\n*.pem\n*.p12\n*.pfx\n*.keystore\n"
                "credentials/\nsecrets/\nprivate/\n",
                encoding="utf-8",
            )
            self.assertCountEqual(subprocess.check_output(command, text=True).splitlines(), previously_ignored)
            # The runner copies the suite's .gitignore into ROOT. Adopters own their ignore rules.
            if CANDIDATE_ROOT == ROOT or is_upstream_repository(ROOT):
                shutil.copyfile(CANDIDATE_ROOT / ".gitignore", ignore)
                self.assertCountEqual(subprocess.check_output(command, text=True).splitlines(), paths)

    def test_public_template_does_not_track_ignored_files(self):
        if is_upstream_repository(ROOT):
            ignored = subprocess.check_output([
                "git", "-C", str(CANDIDATE_ROOT), "ls-files", "--cached", "--ignored",
                "--exclude-per-directory=.gitignore",
            ], text=True)
            self.assertEqual(ignored, "", f"Tracked files ignored by the template:\n{ignored}")

    def test_secret_bearing_tree_paths_are_rejected(self) -> None:
        validation = Validation()
        with tempfile.TemporaryDirectory() as directory:
            path_list = Path(directory) / "paths"
            path_list.write_bytes(
                b"host.env\0ci-fleet.env\0nested/host.env\0nested/ci-fleet.env\0"
                b"nested/app.KEYSTORE\0app.keystore.txt\0app.keystore\n\0"
            )
            scan_tree_path_list(path_list, validation)
        self.assertEqual(len(validation.errors), 5, validation.errors)
        self.assertIn("nested/app.KEYSTORE", "\n".join(validation.errors))
        self.assertTrue(all("secret-bearing files are forbidden" in error for error in validation.errors), validation.errors)

    def test_local_validation_scans_committed_file_contents(self) -> None:
        self.assertTrue(SCANNER.is_file())
        entrypoint = (ROOT / "scripts" / "local_validate.py").read_text(encoding="utf-8")
        self.assertIn("scan_committed_secrets.py", entrypoint)
        self.assertIn('"--commit"', entrypoint)
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            subprocess.run(["git", "init", "-q", str(repository)], check=True)
            for relative in ("scripts/scan_committed_secrets.py", "scripts/validate.sh"):
                path = repository / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("ghp_" + "x" * 20 + "\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
            for path in (repository / "scripts").iterdir():
                path.write_text("clean\n")
            result = scan_repository(repository)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("scripts/scan_committed_secrets.py:1", result.stderr)
        self.assertIn("scripts/validate.sh:1", result.stderr)

    def traced_git(self, repository: Path) -> dict:
        # The scanner discards inherited Git settings. Trace inside the Git process.
        wrapper = repository / "git"
        wrapper.write_text("""#!/bin/sh
export GIT_TRACE="$0.trace"
case "$*" in
    *" cat-file --batch") tee -a "$0.requests" | "$REAL_GIT" "$@" ;;
    *) exec "$REAL_GIT" "$@" ;;
esac
""")
        wrapper.chmod(0o755)
        return {**os.environ, "PATH": str(repository) + os.pathsep + os.environ["PATH"],
                "REAL_GIT": shutil.which("git"), "GIT_INDEX_FILE": str(repository / "ignored-index")}

    def test_scanner_batches_blob_reads_without_losing_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            subprocess.run(["git", "init", "-q", str(repository)], check=True)
            names = ["first", "second", "tab\tand\nnewline"]
            for name in names:
                (repository / name).write_bytes(b"binary\x00\n" + b"ghp_" + b"x" * 20)
            subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
            for name in names:
                (repository / name).unlink()
            trace = repository / "git.trace"
            result = scan_repository(repository, env=self.traced_git(repository))
            self.assertEqual(result.returncode, 1, result.stderr)
            for name in names:
                self.assertIn(f"{name}:2", result.stderr)
            commands = trace.read_text()
            self.assertEqual(commands.count("git cat-file"), 1)
            self.assertIn("git cat-file --batch", commands)
            self.assertEqual(len((repository / "git.requests").read_text().splitlines()), 1)
            subprocess.run(["git", "-C", str(repository), "update-index", "--add", "--cacheinfo",
                            "100644", "f" * 40, "missing"], check=True)
            result = scan_repository(repository)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("missing or invalid Git blob", result.stderr)

    def test_scanner_rejects_unmerged_entries(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            git = ["git", "-C", directory]
            subprocess.run([*git, "init", "-q"], check=True)
            oid = subprocess.check_output([*git, "hash-object", "-w", "--stdin"], input=b"clean").strip()
            subprocess.run([*git, "update-index", "--index-info"], check=True,
                           input=b"100644 " + oid + b" 2\tconflict\n")
            result = scan_repository(Path(directory))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("cannot scan unmerged entry", result.stderr)

    def test_scanner_uses_one_batch_for_the_entire_range(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            git = ["git", "-C", directory, "-c", "user.name=Policy Test", "-c", "user.email=policy@example.invalid"]
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "commit", "--allow-empty", "-qm", "base"], check=True)
            base = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
            target = "ghp_" + "x" * 20
            (repository / "link").symlink_to(target)
            subprocess.run([*git, "add", "."], check=True)
            subprocess.run([*git, "commit", "-qm", "add link"], check=True)
            first = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
            (repository / "copy.KEYSTORE").write_text(target, encoding="utf-8")
            (repository / "other\tfile\n").write_text("second blob\n" + target, encoding="utf-8")
            subprocess.run([*git, "add", "."], check=True)
            subprocess.run([*git, "commit", "-qm", "reuse blob"], check=True)
            head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
            trace = repository / "git.trace"
            result = scan_repository(repository, "--commit-range", f"{base}..{head}", env=self.traced_git(repository))
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn(f"{first}:link:1", result.stderr)
            self.assertIn(f"{head}:link:1", result.stderr)
            self.assertIn(f"{head}:copy.KEYSTORE:1", result.stderr)
            self.assertIn(f"{head}:copy.KEYSTORE: forbidden secret-bearing path", result.stderr)
            self.assertIn(f"{head}:other\tfile\n:2", result.stderr)
            commands = trace.read_text()
            self.assertEqual(commands.count("git cat-file"), 1)
            self.assertIn("git cat-file --batch", commands)
            blobs = subprocess.check_output([*git, "ls-tree", "--format=%(objectname)", head], text=True)
            self.assertCountEqual((repository / "git.requests").read_text().splitlines(), set(blobs.splitlines()))

    def test_committed_secret_scanner_reads_symlink_blobs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            subprocess.run(["git", "init", "-q", str(repository)], check=True)
            target = "ghp_" + "x" * 20
            (repository / target).write_text("clean\n", encoding="utf-8")
            (repository / "clean").write_text("clean\n")
            for name, staged, working in (("staged-link", target, "clean"), ("working-link", "clean", target)):
                link = repository / name
                link.symlink_to(staged)
                subprocess.run(["git", "-C", str(repository), "add", name], check=True)
                link.unlink()
                link.symlink_to(working)
            result = scan_repository(repository)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("staged-link:1", result.stderr)
        self.assertIn("working-link:1", result.stderr)

    def test_scanner_requires_commit_objects_and_complete_ranges(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory) / "full"
            scanner_base(repository)
            git = ["git", "-C", str(repository)]
            subprocess.run([*git, "commit", "--allow-empty", "-qm", "head"], check=True)
            subprocess.run([*git, "tag", "-a", "reviewed", "-m", "annotated"], check=True)
            head, tree, tag = subprocess.check_output(
                [*git, "rev-parse", "HEAD", "HEAD^{tree}", "refs/tags/reviewed"], text=True,
            ).splitlines()
            for option, value in (
                ("--commit", tree), ("--commit", tag), ("--commit-range", tree),
                ("--commit-range", f"{tag}..{head}"), ("--commit-range", f"{head}..{tree}"),
            ):
                with self.subTest(option=option, value=value):
                    result = scan_repository(repository, option, value)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("require commit objects", result.stderr)
            shallow = Path(directory) / "clone"
            subprocess.run(["git", "clone", "-q", "--depth=1", repository.as_uri(), str(shallow)], check=True)
            result = scan_repository(shallow, "--commit", head)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = scan_repository(shallow, "--commit-range", head)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("shallow", result.stderr)

    def test_committed_secret_scanner_reads_every_commit_in_range(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            base = scanner_base(repository)
            leak = repository / "temporary-leak.txt"
            leak.write_text("ghp_" + "x" * 20 + "\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "add leak"], check=True)
            leaked = subprocess.check_output(["git", "-C", str(repository), "rev-parse", "HEAD"], text=True).strip()
            renamed = repository / "renamed\tfile.txt"
            leak.rename(renamed)
            subprocess.run(["git", "-C", str(repository), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "rename leak"], check=True)
            renamed.unlink()
            subprocess.run(["git", "-C", str(repository), "add", "-u"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "remove leak"], check=True)
            head = subprocess.check_output(["git", "-C", str(repository), "rev-parse", "HEAD"], text=True).strip()
            for revision in (f"{base}..{head}", head, f"{head}..{leaked}", f"{leaked}..{leaked}"):
                with self.subTest(revision=revision):
                    result = scan_repository(repository, "--commit-range", revision)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("temporary-leak.txt:1", result.stderr)
                    if revision.endswith(head):
                        self.assertIn("renamed\tfile.txt:1", result.stderr)

    def test_committed_secret_scanner_rejects_historical_forbidden_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            base = scanner_base(repository)
            keystore = repository / "app.keystore"
            keystore.write_bytes(b"fixture")
            forbidden = repository / ".env"
            forbidden.write_text("MODE=test\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "add forbidden path"], check=True)
            forbidden.unlink()
            keystore.unlink()
            subprocess.run(["git", "-C", str(repository), "add", "-u"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "remove forbidden path"], check=True)
            head = subprocess.check_output(["git", "-C", str(repository), "rev-parse", "HEAD"], text=True).strip()
            result = scan_repository(repository, "--commit-range", f"{base}..{head}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(".env: forbidden secret-bearing path", result.stderr)
        self.assertIn("app.keystore: forbidden secret-bearing path", result.stderr)

    def test_committed_secret_scanner_reads_nested_repository_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            nested = repository / "config"
            nested.mkdir()
            subprocess.run(["git", "init", "-q", str(repository)], check=True)
            (nested / "fleet.json").write_text("ghp_" + "x" * 20 + "\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
            (nested / "fleet.json").write_text("clean\n")
            result = scan_repository(nested)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fleet.json:1", result.stderr)

    def test_committed_secret_scanner_reads_unstaged_tracked_edits(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            subprocess.run(["git", "init", "-q", str(repository)], check=True)
            tracked = repository / "fleet.json"
            tracked.write_text("clean\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
            tracked.write_text("ghp_" + "x" * 20 + "\n", encoding="utf-8")
            result = scan_repository(repository)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fleet.json:1", result.stderr)

    def test_local_validation_uses_pinned_engine_scanner_for_complete_history(self) -> None:
        workflow_path = ROOT / ".github" / "workflows" / "validate.yml"
        workflow = workflow_path.read_text(encoding="utf-8") if workflow_path.exists() else ""
        if workflow:
            self.assertIn('fetch_history candidate "${source_refs[@]}"', workflow)
            self.assertIn('test "$(git -C "$1" rev-parse --is-shallow-repository)" = false', workflow)
        entrypoint = (ROOT / "scripts" / "local_validate.py").read_text(encoding="utf-8")
        for required in (
            "require_commit(policy_repository, args.policy)",
            "clone(policy_repository, args.policy, policy",
            'policy / "scripts/scan_committed_secrets.py"',
            'heads = list(dict.fromkeys((args.source, report["reviewed_head"])))',
            '"rev-list", "--reverse", revision',
            "commits.append(head)",
            '"--repository", str(source), "--commit-range", revision',
            '"--repository", str(source), "--commit", commit',
        ):
            self.assertIn(required, entrypoint)

    def test_duplicate_json_controller_id_is_rejected(self) -> None:
        validation = Validation()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "duplicate.json"
            path.write_text('{"controllers":{"ci-01":{},"ci-01":{}}}', encoding="utf-8")
            self.assertIsNone(load_json(path, validation))
        self.assertTrue(any("duplicate object key: ci-01" in error for error in validation.errors), validation.errors)

    def test_strict_mode_rejects_unchanged_example(self) -> None:
        config = reference_config()
        project = first_project(config)
        config["organization"]["slug"] = "example-org"
        config["runner_pools"][project["ci_pool"]]["allowed_repositories"] = ["example-org/example-app"]
        project["repository"] = "example-org/example-app"
        self.assert_rejected(config, "replace the example organization", strict=True)
        self.assert_rejected(config, "replace the example repository", strict=True)

    def test_nonstandard_ci_entrypoint_is_rejected(self) -> None:
        config = reference_config()
        first_project(config)["ci_contract"]["aggregate_entrypoints"]["fast"] = "npm test"
        self.assert_rejected(config, "standard aggregate fast entrypoint")

    def test_job_ceiling_above_five_minutes_is_rejected(self) -> None:
        config = reference_config()
        first_project(config)["ci_contract"]["max_job_minutes"] = 10
        self.assert_rejected(config, "five-minute hard job ceiling")

    def test_shard_target_must_reserve_startup_time(self) -> None:
        config = reference_config()
        first_project(config)["ci_contract"]["shard_target_minutes"] = 5
        self.assert_rejected(config, "reserve startup time")

    def test_standard_task_plan_path_is_required(self) -> None:
        config = reference_config()
        first_project(config)["ci_contract"]["task_plan"] = "ci/custom.json"
        self.assert_rejected(config, "standard task-plan path")

    def test_updating_guide_preserves_adopter_state_before_commit(self) -> None:
        guide = (ROOT / "docs" / "UPDATING.md").read_text(encoding="utf-8")
        required_in_order = (
            "git fetch --no-tags template",
            'refs/tags/$NEW_TAG:refs/tmp/template-tag-check',
            'ADOPTER_HEAD="$(git rev-parse HEAD)"',
            'git restore --source="$ADOPTER_HEAD" --staged --worktree -- fleet.json',
            'if git cat-file -e "$ADOPTER_HEAD:engine-rollout-evidence.json" 2>/dev/null; then',
            'git restore --source="$ADOPTER_HEAD" --staged --worktree -- engine-rollout-evidence.json',
            'if git cat-file -e "$ADOPTER_HEAD:next-engine-rollout-evidence.json" 2>/dev/null; then',
            'git restore --source="$ADOPTER_HEAD" --staged --worktree -- next-engine-rollout-evidence.json',
            "run the now-reviewed target",
            "./scripts/validate.sh --strict",
            "git commit",
        )
        positions = []
        for value in required_in_order:
            self.assertIn(value, guide)
            positions.append(guide.index(value))
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("git fetch template '+refs/tags/", guide)


    def test_explicit_evidence_requires_an_object_in_each_position(self):
        fleet, name, active, pending = self.pending_rollout()
        del fleet["controllers"][name]["docker_network_policy"]
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            config.write_text(json.dumps(fleet))
            command = [sys.executable, str(ROOT / "scripts/validate.py"), "--strict", "--skip-path-scan",
                       "--config", str(config), "--previous-config", str(config)]
            subprocess.run(command, check=True)
            for previous in ("", "previous-"):
                for prefix, records in (("", active), ("next-engine-", pending)):
                    option = "--" + previous + prefix + "rollout-evidence"
                    path = Path(directory) / (option[2:] + ".json")
                    data = {"schema_version": 1, "status_reporting_engine_capabilities": records}
                    for raw, error in (
                        (None, "file not found"), ("null", "must be an object"),
                        ('{"schema_version":1,"schema_version":1}', "duplicate object key"),
                        (json.dumps({**data, "schema_version": True}), "schema_version: must equal 1"),
                        (json.dumps({**data, "status_reporting_engine_capabilities": {}}),
                         "remove the sidecar" if prefix else None),
                        (json.dumps(data), None),
                    ):
                        with self.subTest(option=option, raw=raw):
                            if raw is not None:
                                path.write_text(raw)
                            result = subprocess.run([*command, option, str(path)], capture_output=True, text=True)
                            self.assertEqual(result.returncode, int(error is not None), result.stderr)
                            if error:
                                self.assertEqual(result.stderr.count(error), 1, result.stderr)
                            self.assertNotIn("Traceback", result.stderr)

    def test_default_pending_file_and_repository_schema_must_be_regular_json_objects(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scripts").mkdir()
            shutil.copy2(ROOT / "scripts/validate.py", root / "scripts")
            initialize_sample(root / "fleet.json")
            (root / "engine-rollout-evidence.json").write_text(
                '{"schema_version":1,"status_reporting_engine_capabilities":{}}')
            schema = root / "fleet.schema.json"
            pending = root / "next-engine-rollout-evidence.json"
            command = [sys.executable, str(root / "scripts/validate.py"), "--strict"]
            for raw in ("null", "[]"):
                schema.write_text(raw)
                result = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(result.returncode, 1)
                self.assertIn("fleet.schema.json: must be an object", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
            shutil.copy2(ROOT / "fleet.schema.json", schema)
            subprocess.run(command, check=True)
            pending.symlink_to("missing")
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("symlinked JSON files are forbidden", result.stderr)
            pending.unlink()
            pending.write_text("null")
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertIn("next-engine-rollout-evidence.json: must be an object", result.stderr)

    def test_malformed_inventory_collects_field_errors_before_rollout(self):
        previous, _, active, _ = self.pending_rollout()
        current = copy.deepcopy(previous)
        current["$schema"] = []
        current["schema_version"] = 3.0
        pool = current["runner_pools"]["trusted-ci"]
        pool.update(routing_labels=[{}], allowed_repositories=[[]])
        current["runner_pools"]["broken"] = None
        first_project(current).update(ci_pool="broken", deployments=[[]])
        current["environments"]["production"].update(host_group=[], required_secret_names=[{}])
        result = self.rollout_cli(previous, current, active, active)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        for field in ("$.$schema", "$.schema_version", "routing_labels[0]", "allowed_repositories[0]",
                      "$.runner_pools.broken", "deployments[0]", "production.host_group", "required_secret_names[0]"):
            self.assertIn(field + ":", result.stderr)
        result = self.rollout_cli(previous, 42, active, active)
        self.assertEqual(result.returncode, 1)
        self.assertIn("$: must be an object", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_null_predecessor_policy_cannot_establish_prior_capability(self):
        fleet, name, active, _ = self.pending_rollout()
        for field in ("docker_network_policy", "status_reporting"):
            if field == "status_reporting":
                first_controller(fleet).pop("docker_network_policy")
                first_controller(fleet)[field] = {"enabled": False, "config_file": "/etc/ci-fleet/monitoring.env"}
            previous = copy.deepcopy(fleet)
            first_controller(previous)[field] = None
            result = self.rollout_cli(previous, fleet, {}, active)
            self.assertEqual(result.returncode, 1)
            self.assertIn(f"previous.controllers.{name}.{field}: must be an object", result.stderr)
            result = self.rollout_cli(fleet, fleet, active, active)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_registry_addresses_are_rejected(self):
        fleet, _, _, _ = self.pending_rollout()
        fleet["organization"]["registry"] = "192.0.2.10/sample"
        first_project(fleet)["image"] = "192.0.2.10/sample/app"
        errors = errors_for(fleet)
        for fragment in (".registry: use a registry name", ".image: use a registry name"):
            self.assertTrue(any(fragment in error for error in errors), errors)

    def test_initializer_rejects_default_group_and_symlinks_and_publishes_once(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "fleet.json"
            command = [str(ROOT / "scripts/init.sh"), *IMAGE_ARGS, "--organization", "sample-org",
                       "--project", "sample-app", "--engine-ref", "1" * 40, "--output", str(output)]
            result = subprocess.run([*command, "--runner-group", "default"], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("runner_group: must use a non-default runner group", result.stderr)
            self.assertFalse(output.exists())
            target = output.with_name("target")
            output.symlink_to(target)
            for extra in ([], ["--force"]):
                result = subprocess.run(command + extra, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("symlink", result.stderr)
                self.assertTrue(output.is_symlink())
                self.assertFalse(target.exists())
            output.unlink()
            # Both writers must reach validation before either can publish.
            scripts = Path(directory) / "scripts"
            shutil.copytree(ROOT / "scripts", scripts)
            (scripts / "validate.sh").write_text("""#!/bin/bash
touch "$0.$$.ready"
for _ in {1..200}; do
    ready=("$0".*.ready)
    if (( ${#ready[@]} == 2 )); then exec "$REAL_VALIDATOR" "$@"; fi
    sleep .025
done
exit 1
""")
            command[0] = str(scripts / "init.sh")
            env = {**os.environ, "REAL_VALIDATOR": str(ROOT / "scripts/validate.sh")}
            writers = [subprocess.Popen([*command, "--location", location], stderr=subprocess.PIPE, text=True, env=env)
                       for location in ("first", "second")]
            errors = [writer.communicate()[1] for writer in writers]
            self.assertCountEqual([writer.returncode for writer in writers], [0, 1], errors)
            winner = 0 if writers[0].returncode == 0 else 1
            self.assertIn("--force", errors[1 - winner])
            self.assertEqual(first_controller(json.loads(output.read_bytes()))["location"], ("first", "second")[winner])


if __name__ == "__main__":
    unittest.main()
