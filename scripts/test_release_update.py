#!/usr/bin/env python3
"""Exercise the documented immutable release update in a fictional adopter."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from itertools import product
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IMAGE_ARGS = ("--architecture", "amd64", "--controller-image-digest", "sha256:" + "a" * 64,
              "--runner-image-digest", "sha256:" + "b" * 64)

INITIAL_RELEASE_TAG_OID = "0e54aaa09d0565ce103035f213953639fc068a73"
V110_TAG_OID = "a963f867ca5f9a968d7cb57088870e7cd8f5824e"


def git(repository: Path, *args: str, capture: bool = False) -> str:
    result = subprocess.run(
        ["git", "-C", str(repository), *args],
        check=True,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        text=True,
    )
    return result.stdout.strip() if capture else ""


def configure(repository: Path) -> None:
    git(repository, "config", "user.name", "Release Test")
    git(repository, "config", "user.email", "release@example.invalid")


def import_steps(*, is_published: bool = True) -> list[str]:
    guide = (ROOT / "docs" / "UPDATING.md").read_text(encoding="utf-8")
    guide = guide.split("## GitHub template repositories have no fork ancestry\n", 1)[1]
    published, rest = guide.split("### Import an unpublished reviewed revision\n", 1)
    unpublished, check = rest.split("### Check the committed import\n", 1)

    def commands(section: str) -> list[str]:
        return [textwrap.dedent(block.split("```", 1)[0]) for block in section.split("```bash\n")[1:]]

    steps = commands(published)
    if not is_published:
        stage = next(block for block in steps if "TEMPLATE_BASE=" in block)
        steps = commands(unpublished)
        steps.insert(1, stage)
    return [*steps, commands(check)[0]]


def run_guide(adopter: Path, script: str, tag: str | None, baseline: str = "none") -> subprocess.CompletedProcess[str]:
    template = adopter.parent / "template"
    script = script.replace("https://github.com/RandomDevelopment/ci-fleet-config-template.git", "$FIXTURE_TEMPLATE")
    script = script.replace("REPLACE_WITH_PRIOR_TEMPLATE_COMMIT", baseline)
    script = script.replace("REPLACE_WITH_REVIEWED_TAG", tag or "")
    if tag is None:
        script = script.replace("REPLACE_WITH_REVIEWED_FULL_TEMPLATE_SHA", git(template, "rev-parse", "HEAD", capture=True))
    return subprocess.run(["bash", "-c", script], cwd=adopter, capture_output=True, text=True,
                          env={**os.environ, "FIXTURE_TEMPLATE": str(template), "GIT_ALLOW_PROTOCOL": "file"})


def fetch_recorded_release(repository: Path, tag: str) -> subprocess.CompletedProcess[str]:
    return run_guide(repository, import_steps()[0] + '\necho "$NEW_TAG_OID $MERGE_SOURCE"', tag)


class ReleaseUpdateTests(unittest.TestCase):
    def test_published_tags_reject_annotation_and_target_rewrites(self) -> None:
        for tag, published_oid, baseline in (
            ("v1.0.0", INITIAL_RELEASE_TAG_OID, None),
            ("v1.1.0", V110_TAG_OID, None),
            ("v1.1.0", V110_TAG_OID, f"v1.0.0 {INITIAL_RELEASE_TAG_OID}\n"),
        ):
            with self.subTest(tag=tag, baseline=baseline), tempfile.TemporaryDirectory() as directory:
                template = Path(directory) / "template"
                adopter = Path(directory) / "adopter"
                for repository in (template, adopter):
                    git(Path(directory), "init", "-q", str(repository))
                    configure(repository)
                record = adopter / "TEMPLATE_RELEASE"
                if baseline:
                    record.write_text(baseline)
                    git(adopter, "add", "TEMPLATE_RELEASE")
                    git(adopter, "commit", "-qm", "record prior release")
                git(template, "commit", "--allow-empty", "-qm", "published release")
                git(template, "tag", "-a", tag, "-m", "published release")
                oid = git(template, "rev-parse", tag, capture=True)
                original = git(template, "rev-parse", "HEAD", capture=True)
                command = import_steps()[0].replace(published_oid, oid) + '\necho "$NEW_TAG_OID $MERGE_SOURCE"'
                git(template, "commit", "--allow-empty", "-qm", "different release")
                for rewrite in (None, "annotation", "target"):
                    with self.subTest(rewrite=rewrite):
                        if rewrite:
                            target = original if rewrite == "annotation" else "HEAD"
                            git(template, "tag", "-f", "-a", tag, "-m", rewrite, target)
                            self.assertEqual(git(template, "rev-parse", tag + "^{commit}", capture=True),
                                             git(template, "rev-parse", target, capture=True))
                        result = run_guide(adopter, command, tag)
                        if rewrite:
                            self.assertNotEqual(result.returncode, 0)
                            self.assertIn("was rewritten upstream; refusing to use it", result.stderr)
                        else:
                            self.assertEqual(result.returncode, 0, result.stderr)
                            self.assertEqual(result.stdout.strip(), f"{oid} {original}")
                        self.assertEqual(git(adopter, "for-each-ref", "refs/tmp/template-tag-check", capture=True), "")
                        self.assertEqual(record.read_text() if record.exists() else None, baseline)

    def test_new_adopter_baseline_matches_published_v110(self) -> None:
        guide = (ROOT / "docs" / "UPDATING.md").read_text(encoding="utf-8")
        setup = guide.split("### Setup for new adopters\n", 1)[1].split("### Setup for existing adopters", 1)[0]
        self.assertEqual(setup.split("```text\n", 1)[1].split("```", 1)[0].strip(),
                         "v1.1.0 a963f867ca5f9a968d7cb57088870e7cd8f5824e")

    def test_published_v110_identities(self):
        notes = (ROOT / "docs/RELEASE.md").read_text(encoding="utf-8")
        published = notes.split("## Published v1.1.0 release\n", 1)[1].split("\n## ", 1)[0]
        for label, value in (
            ("Annotated tag object ID", V110_TAG_OID),
            ("Template commit", "32db46f1247b184f267bdc6c401d63b69598fe6e"),
            ("Reviewed ci-fleet commit", "aa9bbb27a4746fc80ce27d8932de68450b28364b"),
            ("Reviewed deployer ci-fleet commit", "c67d18d24ceb5f22569d8887b94f7198a448ccde"),
        ):
            prefix = f"- {label}:"
            entries = [line for line in published.splitlines() if line.startswith(prefix)]
            self.assertEqual(entries, [f"{prefix} `{value}`"])

    def test_local_validation_runs_release_update_with_template_fixtures(self) -> None:
        entrypoint = (ROOT / "scripts" / "local_validate.py").read_text(encoding="utf-8")
        self.assertNotIn("fixture_source", entrypoint)
        self.assertIn('("release-update", "test_release_update")', entrypoint)
        self.assertIn('str(suite / "scripts/run_candidate_tests.py")', entrypoint)
        self.assertNotIn("GITHUB_REPOSITORY", entrypoint)

    def test_derived_repository_local_validation_uses_strict_policy_without_exact_core_identity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            derived = Path(directory) / "derived"
            shutil.copytree(
                ROOT,
                derived,
                ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"),
            )
            config_path = derived / "fleet.json"
            unchanged = subprocess.run(
                [str(derived / "scripts" / "validate.sh"), "--strict"],
                cwd=derived,
                capture_output=True, text=True,
            )
            self.assertNotEqual(unchanged.returncode, 0)
            self.assertTrue(
                "replace the example organization" in unchanged.stderr
                or "reviewed operational Docker pool CIDR" in unchanged.stderr,
                unchanged.stderr,
            )
            config = json.loads(config_path.read_text(encoding="utf-8"))
            config["organization"]["slug"] = "derived-org"
            project = next(iter(config["projects"].values()))
            project["repository"] = "derived-org/derived-app"
            config["runner_pools"][project["ci_pool"]]["allowed_repositories"] = [project["repository"]]
            controller_name, controller = next(iter(config["controllers"].items()))
            for controller in config["controllers"].values():
                controller["engine_ref"] = "2" * 40
                controller["status_reporting"] = {
                    "enabled": True,
                    "config_file": "/etc/ci-fleet/monitoring.env",
                }
                controller["docker_network_policy"] = {
                    "networks_per_runner": 1,
                    "reserve_subnets": 1,
                    "default_address_pools": [{"base": "10.255.255.0/24", "size": 28}],
                }
            config["managed_images"] = {"2" * 40: {"amd64": {"controller": "sha256:" + "a" * 64, "runner": "sha256:" + "b" * 64}}}
            config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
            evidence = {
                "schema_version": 1,
                "status_reporting_engine_capabilities": {
                    controller_name: {
                        "engine_ref": "2" * 40,
                        "status_reporting_config": True,
                        "required_status_reporting": True,
                        "docker_network_policy_config": True,
                    }
                },
            }
            (derived / "engine-rollout-evidence.json").write_text(
                json.dumps(evidence, indent=2) + "\n",
                encoding="utf-8",
            )
            multi_host_path = derived / "examples" / "multi-host" / "fleet.json"
            multi_host = json.loads(multi_host_path.read_text(encoding="utf-8"))
            for controller in multi_host["controllers"].values():
                controller["engine_ref"] = "2" * 40
            multi_host["managed_images"] = config["managed_images"]
            multi_host_path.write_text(json.dumps(multi_host, indent=2) + "\n", encoding="utf-8")
            git(derived, "init", "-q")
            git(derived, "remote", "add", "origin", "https://github.com/derived-org/derived-config.git")
            configure(derived)
            git(derived, "add", ".")
            git(derived, "commit", "-qm", "derived configuration")
            base = git(derived, "rev-parse", "HEAD", capture=True)

            validator_root = Path(directory) / "validator"
            (validator_root / "scripts").mkdir(parents=True)
            shutil.copy2(ROOT / "scripts" / "validate.py", validator_root / "scripts" / "validate.py")
            shutil.copy2(ROOT / "fleet.schema.json", validator_root / "fleet.schema.json")

            subprocess.run(
                [str(derived / "scripts" / "validate.sh"), "--strict"],
                cwd=derived,
                check=True,
                stdout=subprocess.DEVNULL,
            )

            validation = subprocess.run(
                ["bash", str(derived / "scripts" / "validate-local-configuration.sh")],
                cwd=derived,
                env={
                    **os.environ,
                    "CI_FLEET_VALIDATION_ROOT": str(derived),
                    "CI_FLEET_VALIDATION_BASE": base,
                    "CI_FLEET_VALIDATOR_ROOT": str(validator_root),
                    "CI_FLEET_TEMPLATE_FIXTURES": "false",
                },
                capture_output=True, text=True,
            )
            self.assertEqual(validation.returncode, 0, validation.stderr)

            result = subprocess.run(
                [sys.executable, "-c", textwrap.dedent("""
                    import json, unittest, test_policy
                    suite = unittest.defaultTestLoader.loadTestsFromModule(test_policy)
                    result = unittest.TextTestRunner().run(suite)
                    print(json.dumps([test.id().split(".")[-1] for test, _ in result.skipped]))
                    raise SystemExit(not result.wasSuccessful())
                """)],
                cwd=derived / "scripts",
                env={
                    **os.environ,
                    "HTTPS_PROXY": "http://127.0.0.1:9",
                    "https_proxy": "http://127.0.0.1:9",
                    "NO_PROXY": "",
                    "no_proxy": "",
                },
                capture_output=True, text=True,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        omitted = json.loads(result.stdout.splitlines()[-1])
        self.assertCountEqual(omitted, [
            "test_exact_core_drift_check_is_pinned_and_runnable",
            "test_exact_core_drift_check_rejects_required_tree_and_allowlisted_hash_drift",
            "test_exact_core_drift_check_rejects_corrupt_allowlisted_core_bytes",
            "test_forbidden_paths_match_embedded_template",
        ])
        configuration = (ROOT / "scripts" / "validate-local-configuration.sh").read_text(encoding="utf-8")
        self.assertIn("CI_FLEET_TEMPLATE_FIXTURES", configuration)
        self.assertIn("!= true ]]; then args+=(--strict)", configuration)

    def create_template(self, root: Path, message: str) -> Path:
        template = root / "template"
        shutil.copytree(ROOT, template, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))
        git(template, "init", "-q")
        configure(template)
        git(template, "add", ".")
        git(template, "commit", "-qm", message)
        return template

    def create_adopter(self, root: Path, template: Path, name: str) -> Path:
        adopter = root / "adopter"
        adopter.mkdir()
        git(adopter, "init", "-q")
        configure(adopter)
        subprocess.run(
            [str(template / "scripts" / "init.sh"), *IMAGE_ARGS,
             "--organization", f"{name}-org", "--project", f"{name}-app",
             "--engine-ref", "1" * 40, "--output", str(adopter / "fleet.json")],
            check=True, stdout=subprocess.DEVNULL,
        )
        return adopter

    def import_snapshot(self, adopter: Path, template: Path, baseline: str, tag: str | None = None) -> None:
        source = git(template, "rev-parse", (tag or "HEAD") + "^{commit}", capture=True)
        base = git(adopter, "rev-parse", "HEAD", capture=True)
        result = run_guide(adopter, "\n".join(import_steps(is_published=tag is not None)), tag, baseline)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        head = git(adopter, "rev-parse", "HEAD", capture=True)
        self.assertEqual(git(adopter, "rev-list", "--reverse", f"{base}..{head}", capture=True), head)
        self.assertEqual(git(adopter, "show", "-s", "--format=%P", head, capture=True), base)
        tree = git(template, "rev-parse", source + "^{tree}", capture=True)
        if baseline == "none":
            baseline = git(adopter, "hash-object", "-t", "tree", "/dev/null", capture=True)
        self.assertEqual(git(adopter, "show", "-s", "--format=%B", head, capture=True),
                         f"chore: import reviewed template snapshot\n\nTemplate-base: {baseline}\n"
                         f"Template-commit: {source}\nTemplate-tree: {tree}")
        self.assertEqual(git(adopter, "status", "--porcelain", capture=True), "")

    def assert_import_stops(self, adopter: Path, script: str, diagnostic: str,
                            tag: str = "v1.2.0", baseline: str = "none") -> None:
        # Copied indexes retain the original files' stat data when Git skips optional writes.
        git(adopter, "update-index", "--refresh")
        head = git(adopter, "rev-parse", "HEAD", capture=True)
        record = adopter / "TEMPLATE_RELEASE"
        before = record.read_bytes() if record.exists() else None
        result = run_guide(adopter, script, tag, baseline)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(diagnostic, result.stderr + result.stdout)
        self.assertEqual(git(adopter, "rev-parse", "HEAD", capture=True), head)
        self.assertEqual(record.read_bytes() if record.exists() else None, before)
        git(adopter, "diff", "--cached", "--exit-code", head, "--", "TEMPLATE_RELEASE")
        self.assertEqual(git(adopter, "for-each-ref", "refs/tmp/template-tag-check", capture=True), "")

    def test_published_import_requires_a_direct_annotation_with_the_requested_name(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template = self.create_template(root, "template release")
            adopter = self.create_adopter(root, template, "legacy")
            git(adopter, "add", ".")
            git(adopter, "commit", "-qm", "adopter state")
            git(template, "tag", "-a", "other", "-m", "other release")
            git(template, "tag", "v1.2.0")
            git(template, "update-ref", "refs/tags/v1.3.0", "other")
            git(template, "tag", "-a", "v1.4.0", "-m", "nested", "other")
            for tag in ("v1.2.0", "v1.3.0", "v1.4.0"):
                with self.subTest(tag=tag):
                    self.assert_import_stops(adopter, "\n".join(import_steps()), "pointing directly to a commit", tag)

    def test_published_import_stops_on_git_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template = self.create_template(root, "template release")
            git(template, "tag", "-a", "v1.2.0", "-m", "template release")
            adopter = self.create_adopter(root, template, "fictional")
            shutil.copy2(template / "engine-rollout-evidence.json", adopter)
            git(adopter, "add", ".")
            git(adopter, "commit", "-qm", "adopter state")
            command = textwrap.dedent("""
                exec 3>&2
                git() {
                  if [[ "$*" == $failure ]]; then
                    echo "forced failure: $*" >&3
                    return 1
                  fi
                  command git "$@"
                }
            """) + "\n".join(import_steps())
            for index, failure in enumerate((
                "status --porcelain", "fetch *", "rev-parse refs/tmp/template-tag-check", "merge-recursive *",
                "restore * -- fleet.json", "cat-file -e *:engine-rollout-evidence.json",
                "restore * -- engine-rollout-evidence.json", "status --short",
                "diff --cached --exit-code * -- fleet.json *", "add TEMPLATE_RELEASE", "commit *",
            )):
                with self.subTest(failure=failure):
                    trial = shutil.copytree(adopter, root / f"trial-{index}")
                    self.assert_import_stops(trial, f"failure='{failure}'\n" + command, "forced failure")

    def test_published_import_checks_staged_evidence_and_strict_validation_before_recording(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template = self.create_template(root, "template release")
            git(template, "tag", "-a", "v1.2.0", "-m", "template release")
            adopter = self.create_adopter(root, template, "legacy")
            git(adopter, "add", ".")
            git(adopter, "commit", "-qm", "adopter state")
            steps = import_steps()
            restore = next(i for i, step in enumerate(steps) if "git restore" in step and "fleet.json" in step)
            edited = steps.copy()
            edited.insert(restore + 1, "echo >> engine-rollout-evidence.json\ngit add engine-rollout-evidence.json")
            self.assert_import_stops(shutil.copytree(adopter, root / "edited"), "\n".join(edited),
                                     "diff --git a/engine-rollout-evidence.json")
            self.import_snapshot(adopter, template, "none", "v1.2.0")
            baseline = git(template, "rev-parse", "HEAD", capture=True)
            git(template, "commit", "--allow-empty", "-qm", "new release")
            git(template, "tag", "-a", "v1.3.0", "-m", "new release")
            for case, error, diagnostic in (
                ("locked", 'if [[ $1 == add ]]; then touch .git/index.lock; fi', "index.lock"),
                ("lookup", '''if [[ "$*" == "rev-parse --verify FETCH_HEAD^{commit}" ]]; then
                                  command git "$@"
                                  echo "lookup failed" >&2
                                  return 1
                              fi''', "lookup failed"),
            ):
                with self.subTest(case=case):
                    script = f'git() {{\n{error}\ncommand git "$@"\n}}\n' + "\n".join(steps)
                    self.assert_import_stops(shutil.copytree(adopter, root / case), script, diagnostic, "v1.3.0", baseline)
            rejected = shutil.copytree(adopter, root / "rejected")
            hook = rejected / ".git/hooks/pre-commit"
            hook.write_text("#!/bin/sh\necho 'commit refused' >&2\nexit 1\n")
            hook.chmod(0o755)
            self.assert_import_stops(rejected, "\n".join(steps), "commit refused", "v1.3.0", baseline)
            shutil.copy2(template / "fleet.json", adopter)
            git(adopter, "commit", "-qam", "uninitialized fleet")
            self.assert_import_stops(adopter, "\n".join(steps), "replace the example organization", "v1.3.0", baseline)

    def test_published_import_requires_increasing_versions_and_preserves_prior_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template = self.create_template(root, "template release")
            git(template, "tag", "-a", "v1.9.0", "-m", "template release")
            first = git(template, "rev-parse", "HEAD", capture=True)
            oid = git(template, "rev-parse", "v1.9.0", capture=True)
            adopter = self.create_adopter(root, template, "fictional")
            git(adopter, "add", ".")
            git(adopter, "commit", "-qm", "adopter state")
            self.import_snapshot(adopter, template, "none", "v1.9.0")
            record = adopter / "TEMPLATE_RELEASE"
            prior = f"v1.9.0 {oid}".encode()
            record.write_bytes(prior)
            git(adopter, "commit", "-qam", "omit final newline")
            git(template, "commit", "--allow-empty", "-qm", "next release")
            git(template, "tag", "-a", "v1.10.0", "-m", "next release")
            new_oid = git(template, "rev-parse", "v1.10.0", capture=True)
            self.import_snapshot(adopter, template, first, "v1.10.0")
            self.assertEqual(record.read_bytes(), prior + f"\nv1.10.0 {new_oid}\n".encode())
            for tag in ("v1.10.0", "v1.9.0"):
                with self.subTest(tag=tag):
                    self.assert_import_stops(adopter, "\n".join(import_steps()), "strictly increasing", tag, first)
                    self.assertEqual(git(adopter, "status", "--porcelain", capture=True), "")

    def test_first_release_then_unpublished_snapshot_preserves_local_edits(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template = self.create_template(root, "template release")
            git(template, "tag", "-a", "v1.2.0", "-m", "template release")
            release_commit = git(template, "rev-parse", "HEAD", capture=True)
            expected_evidence = (template / "engine-rollout-evidence.json").read_bytes()

            adopter = self.create_adopter(root, template, "legacy")
            git(adopter, "add", "fleet.json")
            git(adopter, "commit", "-qm", "legacy adopter state")
            expected_fleet = (adopter / "fleet.json").read_bytes()
            git(adopter, "remote", "add", "template", str(template))

            self.import_snapshot(adopter, template, "none", "v1.2.0")
            release_oid = git(template, "rev-parse", "v1.2.0", capture=True)
            self.assertEqual((adopter / "TEMPLATE_RELEASE").read_text(), f"v1.2.0 {release_oid}\n")
            self.assertEqual((adopter / "fleet.json").read_bytes(), expected_fleet)
            self.assertEqual((adopter / "engine-rollout-evidence.json").read_bytes(), expected_evidence)
            git(adopter, "diff", "--exit-code", release_commit, "HEAD", "--", ".",
                ":(exclude)fleet.json", ":(exclude)TEMPLATE_RELEASE")

            original = (template / "README.md").read_bytes()
            (adopter / "README.md").write_bytes(original + b"Local procedure\n")
            (adopter / "local-only").write_text("keep\n")
            git(adopter, "add", ".")
            git(adopter, "commit", "-qm", "docs: retain local procedure")
            prior = git(adopter, "rev-parse", "HEAD", capture=True)

            (template / "README.md").write_bytes(b"New upstream guidance\n" + original)
            (template / "next-engine-rollout-evidence.json").write_text("{}\n")
            (template / "TEMPLATE_RELEASE").write_text("upstream record\n")
            git(template, "rm", "-q", ".github/dependabot.yml", "engine-rollout-evidence.json")
            git(template, "add", ".")
            git(template, "commit", "-qm", "another nonconforming template subject")

            self.import_snapshot(adopter, template, release_commit)
            self.assertEqual((adopter / "README.md").read_bytes(),
                             b"New upstream guidance\n" + original + b"Local procedure\n")
            self.assertFalse((adopter / ".github/dependabot.yml").exists())
            git(adopter, "diff", "--exit-code", prior, "HEAD", "--", ".",
                ":(exclude)README.md", ":(exclude).github/dependabot.yml")

    def test_snapshot_imports_keep_the_adopters_delivery_policy(self):
        path = "delivery-policy.json"
        for tag, present in product(("v1.2.0", None), (True, False)):
            with self.subTest(tag=tag, present=present), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                template = self.create_template(root, "initial snapshot")
                adopter = self.create_adopter(root, template, "sample")
                git(adopter, "remote", "add", "template", str(template))
                if present:
                    (adopter / path).write_text('{"owner":"adopter"}\n')
                git(adopter, "add", ".")
                git(adopter, "commit", "-qm", "private fleet")
                (template / path).write_text('{"owner":"template"}\n')
                git(template, "add", path)
                git(template, "commit", "-qm", "add example policy")
                if tag:
                    git(template, "tag", "-a", tag, "-m", tag)
                self.import_snapshot(adopter, template, "none", tag)
                git(adopter, "diff", "--exit-code", "HEAD^", "HEAD", "--", path)

    def test_published_release_evidence_preserves_historical_preparation(self) -> None:
        release_notes = (ROOT / "docs" / "RELEASE.md").read_text(encoding="utf-8")
        published = release_notes.split("## Published v1.0.0 release\n", 1)[1].split("\n## ", 1)[0]
        for identity in (
            "- Annotated tag object: `0e54aaa09d0565ce103035f213953639fc068a73`",
            "- Peeled template commit: `cf4a4d143540e0c70e1f301061038bbf95f04398`",
            "- Reviewed ci-fleet commit: `0aed0d7e85e10050028b7d11fb12b84b3619e638`",
        ):
            self.assertIn(identity, published.splitlines())
        self.assertIn("Never retarget or recreate `v1.0.0`", release_notes)
        for path in ("README.md", "docs/RELEASE.md", "docs/UPDATING.md"):
            document = (ROOT / path).read_text(encoding="utf-8")
            with self.subTest(path=path):
                self.assertIn("releases/tag/v1.0.0", document)
                self.assertIn("was published on September 2, 2026", document)
                self.assertIn("historical preparation state committed before publication", document)
                self.assertIn("released commit unchanged", document)
                self.assertNotIn("prepared but not published", document)
                self.assertNotIn("currently prepared, not published", document)
                self.assertNotIn("no tag or GitHub release", document)
        compatibility = json.loads((ROOT / "template-compatibility.json").read_text(encoding="utf-8"))
        self.assertEqual(
            compatibility["template_release"],
            {"planned_tag": "v1.2.0", "state": "prepared-not-published"},
        )
        guide = (ROOT / "docs" / "UPDATING.md").read_text(encoding="utf-8")
        self.assertIn(
            'if [ "$NEW_TAG" = v1.0.0 ]; then\n'
            f"     PRIOR_TAG_OID={INITIAL_RELEASE_TAG_OID}\n"
            "   fi",
            guide,
        )

    def test_published_snapshot_preserves_config_and_detects_rewrite(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template = self.create_template(root, "template v1.0.0")
            git(template, "tag", "-a", "v1.0.0", "-m", "v1.0.0")
            release_oid = git(template, "rev-parse", "v1.0.0", capture=True)
            baseline = git(template, "rev-parse", "HEAD", capture=True)

            adopter = self.create_adopter(root, template, "fictional")
            git(adopter, "remote", "add", "template", str(template))
            git(adopter, "fetch", "--no-tags", "template", baseline)
            git(adopter, "restore", f"--source={baseline}", "--staged", "--worktree", "--", ".", ":(exclude)fleet.json")
            (adopter / "TEMPLATE_RELEASE").write_text(f"v1.0.0 {release_oid}\n", encoding="utf-8")
            for filename, ref in (("engine-rollout-evidence.json", "1" * 40),
                                  ("next-engine-rollout-evidence.json", "2" * 40)):
                record = {"engine_ref": ref, "status_reporting_config": True,
                          "required_status_reporting": False, "docker_network_policy_config": True}
                evidence = {"schema_version": 1, "status_reporting_engine_capabilities": {"ci-01": record}}
                (adopter / filename).write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
            git(adopter, "add", ".")
            git(adopter, "commit", "-qm", "adopter state")

            (template / "release-marker").write_text("v1.2.0\n", encoding="utf-8")
            (template / "next-engine-rollout-evidence.json").write_text("{}\n")
            git(template, "rm", "-q", "engine-rollout-evidence.json")
            git(template, "add", ".")
            git(template, "commit", "-qm", "template v1.2.0")
            git(template, "tag", "-a", "v1.2.0", "-m", "v1.2.0")
            release = fetch_recorded_release(adopter, "v1.2.0")
            self.assertEqual(release.returncode, 0, release.stderr)
            new_oid, release_commit = release.stdout.split()
            adopter_head = git(adopter, "rev-parse", "HEAD", capture=True)
            self.import_snapshot(adopter, template, baseline, "v1.2.0")
            git(adopter, "diff", "--exit-code", adopter_head, "HEAD", "--", ".",
                ":(exclude)release-marker", ":(exclude)TEMPLATE_RELEASE")
            git(adopter, "diff", "--exit-code", release_commit, "HEAD", "--", "release-marker")
            self.assertEqual((adopter / "TEMPLATE_RELEASE").read_text(),
                             f"v1.0.0 {release_oid}\nv1.2.0 {new_oid}\n")

            git(template, "tag", "-f", "-a", "v1.2.0", "-m", "rewritten message")
            same_commit_rewrite = fetch_recorded_release(adopter, "v1.2.0")
            self.assertNotEqual(same_commit_rewrite.returncode, 0)
            self.assertIn("was rewritten upstream; refusing to use it", same_commit_rewrite.stderr)
            self.assertEqual(git(template, "rev-parse", "v1.2.0^{commit}", capture=True), release_commit)

            (template / "rewrite-marker").write_text("rewrite\n", encoding="utf-8")
            git(template, "add", "rewrite-marker")
            git(template, "commit", "-qm", "rewrite target")
            git(template, "tag", "-f", "-a", "v1.2.0", "-m", "rewritten")
            rewrite = fetch_recorded_release(adopter, "v1.2.0")
            self.assertNotEqual(rewrite.returncode, 0)
            self.assertIn("was rewritten upstream; refusing to use it", rewrite.stderr)


if __name__ == "__main__":
    unittest.main()
