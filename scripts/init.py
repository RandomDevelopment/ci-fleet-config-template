#!/usr/bin/env python3
"""Initialize a ci-fleet configuration repository for one private project."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

from validate import COMMIT_SHA, ORG_SLUG, SLUG, Validation, validate_docker_network_policy


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_SHA256 = "f2aa8dd318e745784e084199cb1c04835b850da88877aa0f86a07de0e2a2f1bc"


def positive_integer(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization", required=True, help="GitHub organization slug")
    parser.add_argument("--project", required=True, help="initial project slug")
    parser.add_argument("--repository", help="owner/repository; defaults to ORGANIZATION/PROJECT")
    parser.add_argument("--registry", help="registry namespace; defaults to ghcr.io/ORGANIZATION")
    parser.add_argument("--runner-label", default="docker-ci", help="capability label for the shared CI pool")
    parser.add_argument("--runner-group", default="trusted-ci", help="logical GitHub runner-group slug")
    parser.add_argument("--controller", default="ci-01", help="logical controller ID and scale-set name")
    parser.add_argument("--location", default="primary-site", help="logical location slug; never an address")
    parser.add_argument("--capacity-budget", type=positive_integer, default=1, help="maximum capacity reserved by the pool")
    parser.add_argument("--max-runners", type=positive_integer, default=1, help="initial controller maximum")
    parser.add_argument("--default-bridge-cidr", help="print a review-only Docker network policy fragment for at most 30 runners; replace its documentation pools and stage engine evidence before manual insertion")
    parser.add_argument("--runner-cpu-cores", type=positive_integer, default=2, help="CPU cores available to each runner")
    parser.add_argument("--runner-memory-mib", type=positive_integer, default=4096, help="memory available to each runner")
    parser.add_argument("--engine-ref", required=True, help="reviewed full ci-fleet commit SHA")
    parser.add_argument("--architecture", required=True, choices=("amd64", "arm64"), help="architecture of the reviewed image IDs")
    parser.add_argument("--controller-image-digest", required=True, help="reviewed controller scalar, config digest for portable-capable runtime sources, opaque Docker ID otherwise (sha256:...)")
    parser.add_argument("--runner-image-digest", required=True, help="reviewed runner scalar, config digest for portable-capable runtime sources, opaque Docker ID otherwise (sha256:...)")
    parser.add_argument("--output", type=Path, default=ROOT / "fleet.json", help="output configuration path")
    parser.add_argument("--force", action="store_true", help="replace an existing non-example output file")
    return parser.parse_args()


def fail(message: str) -> None:
    raise SystemExit(f"ERROR: {message}")


def publish(temporary: Path, output: Path, force: bool) -> None:
    if output.is_symlink():
        fail(f"{output} must not be a symlink")
    if force:
        os.replace(temporary, output)
        return
    try:
        os.link(temporary, output)
        return
    except FileExistsError:
        if output == ROOT / "fleet.json" and output.is_file():
            # Serialize writers that both saw the original public example.
            with output.open("rb") as example:
                fcntl.flock(example, fcntl.LOCK_EX)
                if (os.path.samestat(os.fstat(example.fileno()), output.lstat())
                        and hashlib.sha256(example.read()).hexdigest() == EXAMPLE_SHA256):
                    os.replace(temporary, output)
                    return
        fail(f"{output} already exists; pass --force only if replacement is intentional")


def main() -> int:
    args = parse_args()
    if not ORG_SLUG.fullmatch(args.organization):
        fail("--organization must be a lowercase GitHub organization slug")
    for option, value in {
        "--project": args.project,
        "--runner-label": args.runner_label,
        "--runner-group": args.runner_group,
        "--controller": args.controller,
        "--location": args.location,
    }.items():
        if not SLUG.fullmatch(value):
            fail(f"{option} must be a lowercase slug")
    if not COMMIT_SHA.fullmatch(args.engine_ref) or args.engine_ref == "0" * 40:
        fail("--engine-ref must be a nonzero full lowercase commit SHA")
    if args.max_runners > args.capacity_budget:
        fail("--max-runners must not exceed --capacity-budget")
    if args.runner_memory_mib < 512:
        fail("--runner-memory-mib must be at least 512")

    network_policy = None
    if args.default_bridge_cidr is not None:
        if args.max_runners > 30:
            fail("--default-bridge-cidr supports at most 30 runners in its RFC 5737 review fragment; larger Docker network policies require manual review")
        network_policy = {
            "networks_per_runner": 1,
            "reserve_subnets": 1,
            "default_address_pools": [{"base": "198.51.100.0/24", "size": max(28, 24 + (args.max_runners + 1).bit_length())}],
            "default_bridge_cidr": args.default_bridge_cidr,
        }
        validation = Validation()
        validate_docker_network_policy(network_policy, "docker_network_policy", args.max_runners, validation)
        if validation.errors:
            fail("; ".join(validation.errors))

    repository = args.repository or f"{args.organization}/{args.project}"
    registry = (args.registry or f"ghcr.io/{args.organization}").rstrip("/")
    output = args.output.parent.resolve() / args.output.name

    config = {
        "$schema": str((ROOT / "fleet.schema.json").resolve()) if output.parent != ROOT else "./fleet.schema.json",
        "schema_version": 3,
        "organization": {
            "slug": args.organization,
            "registry": registry,
            "delivery_engine": "RandomDevelopment/ci-fleet",
            "workflow_ref_policy": "immutable-commit",
        },
        "runner_pools": {
            "trusted-ci": {
                "runner_group": args.runner_group,
                "routing_labels": [args.runner_label],
                "allowed_repositories": [repository],
                "public_repositories": False,
                "capacity_budget": args.capacity_budget,
                "job_submission_policy": "all-independent-jobs",
            }
        },
        "managed_images": {
            args.engine_ref: {
                args.architecture: {
                    "controller": args.controller_image_digest,
                    "runner": args.runner_image_digest,
                }
            }
        },
        "controllers": {
            args.controller: {
                "pool": "trusted-ci",
                "location": args.location,
                "state": "active",
                "scale_set_name": args.controller,
                "lifecycle": "experimental",
                "engine_ref": args.engine_ref,
                "min_runners": 0,
                "max_runners": args.max_runners,
                "runner_resources": {
                    "cpu_cores": args.runner_cpu_cores,
                    "memory_mib": args.runner_memory_mib,
                },
            }
        },
        "host_groups": {
            "development-apps": {"role": "deployment", "environment_class": "development"},
            "production-apps": {"role": "deployment", "environment_class": "production"},
        },
        "environments": {
            "development": {
                "host_group": "development-apps",
                "automatic": True,
                "requires_approval": False,
                "required_secret_names": ["DEPLOY_AUTH"],
            },
            "production": {
                "host_group": "production-apps",
                "automatic": False,
                "requires_approval": True,
                "required_secret_names": ["DEPLOY_AUTH"],
            },
        },
        "projects": {
            args.project: {
                "repository": repository,
                "image": f"{registry}/{args.project}",
                "ci_pool": "trusted-ci",
                "ci_contract": {
                    "runner_entrypoint": "./scripts/ci/run.sh",
                    "task_plan": "./scripts/ci/plan.json",
                    "aggregate_entrypoints": {
                        "fast": "./scripts/ci/run.sh fast",
                        "full": "./scripts/ci/run.sh full",
                    },
                    "target_wall_clock_minutes": 5,
                    "max_job_minutes": 5,
                    "shard_target_minutes": 4,
                },
                "deployments": ["development", "production"],
            }
        },
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{output.name}.", dir=output.parent, text=True)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(config, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        subprocess.run(
            [str(ROOT / "scripts" / "validate.sh"), "--strict", "--skip-path-scan", "--config", str(temporary)],
            check=True,
        )
        os.chmod(temporary, 0o644)
        publish(temporary, output, args.force)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"Initialized {output}")
    print("Next: review controller capacity, run ./scripts/validate.sh --strict, and keep every secret value outside Git.")
    print("Fresh controllers include managed_images and omit active-evidence records and optional policies. After install, require --check at the exact config to report CHECK_OK, then record observed runtime capabilities in an evidence-only commit before adding policy.")
    print("Existing installations retain actual history and incumbent evidence through the documented upgrade path; do not reinitialize them.")
    if network_policy is not None:
        print("Review-only docker_network_policy fragment, not added to fleet.json.")
        print("Replace documentation ranges with reviewed operational pools and bridge policy, and stage per-controller engine capability evidence before manual insertion.")
        print(json.dumps({"docker_network_policy": network_policy}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
