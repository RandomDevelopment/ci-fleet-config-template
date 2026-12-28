# ci-fleet configuration template

Use this public template to create a private configuration repository for
ordinary CI. Put project access, runner pools, controller capacity and reviewed
engine and image pins in `fleet.json`. Application repositories define their
CI jobs. The ci-fleet engine installs and runs the controllers on separate hosts.

```mermaid
flowchart TD
  T["Public template: schema, initializer, validator"] --> C["Private config: fleet.json"]
  C -->|reviewed configuration commit| H["CI host: controller and ephemeral runners"]
  E["ci-fleet engine"] -->|pinned installer and runtime| H
  A["Application repos: tasks and shards"] -->|GitHub runner group| H
```

## Install your first CI controller

Use an immutable, reviewed revision of this template and the reviewed ordinary-CI
engine commit `840fb9be8a1c69404a5eebcf17855eff13c6c928`. This path uses the
development template. The latest published tag, `v1.1.0`, predates its
managed-image contract and current systemd validation suite.

Before starting, prepare:

- A GitHub organization, a private configuration repository and an authorized
  private application repository. Manually set up the GitHub App and runner
  group for your first job. Create the group with no repositories selected.
  Follow the [pinned quickstart's controller setup](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/QUICKSTART.md#step-1-install-one-controller).
  Plan for the dispatch-only proof to be the only workflow that can target the
  pool's shared label. If the application repository is active or has another
  matching workflow, select a dedicated empty proof repository and runner group
  before initializing the configuration.
- Reviewed controller and runner image config digests for your target
  architecture, `amd64` or `arm64`. Obtain them on a separately authorized
  isolated build host using the [managed-image guide](docs/MANAGED-IMAGES.md#image-identity).
- A separate disposable Linux worker for the [complete local validation suite](docs/LOCAL-VALIDATION.md#prerequisites-and-trusted-inputs)
  and an authorized, isolated CI controller host. The controller needs Debian 12
  or newer, Docker Engine with Compose v2 and direct local socket access,
  Docker disk usage below 80%, protected host identity and read-only access to
  the private configuration repository. See the [pinned host prerequisites](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/DESIRED-STATE.md#prepare-host-local-identity).

1. Copy the reviewed template into your private repository and initialize one
   project and controller. Replace the organization, project, controller,
   location and image placeholders. Add `--runner-group` with the exact name
   of the non-default group you created. If the repository name differs from the project
   slug, add `--repository` with the actual full repository name. Choose
   capacity that fits the target.

   ```bash
   ./scripts/init.sh \
     --organization your-org \
     --project your-app \
     --controller ci-01 \
     --location primary-site \
     --capacity-budget 1 \
     --max-runners 1 \
     --engine-ref 840fb9be8a1c69404a5eebcf17855eff13c6c928 \
     --architecture amd64 \
     --controller-image-digest sha256:REVIEWED_CONTROLLER_SCALAR \
     --runner-image-digest sha256:REVIEWED_RUNNER_SCALAR
   ```

   Use the target architecture and the two reviewed image config digests.
   Run `./scripts/init.sh --help` for other options. Only the byte-for-byte
   original `fleet.json` at the repository root can be replaced automatically.
   Review any other existing output before using `--force` to replace it.
   Use a regular file. The initializer rejects symlinks even with `--force`.

2. Review the logical mappings in `fleet.json`. Keep the
   `engine-rollout-evidence.json` controller map empty for the first install
   and omit optional reporting, observer, Docker network and storage policies.
   Run the focused policy check before committing.

   ```bash
   ./scripts/validate.sh --strict
   ```

3. Commit the configuration and run the [complete suite](docs/LOCAL-VALIDATION.md#run-the-complete-suite)
   against that exact commit. Use an independently reviewed suite checkout,
   compatible installed executor and independently pinned engine validator.
   The strict policy check covers only part of the suite. Local validation
   needs no hosted Actions run. Hosted validation defaults off. Preserve any
   existing required checks and trusted host acceptance policy.
4. Review and integrate the validated configuration. If integration creates a
   new commit, validate it before using it. On the authorized CI host, check out
   the [pinned engine](https://github.com/RandomDevelopment/ci-fleet/tree/840fb9be8a1c69404a5eebcf17855eff13c6c928)
   and follow its [first controller install](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/DESIRED-STATE.md#install-a-fresh-controller).
   Run the engine installer with `--install`, your repository and controller
   ID, and the full reviewed configuration commit as `--ref`. Repeat with
   `--check` against the same commit and require `CHECK_OK`.
5. Stage the dispatch-only proof workflow on the configured repository's
   default branch. It must be the only workflow that can target the pool's
   shared label. Keep the group's repository selection empty until the proof
   is ready. Immediately before granting access, verify that the matching
   Actions job queue is empty. If you need a different proof repository or
   group to meet these conditions, repeat the setup with that repository and
   group before granting access. Follow the [pinned quickstart's repository authorization steps](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/QUICKSTART.md#step-2-connect-one-repository).
6. Before reporting consumer readiness, [check live runner-group admission](docs/UPDATING.md#live-runner-group-admission)
   from a separately authorized operator machine. Require a fresh `match`
   for the reviewed pool and the group's exact repository selection. Dispatch
   the staged proof workflow and verify that it starts and completes on an
   ephemeral runner in the intended group.
   Require the complete suite to pass on the installed commit. Record local
   `CHECK_OK`, listener observations, group policy and job progress separately.

If you later adopt an engine with sampled disk admission, check its local
readiness after bootstrap and verify storage headroom in a separate native
rehearsal. See [disk-admission readiness and recovery](docs/UPDATING.md#sampled-disk-pressure-admission-and-readiness)
and [native acceptance prerequisites](docs/LOCAL-VALIDATION.md#native-disk-admission-acceptance).

Application repositories publish `scripts/ci/plan.json` and implement
`./scripts/ci/run.sh <task> --shard INDEX/TOTAL` in their Docker test
environment. Keep `fast` and `full` as aggregate developer commands.
Submit independent jobs together. Allow a minute for startup and reporting
within each five-minute job. Include run, task and shard in the Compose
project name so concurrent jobs cannot share resources.

### Owner-authorized GitHub App bootstrap

For subsequent controller setups, an organization owner can authorize live
bootstrap once the target host has a local checkout of the reviewed, merged
configuration. Use that checkout as `--config-repo` and the full commit SHA
as `--config-ref`. The selected controller pool must match the
requested organization, runner group and project allowlist. See the [pinned setup guide](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/GITHUB-APP-SETUP.md#bootstrap-on-the-target-host)
for the App and callback setup.

Engines with the [bootstrap check introduced in `d69540d`](https://github.com/RandomDevelopment/ci-fleet/blob/d69540d80dbcf54518f1ea58db652a8d6ab2db01/docs/GITHUB-APP-SETUP.md#bootstrap-on-the-target-host)
also need the first parent of the reviewed configuration commit, if one
exists. Before contacting GitHub, bootstrap validates the committed
`fleet.json` and any active and pending rollout evidence against that parent.
The template's `840fb9b` pin does not perform this comparison.

In the local checkout of the fictional `example-org/config` repository,
replace the example SHA with the full reviewed `--config-ref`. Inspect the
raw commit because a shallow clone can hide a parent from `git log`.

```bash
config_ref=0123456789abcdef0123456789abcdef01234567
git cat-file commit "$config_ref"
```

If `git cat-file` fails, stop and restore the reviewed commit. A root commit
has no `parent` header and needs no parent check. For an ordinary update,
use its single `parent` header. For a merge, use the first one. Confirm that
`^1` resolves to that SHA and that Git can read the parent's configuration.

```bash
git rev-parse --verify "$config_ref^1"
git show "$config_ref^1:fleet.json" >/dev/null
```

If a shallow checkout lacks that history, deepen it from the verified
`origin` and repeat the checks. Keep the same `--config-ref` throughout.

```bash
git fetch --deepen=1 origin "$config_ref"
```

If either check still fails, stop before bootstrap and restore a complete
checkout of the reviewed revision.

When no controller needs active evidence, the empty
[`engine-rollout-evidence.json`](engine-rollout-evidence.json) is
`{"schema_version":1,"status_reporting_engine_capabilities":{}}`.
Omit `next-engine-rollout-evidence.json` when no records are pending.
JSON `null` is invalid for either file in either commit.

Use a dedicated runner group. Both validation and GitHub App bootstrap
reject `default`. List each repository once regardless of case, with a
unique numeric ID.

Immediately before authorizing live bootstrap, the owner checks each
`--allow-repository` pair against GitHub and confirms the matching job queue
is empty. For the fictional pair `example-org/example-app=123456`, confirm
that GitHub lists the full repository name with numeric ID `123456`.
Bootstrap grants a newly created runner group repository access by numeric ID
before it verifies the group's repository membership.

- Use `--dry-run` for the offline argument check. It skips checkout validation.
- Run the live setup with neither mode flag. After it succeeds, run the
  bootstrap command with `--check` and the same identity, allowlist,
  `--config-repo` and `--config-ref` arguments. Omit `--install` during
  verification.

With older pins such as `840fb9b`, the verifier compares names and IDs
separately. The owner must independently read the runner group's selected
repositories from GitHub and compare each returned name and numeric ID as a
pair with the corresponding `--allow-repository` argument before relying on
the result.

## Deployment inventory

Use the [fleet schema](fleet.schema.json) to map projects to logical
environments and host groups. Inventory grants no deployment authority.
Staging requires a dedicated host, rootless daemon, protected policy and
independent approval of the exact source and image digest.
Production deployment, cleanup and rollback remain disabled.
See the [deployment policy guide](docs/DEPLOYMENT-POLICY.md) and the
[pinned core deployer runbook](https://github.com/RandomDevelopment/ci-fleet/blob/461a707a688dd4cd03ddbc15a0bad69ff34b6635/docs/DEPLOYER-HOST.md).
The [deployment path diagram](https://github.com/RandomDevelopment/ci-fleet/blob/fd4b75e374ae4da2230ff7bbbf708520969f3089/docs/ARCHITECTURE.md#application-deployment-path)
shows the handoff from application CI to the staging host.

## Where to go next

| Task | Guide |
| --- | --- |
| Run your first CI job | [Fresh install](#install-your-first-ci-controller) and the [pinned first fleet job quickstart](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/QUICKSTART.md) |
| Prepare your first staging deploy | [Pinned first staging quickstart](https://github.com/RandomDevelopment/ci-fleet/blob/587dee67c792aa51526f4059829fef9f6c3ca932/docs/STAGING-QUICKSTART.md) for separately authorized staging |
| Upgrade an existing private repository or controller | [Upgrade guide by installed baseline](docs/UPDATING.md#start-from-your-baseline) and [worker diagnostics for observer adopters](docs/UPDATING.md#worker-diagnostics) |
| Validate a committed configuration | [Complete local validation](docs/LOCAL-VALIDATION.md) |
| Add deployment inventory | [Deployment policy](docs/DEPLOYMENT-POLICY.md) |
| Check disk admission after a supported install or upgrade | [Disk-pressure admission and readiness](docs/UPDATING.md#sampled-disk-pressure-admission-and-readiness) |
| Configure optional host-enforced approval | [Adoption and recovery](docs/UPDATING.md#optional-host-enforced-configuration-approval) and the [pinned engine contract](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/CONFIGURATION-APPROVAL.md) |
| Verify a template tag or review compatibility history | [Release records](docs/RELEASE.md) |

Use `fleet.schema.json` for editor validation and `template-compatibility.json`
to review the pinned contracts. The optional adopter-owned
`next-engine-rollout-evidence.json` belongs to
[engine upgrades](docs/UPDATING.md#upgrade-an-image-enforced-controller).

The [initial release tag](https://github.com/RandomDevelopment/ci-fleet-config-template/releases/tag/v1.0.0)
was published on September 2, 2026. Its compatibility record retains the
historical preparation state committed before publication. Keep the released commit unchanged.

## What belongs in Git

The public template contains schema, tools and fictional examples. Private
configuration Git contains real repository names, logical IDs and locations,
capacity, reviewed pins and required secret names. Keep credentials, private
keys, host addresses, VM and storage details, and rendered runtime files
outside Git. Use [protected credential storage](SECURITY.md) and establish
deployment approval separately.

Use a registry name in both `organization.registry` and project image paths.
The validator rejects IP literals there. The only address exception is reviewed Docker allocation policy in
`default_address_pools[].base` and `default_bridge_cidr`, after engine support
has been staged. The [Docker policy guide](docs/UPDATING.md#optional-docker-network-and-storage-policy)
covers optional policy and why documentation CIDRs must stay in review fixtures.

The public engine and template use the [Unlicense](LICENSE). See
[third-party notices](THIRD_PARTY_NOTICES.md) when copying third-party material.
