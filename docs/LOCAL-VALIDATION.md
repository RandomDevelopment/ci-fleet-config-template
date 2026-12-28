# Complete local configuration validation

The complete suite runs without GitHub Actions, an Actions API, hosted minutes
or account billing. It validates Git commits rather than working-tree edits.
`./scripts/validate.sh --strict` remains useful while editing an initialized
adopter, but runs only the focused policy check.

## Prerequisites and trusted inputs

Use a separate disposable Linux execution worker with systemd 255 or newer as
PID 1 and cgroup v2. Use Bash 4+, Git 2.40+, Python 3.11+, OpenSSL, ShellCheck
and GNU stat. Updater fixtures need Git's `merge-tree --merge-base` support.
The trusted launcher runs as root; ordinary configuration stages use a locked
unprivileged account and read-only trusted inputs. Writable paths are limited to
that stage's source, home and scratch. Root-launcher regression fixtures run as
root only on this disposable worker. No Docker daemon, runner registration or
fleet credential is needed. There is no custom process-tracking fallback.

From a clean core checkout at the exact revision in the trusted suite's
`EXECUTOR_REVISION`, prepare each fresh worker once:

```bash
sudo python3 -I /trusted/executor/scripts/local_validation_executor.py \
  --prepare --disposable-host
```

Preparation installs the shared executor and a revision/hash manifest under
`/usr/local/lib/ci-fleet-validation` and creates a locked execution account and
protected workspace parent. It adds no daemon, timer or unique fleet state.
Use a Linux VM or remote prepared worker from macOS or Windows. Shared executor support merged in core [PR #144](https://github.com/RandomDevelopment/ci-fleet/pull/144)
at `689c7c00deb0eebcb25f2284334a9f7168a25575`. The ordinary-CI
configuration-policy baseline is `840fb9be8a1c69404a5eebcf17855eff13c6c928`.
The executor is independently pinned to merged core
[PR #165](https://github.com/RandomDevelopment/ci-fleet/pull/165) at
`c51844cf05f7a9f647322f4b7cbbb6379f40ad5d`. Its completion hook avoids site
initialization and unnecessary imports while preserving strict receipt checks,
deadlines and cgroup cleanup. The optional workflow checks out this same executor;
adopters must select a reviewed suite pin requiring that revision.
Engine merge, template acceptance and host activation remain separate.
Executor and policy pins are independent inputs. Pinning an executor
alone does not adopt the managed-image contract or activate a runtime.

Never execute candidate scripts on an active fleet host or a machine holding
the evidence-signing private key. Source programs are proposed code and need
independent review before execution.

Check for custom fleet or signing installations before running the suite.
[Host admission](../scripts/local_validate.py) rejects standard role markers,
including broken symlinks. It cannot identify every custom installation.

Prepare a clean committed checkout of the reviewed standalone template at
`/trusted/template` and an independent engine checkout at `/trusted/ci-fleet`.
Review the complete template harness as well as the engine validator. The
harness records its actual `suite_revision` and `suite_tree`; a caller cannot
supply a suite revision to relabel another program. Engine policy is selected
independently through `--policy`, never from candidate configuration.
The harness binds its caller and candidate-test runner to the committed suite.
It loads only the protected installed core executor, requires its exact revision
and records `executor_revision`. Identity and committed-byte checks disable Git
replacement refs and grafts. Candidate-local modules cannot select the executor.
An independent signing authority must check that recorded executor revision
against the reviewed suite pin before accepting the bundle.

Fetch the required commits and fresh engine history before running. Source,
main, reviewed head, engine policy and any nonzero base must be full lowercase
40-hex available commit SHAs. Source, policy and suite histories must not be
shallow. A nonzero base must be an ancestor of the source and any original
reviewed head. Select the actual integrated first-parent base for host-acceptance
work when a prior integrated state exists. The all-zero base has the separate
meaning below. A syntactically valid engine SHA does not establish that it is
reviewed or compatible.

The suite fetches public core and deployer files and verifies their reviewed
hashes. Allow HTTPS access to GitHub. Network failure fails the check.
Select an independently reviewed suite that expects the candidate's exact
deployer pin. Older suites reject the verified-stop pin even though the fleet
schema and deployment boundary versions are unchanged.
Keep credentials and reports outside configuration Git.

### Native disk-admission acceptance

The standalone configuration suite above needs no Docker and provides no
runtime disk-admission evidence. For a supporting engine, keep development
fixtures separate from the complete native engine suite on the exact source and
base with the `full` profile, and from a separately authorized worker rehearsal.
Run repository suites before installing fleet roles. See the
[pinned engine validation guide](https://github.com/RandomDevelopment/ci-fleet/blob/9d33814d157f8303ea0c0258c1f016bff4212a87/docs/LOCAL-VALIDATION.md).

An isolated native rehearsal worker needs at least 15 GiB available (`f_bavail`
times fragment size) on **every** monitored filesystem at cold admission, with
the share of unavailable bytes and inode use both at most 85%. Budget additional
space for the operating system, images, builds, uploads and validation artifacts.
An 8 GiB-total guest cannot demonstrate admitted cold bootstrap. Keep the
reviewed thresholds and deadlines. Storage changes and machine provisioning
require separate authorization.

Verify actual writable backing on classic `overlay2` and containerd `overlayfs`,
including a separate snapshotter filesystem, and fail-closed handling for
unsupported or uncertain layouts. Verify export identity across controller or
proxy recreation and host restart. Observe timer timing, cold bootstrap with
`CI_FLEET_MIN_RUNNERS=0` and no runners, stale-sample blocking, and recovery to
local `ready` after pressure and active-job completion.
Test blocked offers on idle and prewarmed workers, and repeat concurrent
workspace, build and upload growth and runner churn to measure reserve adequacy.
Verify exact source and both images, supported manager/runtime order,
installation and recovery, and completion and scoped cleanup after success,
failure, cancellation and timeout. Keep ordinary-CI configuration access
read-only and long-lived credentials isolated from CI jobs and fixtures. Follow
the [manager and rollback guidance](UPDATING.md#sampled-disk-pressure-admission-and-readiness).

## Run the complete suite

Replace all SHA placeholders and use a new external output directory:

```bash
sudo python3 -I /trusted/template/scripts/local_validate.py \
  --repository /work/config --repository-name OWNER/REPOSITORY \
  --source SOURCE_SHA --base BASE_SHA --main MAIN_SHA \
  --policy-repository /trusted/ci-fleet --policy REVIEWED_ENGINE_VALIDATOR_SHA \
  --output /results/new-dir
```

`--output` must name a new directory outside every Git worktree and Git storage
path, including the source, trusted template suite and engine-policy repositories.
An ignored artifact directory inside any of these repositories is rejected.
Subdirectories and symlink aliases do not bypass this boundary. Bare input
repositories are allowed, but output must remain outside their storage too.

If Git cannot identify the output location, check the enclosing directories
for broken `.git` markers and run again with a new, external path.

`--repository-name` is the actual operator-selected owner/repository identity,
not a value inferred from candidate files or its remote. Only
`RandomDevelopment/ci-fleet-config-template` selects fictional upstream
fixtures. Never supply that identity for an adopter. The suite preserves the
public fixture's origin identity in isolated checkouts so upstream-only tests
do not silently disappear after cloning from a local path. Fictional upstream
reference configurations use non-strict validation for pin/image updates.
Strict adopters require managed-image target-evidence promotion. Both modes
retain reporting/network predecessor and evidence checks when configured.
Initialized adopters must pass
strict validation, including transition checks against committed prior fleet,
active evidence and next-engine evidence when a prior integrated state exists.

If no prior integrated state exists, explicitly pass
`--base 0000000000000000000000000000000000000000`. This assertion applies even
when an imported source commit has parents. The report records
`prior_state_absent: true`. Conventional-commit and committed-secret checks
cover the complete source and original reviewed histories. The configuration
adapter uses an empty prior controller set and supplies no previous active or
next-engine evidence; current-state and current-evidence checks still run.
Do not use this sentinel to omit an existing integrated state or its evidence.
Every nonzero base must contain a committed `fleet.json` and pass the usual
ancestry and transition checks. Both policy stages reject a missing file or
a directory named `fleet.json`.

If you omit `--reviewed-head`, the launcher uses `--source` as the reviewed
head. Passing `--reviewed-head ""` fails validation.

When validating an applied merge or squash commit, add
`--reviewed-head ORIGINAL_PR_HEAD_SHA`. Set `--source` to the applied commit
and, when prior integrated state exists, `--base` to its first parent.
The reviewed and applied trees must match. Both histories are scanned,
including secrets added and then removed before a
squash. A result for the original PR head alone does not validate the applied
commit. `--main` identifies the mainline context explicitly. For a PR run, use
the actual target/base commit, including when the source comes from a fork.
For a main-branch push, use the source commit. To validate a PR title locally,
pass `--pr-title "$PR_TITLE"` as one quoted argument.

The full suite always runs the independently pinned engine's secret scanner.
When its bytes match the reviewed suite's scanner, the suite scans one range
per distinct head. For other pins it scans each distinct commit with
`--commit` for compatibility with older engines. The report lists each commit
once, including the selected head even for an empty range.

The baseline engine at `840fb9be` scans content but lacks the case-insensitive
`.keystore` filename rule. A file removed before the final tree can escape
that name check. For full history coverage, independently review an engine
scanner with the rule introduced in `16880ad08ee0c62512101e4e9ee08b4e1de40a86`.
Changing the standalone scanner alone leaves the selected engine unchanged.

The fallback covers older engine scanners. Independently review a suite pin
whose tests trace Git inside the scanner's Git subprocess and include both
shell and Python scripts in launcher fixtures. Older suites that rely on
inherited `GIT_TRACE` or Python-only fixtures fail against this launcher.

You can extract `scripts/scan_committed_secrets.py` as a single file and run
it with `--repository PATH --commit-range BASE..HEAD`. Supply full commit SHAs.
Range scans require complete history, including a single head passed to
`--commit-range`. Use `--commit SHA` to inspect just one tree in a shallow clone.
Both options require commit objects.
It ignores inherited Git settings, replacement refs, grafts and global or
system configuration. It checks every path in every proposed tree through one
Git batch reader and caches matching line numbers for up to 1,024 blob IDs
per invocation.

Git ignore rules help prevent accidental staging. The validators independently
reject `.env.example`, `host.env` and case variants even when Git lists them.
Keep credentials out of every file, including files with permitted names.

The syntax stage lists tracked files recursively under `scripts/`. Bash parses
each `.sh` file separately, ShellCheck checks all of them and Python compiles
every `.py` file in isolated mode. A failed listing or an empty set of either
file type fails validation.

Choose a reviewed suite that supports the [managed-image migration](MANAGED-IMAGES.md).
For established adopters, both the engine and the template check transitions
against the committed predecessor. Each receives current and previous active
and pending evidence when present. Use a reviewed engine that supports both
pending evidence arguments. A candidate cannot supply its own trusted validator.

The [pinned runner](../scripts/run_candidate_tests.py) runs the trusted
inventory first. A changed test needs a new ID to run as a supplemental
case under an older pin. Reusing an ID leaves the pinned definition in effect.
For adopters, the public fixtures cover upstream comparisons. Candidate
deployer metadata must still match the independently reviewed deployer.
The updated runner takes the Docker policy example and notices from upstream
candidates and checks workflow references in the source checkout. It keeps
private configuration out of the public fixture. The upstream probe runs the
candidate compatibility checker separately after the trusted checker.
Use an independently reviewed suite that includes these tests and matches
the standalone initializer and validator digests.

For paired adopter checks, read the combined stage log in the report.
It includes the public run, candidate run and driver diagnostics after
cleanup. Both runs must pass. The temporary child logs disappear with the
worker. Every stage must finish with no skipped tests.

## Results, failures and cleanup

Early platform or host-admission failures, and invalid output locations, produce
a nonzero exit and a diagnostic on stderr without creating an output directory
or report. After admission and output validation succeed, the new output
directory contains `result.json` and logs for checks that opened a log file.
A failure during checkout or stage setup can leave a failed check without
a log or digest. Inspect the report error and preserve the whole directory.
The report records source, original reviewed head, tree,
base, whether prior integrated state is absent, main, engine-policy revision,
suite revision/tree, tool versions, timestamps, results, expected skips and
log SHA-256 digests. The suite ID is
`ci-fleet-config-standalone-v2`; the profile is `full`.

Only a completed report with `status: passed` and a successful process exit is
a completed developer result. Nonzero exits, missing or incomplete reports,
missing tools, timeouts and unexpected skips are failures or incomplete work.
Do not infer success from the last visible test line. A change to source,
reviewed head, tree, base, main, PR title, engine policy or suite invalidates prior
results. Re-run against the new identities.

For checkout errors, inspect the named file, mode, symlink and Git metadata
in the [stage manifest checks](../scripts/local_validate.py). Keep symlink
targets within the same checkout and outside `.git`, even for dangling links.
The suite restores separate verified copies for each stage. It filters
inherited Git settings and disables object replacement and grafts.

Each command has a default 180-second timeout, adjustable with `--timeout`.
The shared executor starts a unique system-manager transient service per command.
PID 1 tracks the entire cgroup, including detached and double-fork children, and
enforces the deadline. When the command's recorded main process exits, the
trusted client asks the manager to stop its cgroup. Cgroup lifetime keeps
cleanup helpers alive through the 60-second stop grace, even if a shell exits
before its child. Forced termination fails the check.

Success requires a protected manager receipt, a successful command result and
an empty cgroup before another stage begins. Missing receipts, cancellation,
timeout and incomplete cleanup fail validation. There are no Python process-tree
walks, pidfds or child subreapers in this repository. Manager failure or uncertain
cleanup requires discarding the worker. Killing the launcher leaves PID 1's
deadline in place, but cannot produce accepted completion evidence.

Export the one complete result directory once to durable storage outside the
worker, verify its report and every recorded log hash there, and use that bundle
for review and signing. Interrupted execution or export cannot authorize host
application. GitHub artifact uploads are optional. Rebuild a lost worker from
its reviewed prerequisites and rerun the exact pinned inputs. No machine backup
or persistent validator service is required. This suite creates no Docker
resources and does not use global pruning.

Fresh stage checkouts prevent a stage from persistently substituting source or
pinned scripts for later stages. These checks are not a sandbox against a
hostile root user or transient tampering that a program restores within its own
stage. Independently review candidate code and the complete harness, supervise
execution on the disposable machine, and keep the signing authority separate.
The authority must independently verify the actual suite revision/tree and
engine identity before signing.

## Optional hosted convenience

Hosted validation defaults off. Check `.github/workflows/validate.yml`
for triggers, permissions and job limits. The `hosted-validation` check runs
the full suite. Title-only edits run `hosted-title-validation`, which produces
no suite report. A description edit starts neither job. Neither check
satisfies a required `validate` context.

1. Independently review a suite commit from `RandomDevelopment/ci-fleet-config-template`
   and a compatible validator commit from `RandomDevelopment/ci-fleet`.
2. In repository Settings, Secrets and variables, Actions, Variables, set
   `CI_FLEET_SUITE_REVISION` to the reviewed standalone commit,
   `CI_FLEET_VALIDATOR_REVISION` to the reviewed engine commit, and
   `CI_FLEET_HOSTED_VALIDATION` to the literal `true`.
3. Inspect `result.json` from an open PR or main push. Verify the source, base,
   suite revision and tree, and independent engine policy. The public template
   needs no private runner access. Review a compatible suite pin whenever
   the workflow contract changes.

The optional complete developer-acceptance job has a 20-minute limit. This is
a slower class than ordinary task-matrix CI. Complete source validation measured
314 seconds on the disposable worker before hosted setup, and root-launcher
fixtures in the private adopter alone exceeded 300 seconds. Enabling the job
can consume up to 20 hosted minutes per run. Return it to five minutes only
after setup and complete coverage reliably fit the four-minute payload budget.
Ordinary task jobs retain their five-minute ceiling.

Use your available hosted allowance or paid capacity if desired. Hosted
availability and billing never determine whether the local command can run.
Set the flag to `false` or remove it to stop hosted runs. A candidate can
omit `.github/workflows/validate.yml` when the trusted suite retains its
workflow fixture and runs the local availability check. Keep the trusted
copy until a reviewed replacement fixture exists. Keep application workflows
and the separate updater workflow. Updater tests read its file even when
the updater has no token and does no work.

The hosted workflow runs the independently pinned suite as a developer
convenience. Replacing the candidate's entry point cannot change that driver.
Its result is not independently trusted signed evidence. Enabling it does not
create a required check. Existing branch protections and host
policies continue to apply until the separately authorized
[cutover and rollback](UPDATING.md#local-validation-and-hosted-cutover).
A skipped, failed or unavailable hosted job must never be relabeled as passing.

The flag does not change ordinary application Actions scheduling, fleet task
matrices, capacity, routing or self-hosted CI. It also does not enable, disable
or authorize the repository-writing template updater. See its
[separate requirements](UPDATING.md#weekly-template-update-prs).

## Developer results and trusted host acceptance

The core local-evidence contract merged through
[ci-fleet PR #137](https://github.com/RandomDevelopment/ci-fleet/pull/137) at
`67beabbddaad73c19f15bc3baa227779bc88dc96`. The
[complete engine run 6](https://github.com/RandomDevelopment/ci-fleet/issues/135#issuecomment-6200457374)
passed all eight stages outside Actions on reviewed source and policy
`a8552da5c902c54c0d78b19e6f093e2e96482f62`, with `expected_skips: []`.
That engine result does not replace this complete standalone suite.
The standalone executor pin is
`c51844cf05f7a9f647322f4b7cbbb6379f40ad5d`. The historical Git/output helpers retain their reviewed implementation provenance at
`96f277b3a75f3d2bef3c04ceb7b3c8778b8998c2`.
Core availability and functional suite results establish no template release,
private engine promotion or signed operational acceptance.

After independent review of the complete standalone suite, policy-v2 host
acceptance still needs a separate operator signing authority. That authority
must verify the approved suite revision/tree,
independent engine validator, complete required-check set, identities and logs
before signing. Candidate code cannot waive the independently selected policy.
Do not turn an arbitrary candidate-produced report into trusted evidence merely
by signing it. Keep private signing keys off execution machines.

The signed contract binds repository and PR identity, original reviewed head,
applied source, base, tree, policy digest, required checks, expiry and log
digests. The authority must match the report's repository identity to the real
target, require strict-adopter fixture mode for an adopter, and retain the
independently checked suite identity.
Policy-v2 adoption requires the `configuration_local_validation` capability in
the executing manager, candidate engine and checkpoint manager. Review their
compatibility and test recovery with Actions unavailable before activation.
Existing policy-v1 hosts continue requiring their Actions evidence. Adding
hosted requirements to policy v2 is a separate explicit operator choice.

This documentation provisions no keys, credentials, policies or settings. Host
acceptance, recovery testing, release publication and private-adopter rollout
remain separately authorized steps.

## Check a selective v1.0.0 adoption

Some configurations kept the v1.0.0 release record and imported individual
fixes. Use this supplemental check when they lack the complete updater or
candidate harness. Select the suite and the two Git identities independently
of the proposed changes. Use a clean, protected, complete local repository
with its actual integrated predecessor. A bare clone also works.

```bash
python3 -I /trusted/template/scripts/check_selective_adopter.py \
  --repository "$repository" --source "$source" --base "$base"
```

The [selective check](../scripts/check_selective_adopter.py) accepts only
the original v1.0.0 tag record and the exact
[compatibility file](../examples/selective-v1/template-compatibility.json).
It verifies both commits, the strict fleet transition, active and optional
pending evidence, and the source tree's file names. Each commit must supply
regular files for the release record, compatibility file, fleet and active
evidence. For first integration only, pass forty zeroes as the base. This
uses an empty predecessor. A missing file on a real predecessor fails.

Run the command from a reviewed template with Python 3.11 or later and Git.
It reads committed blobs and executes only the trusted suite. It does not
test candidate implementations or establish trusted release provenance.
Keep the existing private regression inventory, scanner, initializer, delivery
checks and rollout suite. Keep the deployment boundary at its reviewed version.
For a full import run the complete suite, including the derived checks.
No missing file automatically selects the partial path.

For an isolated ordinary task, use the configuration bundle example from
an independently pinned ci-fleet revision that contains it. The packager
takes the reviewed template commit separately. Keep the package private
because it contains committed history. Compare results against the same
inputs before changing any required workflow. Delete the package after use.
