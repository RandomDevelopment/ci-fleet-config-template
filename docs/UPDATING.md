# Keeping a private configuration repository up to date

Use this guide for an existing private configuration repository. For a new
repository and controller, follow the [fresh-install path](../README.md#install-your-first-ci-controller).

## Start from your baseline

Check your committed `TEMPLATE_RELEASE`, `template-compatibility.json` and
`fleet.json`. For an installed controller, also verify its applied
configuration, runtime engine and executing manager before planning host work.

| Existing baseline | Start here |
| --- | --- |
| Published `v1.0.0` | Verify the [published v1.0.0 record](RELEASE.md#published-v100-release) and use the [verified release import](#github-template-repositories-have-no-fork-ancestry) for a published target. |
| Published `v1.1.0` | Verify the [published v1.1.0 record](RELEASE.md#published-v110-release). Review the [development contract](RELEASE.md#unreleased-v120-preparation) before selecting its [immutable revision](#import-an-unpublished-reviewed-revision). An image-free fleet needs the separate bootstrap below before activating managed images. |
| Untagged snapshot or unknown template provenance | Identify the exact reviewed snapshot from your initial import and repository history. Use the [immutable revision procedure](#import-an-unpublished-reviewed-revision) for an untagged target and the [ownership map](#import-ownership-for-engine-specification-updates) for local changes. Record only release tags you have verified. |
| Existing controller without `managed_images` | Follow [image-free manager bootstrap](MANAGED-IMAGES.md#upgrade-an-image-free-adopter). Preserve incumbent and pending evidence through staging and activation. |
| Existing controller with `managed_images` | Follow the [two-commit engine upgrade](#upgrade-an-image-enforced-controller) and review [manager recovery outcomes](#engine-manager-upgrades-and-recovery-outcomes) before applying it. |

The first three rows identify your template import path. If your baseline uses
deployment boundary v1 and your target uses v2, apply the
[manual compatibility review](#deployment-boundary-v1-to-v2) before importing.
For an existing v2 baseline, follow the
[verified-stop update](#verified-stop-rollback-for-staging) before adopting
the new deployer pin. For a staging HTTP workload, see
[host-local HTTP ingress](#host-local-http-ingress-for-staging).
Use the last two rows for controller rollout after accepting the matching
template specification.
For validation policy changes, use [hosted cutover and rollback](#local-validation-and-hosted-cutover).
For recurring published updates, see [weekly update PRs](#weekly-template-update-prs).

## Which version are you changing?

| Version | Where to look | What it governs |
| --- | --- | --- |
| Fleet schema | `fleet.json` sets `schema_version`, currently `3` | The configuration fields understood by the engine and validator. A version change needs [explicit migration tooling](#schema-migrations-are-explicit-tooling). |
| Deployment policy boundary | `template-compatibility.json` records `deployment_policy_boundary` | V1 covers ordinary CI. V2 adds a separate staging-deployer contract with protected host-local policy. Boundary adoption leaves the fleet schema at v3 and still needs manual review. |
| Template release | `TEMPLATE_RELEASE` records a published tag and its reviewed object ID | The snapshot of scripts, validators, examples and docs copied into the private repository. The published and prepared snapshots are listed in [release records](RELEASE.md). |

Controller `engine_ref` selects a full ci-fleet commit SHA. The staging
deployer has its own independent core pin.

## Template releases are versioned

This template publishes tagged releases. Record the release you started
from **in versioned repository data** — a `TEMPLATE_RELEASE` file at the
repository root containing the tag name and its reviewed 40-hex object
ID, one per line — and review release notes when updating. Keeping the
reviewed object ID in Git means every clone and every maintainer shares
the same rewrite-detection baseline; a local-only ref cannot do that.
Treat template files as vendored code: update them deliberately, not
casually.

The initial [`v1.0.0` release](https://github.com/RandomDevelopment/ci-fleet-config-template/releases/tag/v1.0.0) was published on September 2, 2026. Its annotated tag object is `0e54aaa09d0565ce103035f213953639fc068a73`, peeling to template commit `cf4a4d143540e0c70e1f301061038bbf95f04398`. See [release evidence and the historical preparation record](RELEASE.md). `template-compatibility.json` records the historical preparation state committed before publication. Keep that record and the released commit unchanged. Verify the tag object using the procedure below before adopting it.

If a published release is wrong, leave its tag object untouched, publish a new higher tag, and mark the old release as superseded. Never retarget or recreate an existing release tag.

## GitHub template repositories have no fork ancestry

A repository created with GitHub's "Use this template" button is **not**
a fork: it has no git ancestry link to the template, so
`git pull upstream` does not work and GitHub will never offer sync PRs.
Updating is an explicit operation:

1. Start from a clean tree — no uncommitted or unstaged changes,
   especially to `fleet.json`, `engine-rollout-evidence.json`, or the optional
   `next-engine-rollout-evidence.json`; the
   procedure restores adopter-owned files from the recorded pre-merge
   commit and would silently discard an uncommitted edit. Then add the
   template as a remote and fetch its tags into that remote's tracking
   namespace. `--no-tags` prevents Git from also creating adopter-visible
   tags. A retargeted upstream tag
   updates a `refs/remotes/*` ref silently, so verify the reviewed
   object ID yourself before using any previously fetched tag ref:

   ```bash
   # Hard stop on any uncommitted state; a dirty tree would be silently
   # overwritten by the adopter-owned state restore below.
   test -z "$(git status --porcelain)" || { echo "clean the tree first" >&2; exit 1; }
   # one-time setup; on later runs require the existing remote to be the
   # template, not an unrelated remote that happens to share the name:
   if ! git remote get-url template 2>/dev/null; then
     git remote add template https://github.com/RandomDevelopment/ci-fleet-config-template.git
   fi
   test "$(git remote get-url template)" = \
     "https://github.com/RandomDevelopment/ci-fleet-config-template.git" || \
     { echo "remote 'template' points elsewhere; refusing to continue" >&2; exit 1; }

   # Capture the tag as data and constrain its format. Never interpolate
   # an unvalidated tag into shell commands: Git permits metacharacters
   # in tag names, which would execute before the release is reviewed.
   # Replace this placeholder with the reviewed release tag, such as v1.1.0.
   NEW_TAG=REPLACE_WITH_REVIEWED_TAG
   [[ "$NEW_TAG" =~ ^[0-9A-Za-z][0-9A-Za-z._/-]{0,127}$ ]] || exit 1

   # The trusted baseline is the committed TEMPLATE_RELEASE file, shared
   # by every clone. For v1.0.0 and v1.1.0, always use their published object
   # IDs, including on a first import with no matching TEMPLATE_RELEASE entry. Fetch
   # into a temporary ref and compare before trusting it.
   PRIOR_TAG_OID="$(awk -v t="$NEW_TAG" '$1 == t {print $2}' TEMPLATE_RELEASE 2>/dev/null || true)"
   if [ "$NEW_TAG" = v1.0.0 ]; then
     PRIOR_TAG_OID=0e54aaa09d0565ce103035f213953639fc068a73
   fi
   if [ "$NEW_TAG" = v1.1.0 ]; then
     PRIOR_TAG_OID=a963f867ca5f9a968d7cb57088870e7cd8f5824e
   fi
   git update-ref -d refs/tmp/template-tag-check 2>/dev/null || true
   if ! git fetch --no-tags template "refs/tags/$NEW_TAG:refs/tmp/template-tag-check"; then
     echo "tag $NEW_TAG not found upstream" >&2; exit 1
   fi
   # Compare the raw tag object (catches re-signing/message rewrites of
   # annotated tags that still point at the same commit); peel separately
   # for the merge source, which must be a commit.
   NEW_TAG_OID="$(git rev-parse refs/tmp/template-tag-check)"
   MERGE_SOURCE="$(git rev-parse 'refs/tmp/template-tag-check^{commit}')"
   if [ -n "$PRIOR_TAG_OID" ] && [ "$NEW_TAG_OID" != "$PRIOR_TAG_OID" ]; then
     # Fail closed: do not promote the rewritten tag; stop and review upstream.
     git update-ref -d refs/tmp/template-tag-check
     echo "template tag $NEW_TAG was rewritten upstream; refusing to use it" >&2
     exit 1
   fi
   git update-ref -d refs/tmp/template-tag-check
   ```

2. Record the adopter commit, then merge the target template release
   without committing. The explicit unrelated-history flag is required
   on the first update and harmless after the first merge establishes
   common ancestry:

   ```bash
   ADOPTER_HEAD="$(git rev-parse HEAD)"
   git merge --no-ff --no-commit --allow-unrelated-histories \
     "$MERGE_SOURCE"
   ```

   If Git reports conflicts, leave the merge in progress and continue.
   Whether or not it conflicted, restore the adopter-owned configuration
   from the recorded pre-merge commit. Preserve rollout evidence from that
   commit when it exists; otherwise keep the evidence introduced by the new
   template release. Then resolve and stage every other conflict:

   ```bash
   git restore --source="$ADOPTER_HEAD" --staged --worktree -- fleet.json
   if git cat-file -e "$ADOPTER_HEAD:engine-rollout-evidence.json" 2>/dev/null; then
     git restore --source="$ADOPTER_HEAD" --staged --worktree -- engine-rollout-evidence.json
   fi
   if git cat-file -e "$ADOPTER_HEAD:next-engine-rollout-evidence.json" 2>/dev/null; then
     git restore --source="$ADOPTER_HEAD" --staged --worktree -- next-engine-rollout-evidence.json
   fi
   git status --short
   ```

   If the release keeps the same `schema_version`, prove the adopter-owned
   configuration and rollout evidence still have no staged changes:

   ```bash
   git diff --cached --exit-code "$ADOPTER_HEAD" -- fleet.json
   if git cat-file -e "$ADOPTER_HEAD:engine-rollout-evidence.json" 2>/dev/null; then
     git diff --cached --exit-code "$ADOPTER_HEAD" -- engine-rollout-evidence.json
   else
     git diff --cached --exit-code "$MERGE_SOURCE" -- engine-rollout-evidence.json
   fi
   if git cat-file -e "$ADOPTER_HEAD:next-engine-rollout-evidence.json" 2>/dev/null; then
     git diff --cached --exit-code "$ADOPTER_HEAD" -- next-engine-rollout-evidence.json
   fi
   ```

3. Review the complete staged result — including any changes the merge
   brings to `scripts/validate.sh`, the validator, or migration sources —
   **before** executing anything the merge introduced. An erroneous or
   compromised release must never run code in your environment
   unreviewed:

   ```bash
   git diff --cached
   git status --short
   ```

   If the release changes `schema_version`, run the now-reviewed target
   release's migration tooling while this template merge is still
   pending, then stage and review the mechanical `fleet.json` migration.
4. Validate, record the reviewed release in `TEMPLATE_RELEASE` (the
   verified tag and object ID), and commit:

   ```bash
   ./scripts/validate.sh --strict
   printf '%s %s\n' "$NEW_TAG" "$NEW_TAG_OID" >> TEMPLATE_RELEASE
   git add TEMPLATE_RELEASE
   git commit
   ```

   Run the [complete local suite](LOCAL-VALIDATION.md) against the committed
   result, using the recorded pre-merge adopter commit as the base. Include the
   original reviewed head when validating an applied merge or squash commit.
   The focused strict check above does not replace this exact-source result.
   Preserve existing required checks until the deliberate cutover below.

   Do not cherry-pick or format-patch a tag range: either can omit
   intermediate or merge-result changes.

### Import an unpublished reviewed revision

Use this procedure only for reviewed support not yet included in a published release.
The tag procedure above cannot import unpublished changes. To adopt them
before publication, review a full immutable template commit and its complete
diff against your existing vendored files. Record that source SHA and the
documentation impact in the adopter PR. Preserve `TEMPLATE_RELEASE` exactly;
an unpublished commit is not a new release identity and the weekly updater
continues to use the last reviewed published baseline.

Use Bash from a clean adopter checkout. Configure and verify the `template`
remote as in step 1 above. Replace the placeholder with the reviewed full SHA:

```bash
test -z "$(git status --porcelain)" || { echo "clean the tree first" >&2; exit 1; }
REVIEWED_TEMPLATE_COMMIT=REPLACE_WITH_REVIEWED_FULL_TEMPLATE_SHA
[[ "$REVIEWED_TEMPLATE_COMMIT" =~ ^[0-9a-f]{40}$ ]] || exit 1
test "$(git remote get-url template)" = \
  "https://github.com/RandomDevelopment/ci-fleet-config-template.git" || exit 1
git fetch --no-tags template "$REVIEWED_TEMPLATE_COMMIT" || exit 1
MERGE_SOURCE="$(git rev-parse 'FETCH_HEAD^{commit}')"
test "$MERGE_SOURCE" = "$REVIEWED_TEMPLATE_COMMIT" || exit 1
ADOPTER_HEAD="$(git rev-parse HEAD)"
git merge --no-ff --no-commit --allow-unrelated-histories "$MERGE_SOURCE"
```

Continue only after a successful merge or ordinary merge conflicts. Stop on
other Git errors. Preserve these adopter-owned paths, including their absence.
Add your extra owned delivery files and customized workflows to the array
before running it. Use the same ownership list as `.github/template-updater.json`
when that file exists; do not replace application delivery workflows with the
template's workflows.

```bash
ADOPTER_PATHS=(fleet.json engine-rollout-evidence.json next-engine-rollout-evidence.json
  TEMPLATE_RELEASE .github/template-updater.json)
for path in "${ADOPTER_PATHS[@]}"; do
  if git cat-file -e "$ADOPTER_HEAD:$path" 2>/dev/null; then
    git restore --source="$ADOPTER_HEAD" --staged --worktree -- "$path" || exit 1
  else
    git rm -r -f --ignore-unmatch -- "$path" || exit 1
  fi
done
git diff --cached --exit-code "$ADOPTER_HEAD" -- "${ADOPTER_PATHS[@]}" || exit 1
git diff --cached
git status --short
```

Resolve and stage every remaining conflict. Review all imported scripts,
workflows, schema and compatibility changes before executing them. An older
adopter with no active evidence file may need a separately reviewed empty
schema-version-1 evidence record before validation. Do not copy capability
attestations from another controller. Run the reviewed policy/updater tests,
`./scripts/validate.sh --strict`, and
`python3 scripts/test_core_compatibility.py`, then commit the reviewed merge:

```bash
git status --short
git commit
```

Open an adopter PR recording the reviewed template SHA and documentation impact.
Require a complete exact-head local result, independent review and every check
still required by the current policy before merging. This import changes
repository support only; engine selection, host activation and production
approval remain separate steps.

## Local validation and hosted cutover

Complete local validation needs no GitHub Actions execution or hosted allowance.
Use the [complete command](LOCAL-VALIDATION.md) from a clean independently
reviewed template checkout with a separately pinned engine validator. Commit
the reviewed update first, then validate the exact source/base identities. Keep
the full logs and result in a new directory outside every Git worktree and Git
storage path. Ignored directories within source, suite or engine repositories,
including subdirectories and symlink aliases, are rejected before output
creation. Changing a source, base, reviewed head, suite or engine-policy identity
requires another run.
The pinned suite owns the required policy, updater, release, harness and workflow test
inventories. Candidate programs, workflows and upstream release/setup documents
are inputs to those trusted tests. Candidate-added IDs run afterward as
supplemental coverage and cannot replace required definitions. The mapped
runner requires unique planned IDs and matching execution counts. Actual skips
fail validation. An absent optional
workflow receives a pinned local-availability check; initialized adopters also
retain the complete trusted public workflow corpus. Review candidate-added
tests with the other candidate programs before execution.
Pinned caller, executor-binding and candidate-runner definitions exercise the candidate
harness programs once in both modes. The outer driver, installed core executor
and runner self-test workflow resources remain trusted; removed candidate workflows stay
absent.
Adopter policy, updater and release-update stages run their complete public and
candidate checks concurrently in separate fixtures through the pinned runner.
Stages remain sequential, and either failure fails the stage. Ordered combined
logs include output through supervised cleanup, even after cancellation or timeout;
child logs are temporary scratch inputs to the authoritative combined log.
Run under operator supervision on a disposable Linux execution machine with
systemd 255 or newer, cgroup v2, Python 3.11 or newer and the exact shared
executor installed through the preparation command in the local-validation guide.
Run the trusted launcher as root; ordinary stages run unprivileged with
read-only trusted inputs.
The suite verifies its seeds and fresh source, engine-policy and trusted-suite
checkouts for each stage. Initial SHA-only fetches include the selected ancestry
without unrelated branches or tags. Effective origin/main metadata is fixed
before seed manifests; stages receive independent copies preserving modes and
symlinks, without hardlinks or repeated fetches. Pre/post manifest checks and
complete cleanup remain in force. Git identity checks read stored
objects with replacement refs and grafts disabled. Orchestration and stage environments filter all
inherited or supplied `GIT_*` settings, then apply fixed trusted controls.
Nested updater fixtures retain their deliberate private-index override.
Each command uses the shared systemd executor. PID 1 owns its cgroup and
cleanup deadline, including `setsid`, double-fork and cleanup-helper children.
A missing manager receipt, forced termination or incomplete cgroup cleanup
fails validation. See [cleanup limits](LOCAL-VALIDATION.md#results-failures-and-cleanup)
for manager failures and lost workers. Export one verified result bundle to
durable storage before discarding the worker. Keep signing separate and do not
claim a sandbox against hostile root fixtures or same-stage transient tampering.

The development ordinary-CI compatibility pin is
`840fb9be8a1c69404a5eebcf17855eff13c6c928`. Public examples use that engine
with fictional image scalars. Immutable release records remain unchanged. The local-evidence contract merged
through [ci-fleet PR #137](https://github.com/RandomDevelopment/ci-fleet/pull/137)
at `67beabbddaad73c19f15bc3baa227779bc88dc96`, with
[complete engine validation outside Actions](https://github.com/RandomDevelopment/ci-fleet/issues/135#issuecomment-6200457374).
This template now targets that newer engine contract. The independently pinned
complete suite and signed host acceptance remain separate requirements.

For an existing repository, migrate in this order:

1. Inventory required branch checks and host approval policy, including any
   dependency on the required `validate` context. Keep that path operating while
   importing and reviewing the complete local suite. Application workflows and
   self-hosted fleet routing stay unchanged. The optional job reports only
   `hosted-validation`; it cannot replace or satisfy `validate`. If the old
   producer is removed before an authorized policy migration, the existing
   required `validate` check must continue blocking the merge.
2. Compare complete local coverage and exact identities with the existing
   path. Exercise an unconfigured hosted flag, `true`, then `false`, removal
   of the optional workflow, and Actions unavailable or quota-blocked. Every
   state must retain complete local validation. A failed or skipped hosted run
   remains failed or skipped; it is not local proof.
3. Confirm a compatible merged supporting engine and independently review the
   complete standalone suite before proposing trusted host acceptance. Stage
   compatible executing, candidate and checkpoint managers advertising
   `configuration_local_validation`. Preserve optional-capability staging and
   any separate image-enforcement bootstrap requirements.
4. With separate operator authorization, configure the independent signing
   authority and policy-v2 required suite/checks. Verify the approved suite
   revision/tree as well as the pinned engine, repository/PR/head/base/tree,
   report completeness, expiry and log digests. Independently verify actual
   suite and engine identities; a report alone does not establish them. Keep
   signing keys off execution machines. Prove rejection of forged, stale,
   mismatched, tampered or incomplete evidence, and prove compatible recovery
   with Actions unavailable.
5. Only after coverage and recovery acceptance, deliberately migrate the
   applicable branch-protection and host policies. Remove the old hosted
   requirement explicitly if choosing local-only acceptance. Do not wait for a
   missing or skipped required check to pass, and do not bypass a still-active
   gate. Opting into hosted convenience alone creates no required check.

Repository Actions variables control only the optional configuration workflow.
Set `CI_FLEET_HOSTED_VALIDATION=true` and independently pin both
`CI_FLEET_VALIDATOR_REVISION` and `CI_FLEET_SUITE_REVISION` to opt in.
The engine pin selects the validator; the compatible suite pin selects a full
reviewed commit in the fixed public `RandomDevelopment/ci-fleet-config-template`
repository. The workflow executes that trusted suite with the separate
candidate checkout as its source input. Missing or malformed pins fail before
checkout. Set the flag to `false`, delete it, or remove
`.github/workflows/validate.yml` to stop hosted execution after any
necessary policy migration. Description-only PR edits start no validation job.
Title-only edits use the five-minute `hosted-title-validation` check; base-branch
edits still run the complete suite. A title-only check provides no full-suite
result. Use an independently reviewed suite pin compatible with this workflow;
older pinned workflow tests enforce the older contract.
A repository may explicitly retain hosted evidence
as an additional requirement. Existing policy-v1 hosts continue needing Actions
until an authorized compatible policy-v2 migration.

Before cutover, retain the reviewed workflow, validator/suite identities,
host-local policy and checkpoint or documented reinstall procedure appropriate
to the host's failure boundary. Test the intended rollback without Actions.
If local validation fails, fix the failure and rerun; do not remove checks to
make the report pass. If recovery requires restoring the prior hosted-required
policy, restore a compatible manager and the reviewed workflow/variables before
relying on it, and confirm hosted execution is actually available. A hosted
outage can leave that old path blocked. Keep the host on its last accepted
configuration until the reviewed recovery procedure succeeds.

The updater has a separate unchanged write gate. Its current automatic and CLI
paths require classic branch protection with a required `validate` status. A
passing or skipped `hosted-validation` job cannot satisfy it. A local-only
cutover can therefore stop the updater. Use the verified manual
release import in this guide instead; do not weaken the updater's protections
to force it to run. This migration changes no settings, keys, private pins or
live host by itself.

## Validation is pinned to immutable releases

Controller `engine_ref` values and any reusable workflow references must
be full reviewed commit SHAs, not moving tags or branches. When you
update the pinned engine, resolve the exact merge commit on the engine's
default branch, review it, and pin that 40-hex SHA.

One limitation to understand: `./scripts/validate.sh --strict` runs the
validator **vendored in your repository**, so it verifies that
`engine_ref` is a well-formed 40-hex SHA but does not fetch that commit
or check it against the engine's actual contract. When you adopt a new
engine release whose `schema_version` is unchanged, update the vendored
schema/validator from the matching reviewed template release or immutable
template revision in the same change so validation actually exercises the
pinned contract. Releases that introduce a new `schema_version` are the
exception: import the new schema/validator in phase 2 of the two-phase
rollout below, after every deployed controller runs the new engine.

The complete local suite adds an independent pinned engine-policy check and a
trusted template validator with the standalone safety rules. Its explicit
policy revision does not change controller `engine_ref`, establish engine
activation or make an unmerged engine a released compatibility baseline.

Migration programs use `scripts/migrate-v<old>-to-v<new>.py`. Release notes name the exact path. If a release changes `schema_version` but does not ship that named program, stop the update.

## Import ownership for engine specification updates

The delivery order is engine acceptance, actual reviewed template update, adopter
import from that exact template revision, then authorized deployment. An issue,
prepared branch or host-local edit does not complete either repository step.
Until engine acceptance establishes the final merged identity, preparation must
not select an unmerged engine or claim a final compatibility pin.

Use the [unpublished reviewed revision procedure](#import-an-unpublished-reviewed-revision)
when no supporting template release exists. Record the full reviewed template
SHA and its engine contract in the adopter PR. Preserve `TEMPLATE_RELEASE` and
historical compatibility records exactly; a source import is not a release.
Apply this ownership map before merging, and add actual customized paths to
`ADOPTER_PATHS` in that procedure:

| Paths | Import action |
| --- | --- |
| `fleet.schema.json`, `scripts/validate.py`, `scripts/init.py` | Merge the complete reviewed contract by hunk. Keep private rejection checks, initializer defaults, real-predecessor validation and all active/pending inputs. Verify parity with the selected engine. |
| `README.md`, `AGENTS.md`, `docs/MANAGED-IMAGES.md`, `docs/UPDATING.md` | Merge specification and operator guidance while retaining adopter-specific procedures and historical evidence. Record the exact source revision and documentation impact. |
| `scripts/local_validate.py`, `scripts/run_candidate_tests.py`, private validation wrappers | Preserve the adopter harness and its independently pinned inventories. Import only reviewed necessary interface changes. Upstream paths are not a replacement private suite. |
| `scripts/test_policy.py`, private delivery, approval and initializer tests | Preserve complete private corpora and add focused contract cases. Do not copy public upstream test counts or replace private tests with the upstream corpus. |
| `.github/workflows/validate.yml`, updater policy and customized delivery workflows | Preserve required checks, permissions, immutable suite/engine pins and established workflow ownership. No optional upstream job may replace a required producer. |
| `fleet.json`, active evidence, delivery policy, `TEMPLATE_RELEASE`, historical compatibility | Preserve byte-for-byte, including absence, during specification import. Review engine selection and policy changes separately against their actual immediate predecessors. |
| `next-engine-rollout-evidence.json` | Preserve unless the import includes the explicitly reviewed evidence-preparation transition below. Retain its actual predecessor bytes as validation input. |

An established image-free fleet with unchanged active and pending evidence fails
the strict manager-staging no-change guard. For an adopter with explicit active
records matching every selected engine, the specification import may include a
separately reviewed unused-pending cancellation or replacement through the
[supported preparation route](MANAGED-IMAGES.md#cancel-or-replace-an-unused-pending-target).
Only the necessary reviewed specification files and that pending transition may
change together. Keep the entire fleet and active evidence byte-for-byte, supply
the actual complete predecessor, and use an independently pinned supporting
trusted validator. Do not combine this preparation with manager selection, image
introduction, runtime-evidence promotion or unrelated policy changes. A local
candidate validator cannot override older trusted policy.

Review the full resulting diff, run private strict configuration/delivery checks,
then run complete committed source/adopter suites with the reviewed suite and
engine policy. Preserve mandatory test inventories and reject unexpected skips.
The engine suite, standalone suite and private suite prove different contracts.
Do not substitute one report for another.

Only after repository suites and evidence export, remove temporary Actions
runner grants before an isolated installation/transaction/rollback rehearsal.
Fleet-role markers would prevent later repository validation on that machine.
A modest synthetic controller can prove its own lifecycle but cannot establish
resource admission or maximum capacity for a larger live controller. Use an
isolated machine for candidate code and verify actual-host admission separately
through the authorized reviewed rollout. Live workers are never candidate-engine
test machines.

## Explicit same-policy drained recovery

Use the installed manager to apply one reviewed configuration commit to an
already installed drained controller. This runs the installer even for the
installed commit. To verify the installed policy and update its recovery
record from a separate reviewed checkout without installing, see
[installed-baseline acceptance](#accepting-a-verified-installed-recovery-baseline).

Older pinned managers, including the old `312` manager, lack this mode.
After independent review and isolated validation, use the authorized
[manager upgrade procedure](#engine-manager-upgrades-and-recovery-outcomes)
to stage a supporting manager with compatible runtime and checkpoint recovery.
Selecting candidate source does not upgrade the executing manager.

Check the [allowed scope](https://github.com/RandomDevelopment/ci-fleet/blob/e61831c72787df57e76db3030ab7bb0b0986d369/docs/EXPLICIT-DRAINED-RECOVERY.md#allowed-scope)
before proceeding. Installed metadata, the installed configuration and the
candidate must identify the same drained controller. The existing last known
good (LKG) record must identify that installed drained baseline. Never invent
or edit recovery metadata to qualify.

- Preserve the entire controller and fleet policy, including configured minimum
  and maximum capacity, resources, pool budget, routing, network, reporting
  and organization policy. The engine repository and full ref must match both
  the installation and the current runtime.
- The only permitted addition is reviewed `managed_images` for that unchanged
  engine. Preserve existing identities. An image-free baseline needs a matching
  protected activation checkpoint. Approval, required checks, strict validation,
  secret scanning and image publication checks still apply.

Run the installed manager's mutating command. Replace `FULL_LOWERCASE_40_SHA`
with the reviewed configuration commit's full lowercase 40-hex SHA.

```bash
sudo /opt/ci-fleet/manager/current/scripts/remote-reconcile.sh --ref FULL_LOWERCASE_40_SHA
```

The manager rejects symbolic, abbreviated, uppercase, malformed, missing or
duplicate refs. Do not combine `--ref` with `--check-only`, `--installed-ref`,
`--no-op` or `--accept-installed`. The default branch stays unchanged and the
normal timer continues to follow it. `--installed-ref` remains check-only.

Follow the [validation and recovery procedure](https://github.com/RandomDevelopment/ci-fleet/blob/e61831c72787df57e76db3030ab7bb0b0986d369/docs/EXPLICIT-DRAINED-RECOVERY.md#validation-failure-and-recovery).
Success requires an `applied` installer receipt, verified installed and runtime
identities and a verified LKG write and readback. Each full health probe
must produce a fresh report whose status matches the process exit code.
Require drained state and either `maintenance` with exit 0 or `warning` with
exit 1. Missing, stale or inconsistent evidence cannot establish success.

Policy denial or failure before the transaction leaves the accepted LKG intact
and applies no fallback. Unknown or unverified installer outcomes remain
failures. If final health rejects the candidate or LKG persistence fails,
the manager attempts to restore only the verified same-engine drained baseline.
A failed LKG write never counts as success.

1. If candidate LKG persistence fails, the manager must restore and read back
   the retained trusted baseline record before the installer's live approval
   and checkpoint checks.
2. After restoring the baseline and before the rollback health probe, the
   manager must write and read back a nonterminal record for this transaction.
   It must identify the rejected desired commit and the restored applied commit.
   Keep the last-success timestamp unchanged and independent host-health checks
   running.
3. Ordinary health treats both `rolled_back` and `failed` as critical. The
   manager must write and read back `rolled_back` before reporting completion.
   If that fails, it tries one checked `failed` record with both identities.
   If it cannot verify that record either, it stops for operator intervention
   without reporting completion. State may still be nonterminal. Readback
   cannot guarantee persistence through power loss.

Inspect protected reconciliation state and installer diagnostics after every
failure. Keep the controller drained. Recovery never authorizes admission.

## Accepting a verified installed recovery baseline

The supporting reconciliation source is merged ci-fleet
`e61831c72787df57e76db3030ab7bb0b0986d369`. Follow its immutable
[installed-baseline acceptance guide](https://github.com/RandomDevelopment/ci-fleet/blob/e61831c72787df57e76db3030ab7bb0b0986d369/docs/EXPLICIT-DRAINED-RECOVERY.md#accept-an-already-installed-recovery-baseline).
This is a separate supporting executable pin. The ordinary-CI compatibility
baseline, desired runtime pins and independent executor/deployer pins stay unchanged.

A supported installation can already have the approved engine, capacity and
resources while its older last-known-good record still refers to an incompatible
configuration. Normal same-commit checks do not replace that recovery record.
Preserve its protected metadata and recovery evidence outside Git; do not edit it
to manufacture a successful transition or replay an oversized prior controller.

After the supporting engine, actual template and private adopter changes pass
their required checks and reviews, run the helper from the independently pinned
supporting checkout:

```bash
sudo /path/to/reviewed-ci-fleet/scripts/remote-reconcile.sh --accept-installed
```

This explicit operation
holds the installer lock, fetches only the locked installed commit, enforces
existing approval and installed checks, and requires fresh full health matching
the controller state before checked LKG persistence and readback. It stops on
drift without repairing configuration and never applies the older LKG on failure.
Authored managed-image policy and verified activation are required. Image-free
or staged baselines retain their separate protected-checkpoint recovery route.
Normal, check-only, installed-ref and no-op behavior remain separate.

The fresh health report and the health command's exit must agree. Active
controllers require matching `active` state and `healthy` or `warning` health.
Drained and disabled controllers require their matching state and `maintenance`
or `warning` health.
An inconsistent report, process exit or state cannot establish acceptance.
The supporting command checkout is independent of the runtime and installed
manager; this verification does not require replacing either one.

Keep the approved capacities, resources, workload protections and automation
holds through verification. LKG replacement can precede a later readback or
terminal-state failure. After any failure, inspect the actual persisted LKG and
terminal reconciliation state; do not assume the old record is still installed.
Retain the saved prior recovery evidence and all holds until the actual result
is established, before releasing writers or testing a later timer cycle.
This operation does not supply storage admission, legacy retirement authority or
proof of applying/scheduled reclamation.
Older pinned managers do not support the command. Follow the merged supporting
engine guide rather than patching an installed checkout.

## Engine manager upgrades and recovery outcomes

An engine revision selected in `fleet.json`, an installed manager, and the
running controller can differ during an upgrade. Selecting a new engine does
not replace the manager already executing reconciliation. Read the selected
engine's immutable runbook and verify that this adopter has matching schema,
validator and evidence support before changing a pin.
Remove and converge any storage-retention admission before the pin change,
then preserve the staging rules for remaining reporting/network capabilities.

The reviewed [upgrade and reconciliation contract](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/DESIRED-STATE.md)
documents the installer and result handling. Ordinary upgrades use the reviewed
installer's `--upgrade` with the exact configuration SHA. Upgrades introducing
managed image enforcement require the separate
[manager bootstrap procedure](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/MANAGED-IMAGES.md#staged-desired-state-rollout):

Follow the complete [managed-image migration](MANAGED-IMAGES.md). Prepare explicit
incumbent records from observed runtime activation and exact source review, then
integrate reviewed target pending records without changing the fleet. Every
controller needs predecessor target evidence, even without optional blocks.
Retain active and pending records through image-free manager staging and later
image-policy introduction. Promote matching evidence only after runtime verification
in a fleet-unchanged revision. Ordinary image-enforced selection also promotes
matching previously integrated target evidence and removes the pending record.

The selected runtime source chooses original config-digest semantics when it
advertises `portable_managed_image_ids`; older scalars remain opaque Docker IDs.
The executing manager and digest syntax cannot choose those semantics. Keep
runtime IDs and protected proof outside configuration Git. Retain compatible
incumbent source and exact legacy image objects for preparation and rollback.

The unused-pending cancellation route is described in
[managed images](MANAGED-IMAGES.md#cancel-or-replace-an-unused-pending-target).
Use supporting independently pinned trusted policy. Do not replace a stale target by
changing the predecessor, rewriting active evidence or combining retargeting with
selection. Current capability booleans remain typed and target validation stays
mandatory. Manager staging is an operational step and must wait for the actual
template and adopter repository gates below. It cannot use a live worker as a
candidate test machine.

The reviewed [rejection and recovery runbook](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/DESIRED-STATE.md#rejected-upgrades-and-uncertain-recovery)
distinguishes these outcomes:

- An explicit rejection during initial read-only admission emits `REJECTED`.
  Reconciliation retains the installed/applied commit, records `status=failed`
  and `transaction_phase=pre_transaction`, and leaves health `unknown`. Disk
  use at or above 80% records `failure_reason=docker_disk_capacity`; other
  explicit initial preconditions use `installer_precondition`. These are
  controlled fields, not copied installer stderr.
- A transaction failure with verified checkpoint restoration reports verified
  rollback only after the existing prior-runtime health check succeeds.
- Unverified rollback reports `ROLLBACK_UNVERIFIED`. Preserve its checkpoint
  and inspect the protected recovery state before an authorized recovery.
- Missing, empty, malformed, contradictory or unsupported results are unknown.
  Interruption and failures after initial admission cannot claim an early
  rejection, even if they ultimately changed nothing. Empty phase/reason fields
  do not prove that no transaction ran. Reconciliation does not attempt outer
  recovery from an uncertain installer outcome.

Early-rejection eligibility ends before lock creation, adoption writes,
configuration work, manager preparation or checkpoint repair. Both the executing
installer and reconciler must support this result contract. An older installer's
missing result stays unknown until the compatible manager is adopted.

Rejection and uncertain recovery retain exit code 3, which systemd accepts so
the five-minute timer can retry. A successful unit result or unchanged applied
SHA therefore proves neither health nor convergence. Inspect the host-local
`/var/lib/ci-fleet/reconcile/state.json` status, desired/applied commits, health,
phase and reason together with its service journal. The 80% disk admission gate
and retry behavior remain unchanged. These observations authorize no cleanup
or gate bypass. Engine merge, template publication, private engine promotion
and separately authorized host acceptance are distinct milestones.

### Worker diagnostics

Durable worker diagnostics became available in ci-fleet
`326d4f05355fb74e2ffec10a48e8eb5b727052e6`. If you already run the optional
worker observer, use a [reviewed engine promotion](#upgrade-an-image-enforced-controller)
and retain its approved HTTPS gateway. The view uses the existing
`endpoint_observation_ui` capability. It requires no schema, initializer or
policy validation changes, no new capability field and no data migration.

This template's validator rejects `endpoint_ui`
and rejects `endpoint_observation_ui` in both active and pending evidence.
Before enabling the observer for the first time, adopt independently reviewed
schema and validator support. Follow the
[observer setup procedure](https://github.com/RandomDevelopment/ci-fleet/blob/326d4f05355fb74e2ffec10a48e8eb5b727052e6/docs/WORKER-VIEWS.md#enable-and-check-the-observer)
to verify the image-enforced runtime and integrate its capability evidence.
Prepare the separately approved HTTPS gateway and enable the observer in a
later reviewed commit. Verify activation and recovery on the authorized worker.

Open **Worker diagnostics** in Health or Configuration to
[diagnose a worker failure](https://github.com/RandomDevelopment/ci-fleet/blob/326d4f05355fb74e2ffec10a48e8eb5b727052e6/docs/WORKER-VIEWS.md#diagnose-a-worker-failure).
Expand the code and check its evidence time, freshness, phase and recovery.
A recent publication can still describe an old failure. Read the attempt
state and transaction outcome even when the timer is active and systemd shows
`success` for a retryable exit.

- A pre-transaction rejection gives the known reason. A verified rollback
  confirms restoration and prior-runtime health. For an unverified rollback,
  preserve the checkpoint even if the applied revision is unknown. A missing
  outcome stays unknown. An interrupted attempt can still show as in progress.
- In Configuration, compare the applied configuration and engine with the
  selected runtime, manager selection, controller process's runtime report
  and observed container image revision. Staging can advance the manager
  alone. Docker can still observe a restarting container when the controller
  cannot report. Image metadata alone cannot verify reviewed image content.

Before [sharing a diagnostic export](https://github.com/RandomDevelopment/ci-fleet/blob/326d4f05355fb74e2ffec10a48e8eb5b727052e6/docs/WORKER-VIEWS.md#share-a-diagnostic-export),
inspect the exact JSON in **Preview diagnostic export**, then select
**Download preview JSON**. The export includes retained failure codes, evidence
times, reconciliation and systemd outcomes and revision observations. It omits
credentials, environment values, private URLs, source files, command lines,
resource names, job identities and logs.

### Live runner-group admission

Before reporting consumer readiness, follow the [read-only admission guide](https://github.com/RandomDevelopment/ci-fleet/blob/3796ca7177ba9c2debd96808f35bf3dfd3363d41/docs/RUNNER-GROUP-ADMISSION.md).
Use that reviewed engine checkout on a separately authorized operator machine.
The ordinary-CI baseline lacks the command. The observer runs independently
of fleet hosts and needs no controller upgrade, capability staging or schema
migration. Use a separate credential with read access to the organization's
**Self-hosted runners** permission and visibility into the group's entire
repository selection. Filtered access cannot prove a match.
Reading jobs requires **Actions** read permission on the consumer repository.

Use the approved configuration commit and pool with the numeric group ID from
organization enrollment. Replace the fictional inputs in both examples.

```bash
python3 -B scripts/observe_admission.py admission \
  --config-repo /path/to/reviewed-config \
  --commit 1111111111111111111111111111111111111111 \
  --pool example-pool --group-id 17
```

Require the organization's own non-default group with the reviewed ID and name,
`selected` visibility, `public_repositories: false`, the exact nonempty reviewed
repository allowlist and no selected-workflow restriction.

| Result | Interpretation |
| --- | --- |
| `match` | The complete read agreed with the reviewed pool at observation time. Repeat it after any known policy change. |
| `mismatch` | The read proved an identity or policy difference. Investigate missing or extra repositories without widening access. |
| `stale` | A previous observation has reached five minutes of age. Obtain a fresh read. |
| `unavailable` | The observer could not verify policy, for example after a permission error or incomplete pagination. Keep prior results as history only. |

For an older unassigned job, read its exact run attempt. With separate
authorization, run one harmless probe in the same consumer through an existing
workflow with equivalent routing and eligibility. Read each job with its own
run ID, attempt and job ID.

```bash
python3 -B scripts/observe_admission.py job \
  --repository example-org/example-app --label docker-ci \
  --run 31 --attempt 2 --job-id 41 --group-id 17
```

Compare the workflow path and ref, source commit, full `runs-on` expression
and any approval or prerequisite differences. Verify group and runner
assignment, start, completion and outcome for each attempt. A skipped or
cancelled job can have a conclusion without ever running.

Record local `CHECK_OK`, the live policy result, the listener's last successful
poll and demand for the intended scale set, and GitHub job progress with their
own timestamps. An unassigned job cannot show whether the listener received
an offer. A successful probe proves only its own path. Leave the older delay
unexplained unless independent evidence establishes the cause. Retry, restart
or policy changes need separate authorization.

### Sampled disk-pressure admission and readiness

Disk admission is fixed behavior in supporting engines and requires no new
`fleet.json` setting or rollout-evidence field. Follow the
[merged engine disk-admission guide](https://github.com/RandomDevelopment/ci-fleet/blob/9d33814d157f8303ea0c0258c1f016bff4212a87/docs/DISK-ADMISSION.md)
when planning a separately authorized upgrade. Preserve managed-image,
reporting/network, independent validation and retention staging requirements.

The controller checks the runner workspace, Docker storage and disk-backed upload
spool filesystems. Any stop condition on any filesystem blocks admission, as does
missing, invalid or stale evidence. After a block, uncertain evidence or a
controller restart, every monitored filesystem must meet all three recovery
limits on fresh, valid evidence.

| Measurement | Stop | Resume |
| --- | --- | --- |
| Unavailable bytes as a share of capacity | At least 90% | At most 85% |
| Available bytes | Below 10 GiB | At least 15 GiB |
| Inode use | At least 90% | At most 85% |

Available bytes are `f_bavail * f_frsize`, which excludes root-reserved space
counted by `f_bfree`. Unavailable bytes are capacity minus available bytes.
One GiB is 1,073,741,824 bytes. These are engineering reserves. Measure concurrent
growth before relying on them for a workload. The guard reserves no bytes per
job. The installer still requires Docker disk use below 80%. On the Docker
filesystem, admitted [storage retention](#disposable-image-and-build-cache-retention)
still starts at 70% use and targets 65%.

Stage a supporting manager before selecting a runtime that requires the export.
The executing manager prepares the protected, root-owned export before Compose
starts that runtime. The host sampler binds each measurement to the controller
identity and kernel boot ID. Compose mounts only that dedicated
export read-only into the controller. Keep host root, Docker storage and private
installation files outside the mount. The sampler maps the standard workspace
and spool to their actual writable backing on local classic `overlay2` or the
containerd `overlayfs` snapshotter, including a separate snapshotter filesystem.
Unsupported drivers, unexpected mounts or uncertain backing fail closed.

Use the ordered manager/runtime procedure and verify exact source and both image
identities. Retain compatible managers and checkpoints. Preparation alone may
create the export. For an existing directory it checks protected metadata
without mutation or the publication lock. Sampling cannot recreate a removed
export. Verify scoped export removal after successful rollback or downgrade to
an older engine and on uninstall, including recovery with network policy.
Failed transactions must preserve recovery state. Removal waits at most 20
seconds for the sampler lock and fails with entries intact if the lock remains
held. It refuses unknown or unsafe entries. Verify that concurrent preparation,
sampling and removal cannot leave a late publication or recreate the lock inode.
Rollback to an older engine restores that engine's prior admission behavior.

Bootstrap health precedes capacity timer activation. A running controller,
successful bootstrap or enabled timer alone cannot establish admission readiness.
After convergence, inspect only the local status component on the authorized
worker:

```bash
sudo docker exec ci-fleet-controller-1 cat /run/ci-fleet/status.json |
  jq -e '.disk_admission'
```

Check `state`, `reason` and each filesystem's roles, counters and `observed_at`.
`ready` opens the disk gate, subject to other capacity, network and maintenance
controls. `low_disk` identifies a stop threshold. `blocked` with `recovering`
means a recovery limit still fails. `unknown` blocks admission. Unavailable or
invalid counters are null. A stale sample may retain historical counters with
`measurement_stale`. The [capacity timer](#optional-capacity-telemetry) determines
sample cadence. Keep the raw export and unrelated identity out of shared records.
Strict endpoint snapshot v1 and outbound status reports omit `disk_admission`.
Treat missing consumer output as unavailable or unsupported. Reserve `unknown`
for a disk-admission state reported by the local controller. Versioned engine
projection, strict validation, readback and adopter support require separate
reviewed implementation and evidence.

While blocked, the controller advertises zero capacity and suppresses new
`AcquireJobs` calls and runner creation, including offers received while runners
are idle or prewarmed. It continues lifecycle processing and leaves active work,
existing runners and acquired assignments intact. Acquired work can wait for a
runner throughout the block, with no engine-guaranteed wait bound. Prewarms and
protected or unknown workloads can defer maintenance indefinitely. Pressure,
labels, age and terminal GitHub attempts confer no authority to retire them or
clear uncertainty markers. GitHub direct assignment to prewarmed runners and
re-offer of acknowledged but unacquired jobs still need service proof before
rollout. See [ci-fleet #166](https://github.com/RandomDevelopment/ci-fleet/issues/166).

Use the [native acceptance requirements](LOCAL-VALIDATION.md#native-disk-admission-acceptance)
before any separately authorized activation.

### Socket-proxy upload memory and recovery

Merged engine `1c685dacc109597641fd13dfae48606e76f73ee7` adds bounded
file-cache handling for Docker build and image-load uploads. Its reviewed
[host-maintenance contract](https://github.com/RandomDevelopment/ci-fleet/blob/1c685dacc109597641fd13dfae48606e76f73ee7/docs/HOST-MAINTENANCE.md#docker-storage-retention)
requires disk-backed temporary spools. The proxy synchronizes writes and
discards cached pages in 4 MiB windows while receiving uploads, then discards
consumed pages while forwarding them. Unlinking a spool alone does not release
its memory-cgroup file-cache charges. Memory-backed `tmpfs` and `ramfs` spools
are refused before forwarding. Keep the 128 MiB proxy memory limit, 1 GiB
per-body cap and two shared upload slots unchanged.

Supporting engines sample the spool's writable backing as part of
[disk admission](#sampled-disk-pressure-admission-and-readiness). Keep the spool
disk-backed and include concurrent uploads when measuring headroom.

This guidance does not select that engine or change the compatibility baseline.
Apply the following order before treating an upload-memory incident as recovered:

1. Accept the exact engine source and its isolated regression evidence, including
   actual cgroup memory and file-cache measurements during receiving and
   forwarding. Keep earlier failed results under their original identities.
2. Accept the actual template guidance, then import its exact reviewed immutable
   revision through the [unpublished-revision procedure](#import-an-unpublished-reviewed-revision).
   Preserve adopter-owned validation, configuration, image pins and
   `TEMPLATE_RELEASE`. Complete each repository's required suites and independent
   review. These guidance changes do not stage a new runtime.
3. Separately prepare and review complete controller and runner artifacts for
   the accepted merged engine and target architecture. Follow the
   [managed-image procedure](MANAGED-IMAGES.md), compare original config digests
   across clean repetitions, and retain complete archives, hashes and original
   descriptor evidence outside Git. Temporary CI tags, an older source's proof
   or one completed role cannot establish a complete target image pair. Keep
   config digest C distinct from store runtime ID R and manifest bindings.
4. Only through a separately authorized adoption, stage target evidence and
   image policy against the actual predecessor, then use the supported ordered
   manager/runtime installation and recovery procedure. Verify current disk
   admission and workload protections. Retain compatible incumbent source,
   exact images and checkpoints. Preserve installer/proxy locks and uncertainty
   guards. Never copy a live binary into place, bypass the proxy or clear
   current-boot markers to force an upgrade.
5. Verify the actual installed source and image identities against that packet.
   Independently establish sustained Docker daemon, proxy and controller
   availability before releasing held application retries. A source proof,
   successful build, running container, automatic proxy restart or one healthy
   observation does not establish live recovery.

A failed or incomplete artifact build leaves the image gate open even when
source validation passed. Preserve its evidence and diagnose the failed
assertion before proposing a changed-source correction or another build.
An upload EOF or unavailable Docker endpoint alone does not distinguish proxy
memory-cgroup OOM, daemon failure or another transport fault. Retain scoped
incident evidence rather than inferring a cause from a timeout exit code.
Storage reclamation, capacity changes, workload retirement and application
retry authority remain separate decisions.

## Optional Docker network and storage policy

The reviewed ordinary-CI compatibility baseline is
`840fb9be8a1c69404a5eebcf17855eff13c6c928`. These optional schema-v3 fields do
not change an existing configuration that omits them. The default initializer
and public fleet examples leave them absent. Full fleet examples use the
current development baseline with fictional image IDs. Review fragments illustrate syntax without attesting host support.
See the [review-only network-policy fragment](../examples/docker-network-policy.json).

### Address pools and the default bridge

The [reviewed network contract](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/DESIRED-STATE.md#schema-v3)
permits `docker_network_policy.default_bridge_cidr`, an IPv4 interface CIDR
with a usable bridge gateway. Its subnet must not overlap an address pool.
After network, broadcast and gateway addresses, it must provide at least
`max_runners + reserve_subnets` container addresses. Address-pool capacity has
its separate `max_runners * networks_per_runner + reserve_subnets + 1`
calculation. The reviewed engine must advertise `docker_network_policy_config`
and `docker_network_policy_adapter`, plus `docker_default_bridge_cidr_config`
when the bridge field is present.

For first activation, integrate these separately reviewed changes:

1. Select and activate the compatible engine while leaving new policy fields
   absent. First remove existing storage-retention admission and verify
   convergence. Existing active reporting or network fields still require the
   two integrated next-engine staging/promotion commits described in the README.
2. After verifying the exact engine is active, record its per-controller
   `docker_network_policy_config: true` and, for a bridge,
   `docker_default_bridge_cidr_config: true` in active rollout evidence.
3. In a later integrated commit, add the reviewed policy without changing the
   engine or capability evidence. Adding a bridge to an existing policy needs
   the same prior-integrated bridge evidence. A new controller must establish
   its configuration and evidence before introducing network policy.

Retained fields require matching current evidence. When upgrading an engine
with active network policy, stage all required engine B evidence in the
next-engine sidecar first, then promote it with the pin change. Remove an
unsupported bridge or network policy in a reviewed earlier change before
selecting an older engine, and remove stale evidence when changing controllers.

The optional initializer flag `--default-bridge-cidr 192.0.2.1/24` validates the
requested bridge and prints a review-only network-policy fragment. It does not
insert network policy into the generated fleet. Its single RFC 5737 pool supports
up to 30 runners, with the subnet size chosen for the requested maximum. For
larger fleets, initialize without the flag and review a larger network design
separately. Replace RFC 5737 pool and bridge
values with operational policy in private Git before strict validation and
activation. This narrow address exception does not admit host addresses,
service endpoints, VM identifiers or rendered Docker configuration.

The engine applies only reviewed Docker keys through its drain, checkpoint,
restart, effective-network verification and health procedure. A Git revert
does not itself restore a host's Docker configuration. Authorized host rollback
must use the compatible retained checkpoint and verify restored Docker network
state and controller health. Retain recovery evidence if rollback fails.

### Disposable image and build-cache retention

The [reviewed maintenance contract](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/HOST-MAINTENANCE.md#docker-storage-retention)
requires activation of an engine advertising `docker_storage_retention` before
adding this admission in a separate reviewed configuration change:

```json
"docker_storage_retention": {"exclusive_fleet_daemon": true}
```

The object accepts exactly that true-valued key. It has no new rollout-evidence
flag, and the initializer never emits it. Existing reporting/network evidence
rules still apply to any engine upgrade. Before admission, inventory the whole
daemon and establish exclusive disposable ordinary-CI ownership, the compatible
credential-free socket proxy, and absence of independent Docker writers.
Shared application daemons, persistent workloads, remote builders and
asynchronous orchestrators do not qualify. Unknown or persistent images must
leave the daemon or carry `io.randomdevelopment.ci-fleet.retention=keep`.
A project name, age or Docker's reclaimable estimate cannot prove ownership.

With the previous integrated configuration supplied, transition validation
rejects retention on a new controller or when the predecessor is not `active`
or `drained`. This applies to retained admission too. The schema and validator
also reject retention on a currently `disabled` controller. Remove admission
when disabling. A disabled declaration must first be enabled without
admission in an earlier integrated change, then its engine and inventory
verified before a later admission change. An `engine_ref` change requires
retention admission to be absent from both the previous and current configuration. CI
supplies that predecessor context. A supplied predecessor must contain a
`controllers` object. These ordering checks do not prove that the engine is
active or that daemon inventory is complete; operators must verify both before
admission.

The cleanup changes merged through engine PR157 use complete container inventory
independently of image/cache accounting,
run expired-resource and eligible network cleanup before admitted storage under
the existing idle and maintenance gates, and retain classic-builder parents with
surviving children. Later passes can select those parents after the last child
is gone. An admitted storage-accounting or image-protection failure still fails
the service after its preceding network pass. Network failures stop storage work.
Without retention admission, cleanup skips image/cache accounting. Missing lists
on an admitted daemon remain an error; an unknown response is not empty storage.

Before any engine change, remove retention admission in an earlier integrated
same-engine change and verify convergence. Upgrade with admission absent,
preserving the two-commit evidence procedure for any reporting or network
capabilities that remain active. A next-engine record cannot authorize retaining
storage admission across the pin change because the reviewed evidence format
has no storage-capability field. After the new engine is active and support,
exclusive ownership and inventory are verified, re-admit retention in a later
same-engine change. The host's engine-capability check remains required.

The hourly service starts reclamation at 70% measured Docker filesystem use
and targets 65%, below the unchanged 80% installer gate. Each storage pass is
limited to 50 unreferenced images, at least seven days old, and two minutes.
Referenced images, running work, installed images, retained checkpoint images,
keep-labelled resources and uncertain protection state remain protected.
Default-builder cache uses Engine's unused-cache selection with `until=168h`
and a 10 GiB reserve; unknown last-use evidence defers removal. Custom Buildx
volumes are outside this admission. Cleanup uses shared locks, idle checks and
uncertainty guards. It never forces removals or performs global Docker prune.

For separately authorized activation, follow the linked systemd dry-run, review
its candidates, retain a sanitized applying-service journal, measure actual
headroom, observe the next scheduled pass, and verify later reconciliation
passes disk admission. Prove running and unknown-owned leftovers survive.
Repository checks do not satisfy this live acceptance gate in
[ci-fleet #111](https://github.com/RandomDevelopment/ci-fleet/issues/111).
An engine already blocked by 80% disk use cannot bootstrap this feature through
that blocked upgrade. Initial scoped recovery requires operator authorization.

Runnable legacy or unknown workloads can defer applying maintenance indefinitely.
An old empty network and a full reference check under the proxy lock do not prove
that a running workload will not need it after that lock is released. Keep the
idle, Swarm, creation-grace, full-reference and uncertainty guards. Do not stop
legacy work or delete markers to make a timer succeed. Classify and retire
resources only through a separately authorized supported procedure. Record
actual scheduled eligible removals, protected-resource survival and later
reconciliation; timer enablement and deletion counts do not prove recovered disk
or subnet headroom.

For repeated empty-name completion errors, compare installed and intended source.
PR148 already handles only explicit unassigned cancellations with its required
identity fields. Old logs without result, runner ID, assignment time and job/request
IDs leave the event unclassified. After supported rollout, retain those diagnostics
and actual job starts/completions, runner cleanup and later reconciliation. A
passing fixture or recovered job processing on an old engine is not listener-fix
or retention acceptance. See the reviewed
[controller diagnostics](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/CONTROLLER-DESIGN.md).

To stop retention, remove the admission and converge that reviewed change before
an unsupported engine downgrade. Do not edit rendered environment variables or
delete uncertainty markers. Removing policy cannot restore deleted images or
cache. Controller rollback relies on its protected retained images and verified
checkpoint, and requires separate authorized host verification.

## Optional host-enforced configuration approval

The reviewed
[configuration approval contract](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/CONFIGURATION-APPROVAL.md)
describes the opt-in engine capability `configuration_approval_gate`, with no new
`fleet.json` field. Review and adopt a compatible immutable engine SHA under
the existing capability-rollout rules. Importing template documentation or
merging engine code does not activate host enforcement.

After bootstrap, a separately authorized root operator must verify the
installed manager supports that capability and review its trusted installed
configuration baseline, last-known-good record, and compatible recovery
checkpoint. Do not enable the gate before a first installation or while an
older manager is installed. Give the existing host-side GitHub App read-only
Contents, Pull requests, and Actions permissions on the configuration
repository. It needs no approval or write authority.

The operator provisions `/etc/ci-fleet/config-review-policy.json` and
`/etc/ci-fleet/config-review-required`, which contains exactly `1` followed by
a newline. Both must be root-owned regular files with mode `0600`, in
root-owned directories that reject group and other writes. Follow the reviewed
[fictional policy example](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/host/config-review-policy.json.example)
for the numeric repository, workflow, and allowed reviewer IDs, trusted branch,
and required job names. Keep the policy, marker, credentials, rendered runtime
configuration, and approval evidence host-local, outside public and private
Git configuration. Candidate configuration cannot disable the gate. Either
file's presence requires verification; a remaining marker with missing policy
fails closed. With neither present, existing installations retain their
previous behavior.

Before reconciliation, drift repair, forward installation/adoption/upgrade,
or policy-adapter resume, the trusted installed verifier requires:

- The exact applied SHA must result from one merged PR to the trusted
  repository and branch. It must preserve the installed baseline's ancestry.
  Every first-parent commit since that baseline must independently pass the
  review and check rules, within the contract's twenty-commit and evidence
  limits. A reviewed PR cannot carry an unreviewed direct-pushed base.
- The applied tree must equal the final reviewed PR head's tree and preserve
  the required parent relationships. Reconcile with the final base and repeat
  review before merging; approval of stale content does not permit deleting
  later branch changes.
- By default, an allowed reviewer other than the PR author must submit a formal
  `APPROVED` review on the full final head SHA, after any base retargeting.
  Latest reviewer decisions apply. Stale or dismissed approvals do not count;
  an outstanding trusted `CHANGES_REQUESTED` decision blocks acceptance.
  The explicit Codex opt-in below can accept its narrow verified clean response.
  Other comments, reactions and generic completion summaries do not grant approval.
- The latest push run of the pinned workflow on the exact applied SHA must
  complete successfully for the trusted repository and branch. Every required
  named job must succeed in that same run attempt. Successful PR merge-ref
  checks alone are insufficient; queued, missing, skipped, cancelled, or failed
  checks are rejected.

Direct pushes, unavailable or incomplete evidence, missing permissions, and
API/network failures reject a candidate. The running controller and its
last-known-good state remain in place, and the timer may retry when evidence
becomes available. Unchanged commits and check-only runs also verify evidence.
Revoked evidence prevents further convergence without automatically stopping
an already running controller.

Rollback preserves the policy and marker and can restore a trusted compatible
root-owned checkpoint without GitHub availability. It rejects checkpoints
whose older manager would remove enforcement. Remote last-known-good recovery
accepts only the exact repository, commit, and controller in the trusted
root-owned record, and still requires an approval-capable engine. Historical
baselines are not retroactively attested. Incompatible recovery requires a
separately authorized root-operator procedure rather than an automatic
downgrade. Follow the engine contract for recovery, and verify real permissions,
reviewer provisioning, systemd execution, and unattended bypass rejection in a
separately authorized live exercise.

The weekly updater's branch-protection requirements remain unchanged. Those
checks govern the bot's PR writes; this host gate governs applying a merged
configuration and needs no paid branch-protection feature. Neither grants
production deployment approval or privileged-role authority. Boundary v2 staging
adoption still uses separate host-local deployment approval. Fleet inventory
validation remains logical only.

### Opt into verified Codex clean reviews

Formal reviews remain the default. The newer engine contract allows an operator
to add `"codex_reviewer_ids": [202]` to the protected host-local policy. The ID
is fictional. Independently verify the actual bot's numeric GitHub ID and also
include it in `reviewer_ids`. The bot must differ from the PR author. A copied
summary or renamed account does not substitute that identity.

Before adding the field, including an empty list, install an engine and
executing manager advertising `configuration_codex_reviews`. Review checkpoint
managers and last-known-good recovery for that capability too. Follow the
[manager upgrade procedure](#engine-manager-upgrades-and-recovery-outcomes),
matching template support and any existing next-engine evidence gates before
provisioning policy. Active-policy admission and rollback reject incompatible
targets before mutation or restoration. Omitting the field or using an empty
list keeps formal-only behavior; older engines reject the field even when
empty. Remove it before any separately authorized formal-only downgrade.

For the receipt formats below, select a reviewed merged engine that supports
them. Complete adopter validation and verify compatible recovery before seeking
separately authorized host acceptance.

The accepted decision is a separate, unedited issue comment from the pinned
bot. Both formats use the exact opening sentence
`Codex Review: Didn't find any major issues.` An unversioned comment starts
with that sentence. A versioned comment starts with the exact header
`<!-- codex-review-receipt:v1 -->` followed by exactly two newline characters
before the opening sentence. The verifier accepts the opening sentence on its
own or with one of these exact suffixes after a single space.

- `What shall we delve into next?`
- `Keep it up!`
- `Nice work!`
- `:tada:`
- `:rocket:`
- `Another round soon, please!`
- `Chef's kiss.`
- `Breezy!`
- `Already looking forward to the next diff.`
- `Delightful!`
- `You're on a roll.`
- `Can't wait for the next one!`

The standard `Reviewed commit` field is required, and the optional footer must
match the contract's integration-help text. The commit must resolve through
GitHub to the full current PR head. An abbreviated textual match is insufficient.
Leading text, unknown markers or versions, other suffixes, added findings, and
warnings reject the receipt.

The clean result must follow any base retargeting, and all review threads must
be resolved. Newer comments or formal reviews from any pinned Codex identity,
pending bot reviews, or later `@codex review` and `@codex security review`
requests invalidate it. Any later comment deletion or an edit that could erase
a request also needs a fresh clean result. GitHub deletion history must be
available and completely paginated. Edited decision responses cannot approve;
editing an older decision after the clean result also invalidates that result.
Same-second conflicts reject acceptance. Outstanding trusted formal change
requests continue to block it.

The separate activity dashboard cannot approve. A later refresh is allowed only
in the exact recognized format, with the `codex-pull-request-review-summary`
HTML marker, the `Codex Review Summary` heading, its known prose/footer, and a
table whose columns are `Review`, `Status`, `Commit`, and `Review trigger`.
Its only row must be the recognized completed code review on the same resolved
head, timestamped at or after the separate clean response. The trigger must be
exactly `Manual request`, `PR opened`, or `Draft marked ready`. The relative-time
label must exactly match its `datetime`. Running, failed, stale, additional or
unrecognized rows reject the dashboard.
Use the immutable contract to check the provider's dashboard formatting.

When present, the optional `codex-review-state:v1` HTML marker, including an
indented marker, must contain exactly the `code_review` and `security_review`
objects. Each contains exactly `commit_sha`, `status`, `has_any_findings`, and
`has_unresolved_findings`. Code review must name the full head, have status
`completed`, and set both finding flags to `false`. The verifier rejects a
completed summary if either finding flag is `null`. All four security-review
values must be `null`. Unknown versions, extra fields, security activity or
inconsistent visible/state evidence fail closed.

Tree equality, ancestry, independent identity, successful exact-applied-SHA push
workflow/jobs, trusted baselines, recovery enforcement and API failure behavior
remain required. PR CI, a merge, comment, reaction or template release alone
does not prove host acceptance. After separately authorized activation, verify
real permissions, accepted/rejected reviews, compatible upgrade/recovery and
a later timer cycle. This grants no deployment or privileged-role authority.

## Deployment boundary v1 to v2

Boundary v2 adds a reviewed external staging-deployer adoption path. It requires
manual compatibility review even though `fleet.json` remains schema v3. The
weekly updater detects the changed `deployment_policy_boundary` and creates a
draft report without importing partial changes. This includes future changes to
the nested deployer core pin. Do not bypass that report by changing its version.

1. Review [boundary v2](DEPLOYMENT-POLICY.md) and ci-fleet commit
   `461a707a688dd4cd03ddbc15a0bad69ff34b6635`, including its installer, runtime,
   broker and application adapter restrictions. Record the reviewed template
   revision. Published [`v1.1.0`](RELEASE.md#published-v110-release) introduced
   boundary v2 with an older independent deployer pin. Current development also
   includes the [verified-stop rollback contract](#verified-stop-rollback-for-staging).
   Verify the immutable release record for a published snapshot. Review a
   separate immutable development revision for the newer pin. Do not invent a
   release tag for template `main`.
2. Import the reviewed compatibility record, documentation and tests through
   the verified tag procedure above for `v1.1.0`. Use
   [the unpublished immutable-revision procedure](#import-an-unpublished-reviewed-revision)
   only for separately reviewed changes not included in a published release.
   Preserve adopter-owned `fleet.json`, active
   and next-engine evidence, controller pins and delivery files. The schema,
   initializer and validator require no migration for boundary v2 itself. Other
   changes in the selected template commit still need review. Run policy/updater tests and
   `./scripts/validate.sh --strict`, then `python3 scripts/test_core_compatibility.py`;
   require the complete exact-head local suite, independent review and all
   checks still required by the current policy. The compatibility command verifies the
   independently pinned deployer in derived repositories too; only embedded
   ordinary-CI byte comparisons are upstream-only. Network or digest failures
   reject verification. This step changes repository support only.
3. Review the application-owned adapter and immutable image separately. Resolve
   its data, migration, network, ingress, credentials and rollback requirements
   against the constrained broker before selecting it. Retain the existing
   deployment path. Track application work in
   [MMPriceFeed #126](https://github.com/RandomDevelopment/mmrss/issues/126) and
   [TF2 Recommendation Engine #373](https://github.com/RandomDevelopment/TF2-Recommendation-Engine/issues/373).
4. Before host work, obtain separate operator authorization for the isolated
   staging target, rootless daemon, protected credential/artifact provisioning,
   independent exact-source/exact-artifact approval, checkpoint creation and
   permitted deployment or recovery exercises. Follow the pinned
   [deployer runbook](https://github.com/RandomDevelopment/ci-fleet/blob/461a707a688dd4cd03ddbc15a0bad69ff34b6635/docs/DEPLOYER-HOST.md).
   Keep policy, runtime state and evidence outside configuration Git. Every
   installer mode, including `--check`, requires root. Check runs bounded
   transient health verification and can retain a recovery guard if interrupted.
5. Cut over only under that authorization after application acceptance. Record
   core/source SHAs, adapter/image digests and redacted results in the adopter
   issue. Production remains disabled; inventory or additional evidence cannot
   enable deployment, cleanup or rollback in the reviewed core.

The deployer core pin is independent of controller `engine_ref`. Do not advance
controller pins merely to adopt the deployer. Before any separate controller
upgrade, remove and converge storage-retention admission. Any remaining active
reporting or network fields still require the two integrated commits for
next-engine evidence and promotion.

### Verified-stop rollback for staging

1. Review the exact template revision and the separate deployer core pin
   `461a707a688dd4cd03ddbc15a0bad69ff34b6635`. Moving an existing v2 adopter to
   this pin still triggers the updater's manual compatibility report. Import
   through the reviewed release or immutable-revision process. Keep the fleet
   schema at v3 and preserve inventory and controller pins. The initializer
   emits inventory only. Use a compatible independently reviewed suite for
   exact-source validation because older suites enforce the old deployer pin.
2. Before enabling `ROLLBACK_*` on a separately authorized staging host,
   establish active and retained last-known-good releases on reviewed cores
   that support verified stop. Older cores reject the new keys. Core also blocks
   rollback if a retained policy declares them and its release lacks support.
   Check that both policies point to the same dedicated rootless Docker socket.
   Preserve the prior recovery point, adapter and evidence through the host
   upgrade. Use the pinned runbook to establish the new recovery point.
3. Review both policies and the retained adapter against the
   [verified-stop contract](DEPLOYMENT-POLICY.md#verified-stop-rollback-for-exclusive-services).
   Under separate non-production authorization, verify that graceful exit
   precedes replacement, a failed stop blocks adapter dispatch, and rollback
   checks Docker readiness and application health. Record the results in the
   adopter issue. Keep actual policy, credentials and recovery records on the
   host. Template validation cannot supply this operational evidence.

### Host-local HTTP ingress for staging

1. Review the [ingress policy](DEPLOYMENT-POLICY.md#host-local-http-ingress)
   and its pinned engine runbook. Before enabling the route, follow the
   [verified-stop update](#verified-stop-rollback-for-staging). The active
   and retained last-known-good releases both need reviewed cores supporting
   verified stop, with `461a707a688dd4cd03ddbc15a0bad69ff34b6635` as the
   minimum reviewed revision. Both policies must use the same dedicated
   rootless Docker socket. Review the stable socket volume and service
   identity in both artifacts.
2. Under separate host authorization, keep existing staged routes available.
   Verify the original volume path and the proxy-only mount using the
   runbook. Start the proxy after the mount verifies. During deployment,
   the adapter verifies the incumbent exit before the replacement claims the
   socket. During rollback, core verifies exit before dispatching the
   retained adapter.
3. Before cutover, the operator checks Docker health and verifies that a
   request through the proxy identifies the expected artifact before and
   after rollback on the intended dedicated rootless deployer. Verify that
   the proxy works under its intended UID and group and cannot reach the
   stopped service. Confirm the proxy cannot traverse the original path or
   follow a symlink out of the volume, and that the workload stays on its
   internal bridge with zero published ports. Record the daemon, kernel,
   proxy and reviewed revisions with the redacted results.

Dedicated rootless deployer acceptance remains open for the operator.
Fictional configuration checks cannot establish those results. Template
publication, adopter core promotion and host cutover each require separate
authorization.

### Staging deployer observation

For the optional [read-only staging view](DEPLOYMENT-POLICY.md#optional-staging-deployer-observation),
verify that the installed deployer supports the observer lifecycle. If needed,
review and promote a supporting deployer core separately.
Obtain separate host authorization and prepare the approved HTTPS gateway,
dedicated read bearer and loopback port 80 as described in the
[observer runbook](https://github.com/RandomDevelopment/ci-fleet/blob/357dbe97f24a5bd3b54e7205c2cee1e292ef080d/docs/DEPLOYER-HOST.md#optional-read-only-management-view).
Verify that the reviewed checkout exactly matches the installed deployer
revision before enabling observation from that checkout.

```bash
ref=$(git rev-parse HEAD)
sudo ./scripts/install-deployer.sh --enable-observer --ref "$ref"
```

If enablement fails, the observer may already be listening. Retry with the
same checkout or disable it before uninstalling.

Prepared-host acceptance is separate. Verify gateway authentication and bypass
resistance, port conflicts, the systemd sandbox and reboot behavior, and what
the view reports during outages and interrupted operations.

Before uninstalling, rolling back to an older installer or a core without the
observer lifecycle, or replacing the observer package, disable observation
from the checkout that installed the observer.

```bash
sudo ./scripts/install-deployer.sh --disable-observer
```

Disablement removes the observer units, package and export. The operator
retains responsibility for the host-local gateway policy and read bearer.

### Roll back boundary adoption

Before any host activation, restore the previously reviewed v1 template files
and compatibility record in a reviewed repository change. Preserve fleet
configuration, delivery files, rollout evidence and historical release records.
Run strict validation, the complete exact-head local suite, independent review
and all checks still required by the current policy again. No host rollback is needed
when adoption never activated a host.

After authorized staging activation, reverting Git does not undo host policy or
an application deployment. Check the [observer disablement requirements](#staging-deployer-observation)
before rollback or uninstall. An authorized operator must resolve any active or
uncertain operation through protected journals, drain the deployer, and use
the pinned installer's `--rollback` for its retained compatible last-known-good
policy. Restore the prior reviewed host policy, approval and checkpoint evidence
through the protected operator process, then run `--check`. Retain immutable
adapter paths, credential sources, replay ledger, audit history and recovery
state. Never downgrade by deleting those records.

If application data is incompatible with rollback or no recovery point exists,
follow the separately reviewed checkpoint restoration procedure. The template
cannot prove recovery. Keep the legacy deployment path available until its
operator-reviewed restoration is safe. Uninstall removes managed activation
but deliberately retains policy, credentials, evidence, releases and audits;
retirement and credential revocation need their own authorized procedure.

## Optional capacity telemetry

The reviewed ci-fleet `capacity_telemetry` capability requires no new
`fleet.json` field. Adopt it only with a compatible engine release whose
implementation and commit SHA have been reviewed. Changing a fictional
example pin or copying the template does not activate sampling on an adopter host.

After an authorized operator has installed that engine, review the preceding
seven days on each controller with:

```bash
sudo python3 /opt/ci-fleet/current/scripts/health.py capacity-report
```

The read-only JSON report groups data by logical pool and reports nearest-rank
p50 and p95 values for observed host and runner metrics, along with sample and
anonymous runner-observation counts. An empty report means no managed runner
was observed. Sampling runs on the host, keeps bounded history there, and does
not add data to heartbeat or outbound status-report payloads. The reviewed
[capacity telemetry contract](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/CAPACITY-TELEMETRY.md)
defines the retention and data boundaries. The sampler discards records older
than eight days and compacts history at its reviewed 26,000/24,000-record
thresholds.

On engines with [sampled disk admission](#sampled-disk-pressure-admission-and-readiness),
the existing 30-second capacity timer also attempts a disk measurement when
there are no runners. Capacity history remains active-runner-only. The disk
gate rejects measurements older than 75 seconds or dated in the future.
Publishing status leaves the original probe timestamp intact. The interval is
a sampling cadence. Detection waits for a completed sample, and an in-flight
poll or acquisition can race a change in headroom.

Keep telemetry samples, reports, and host details out of the configuration
repository.

Use this evidence when reviewing `max_runners`, per-runner resources, and pool
capacity budgets. Any adjustment requires its own reviewed private
configuration change. Workflows still submit independent jobs and do not use
`strategy.max-parallel` to encode fleet capacity. This host-local report is
separate from the weekly template updater, which remains opt-in and sends no
telemetry.

## Dependabot update PRs

Keep a `.github/dependabot.yml` in the private repository covering
GitHub Actions. When your workflows pin actions or reusable workflows to
commit SHAs, Dependabot still opens update PRs for them (it understands
SHA-pinned actions with version comments). Review each PR like any
engine update: confirm the new SHA is a reviewed upstream release, then
run the complete exact-head local suite and review before merge, along with
every check still required by the current policy.

## Weekly template update PRs

`.github/workflows/template-update.yml` checks every Monday and supports manual dispatch. It uses the highest newer stable published release and opens or refreshes one PR on the reserved `automation/template-update` branch. The public template skips this job. Adopters opt in by configuring `TEMPLATE_UPDATER_TOKEN`; without it, scheduled and manual runs exit successfully before checkout and without invoking the updater. No adopter registration is needed.

The updater checks every tag recorded in `TEMPLATE_RELEASE`, plus any pending PR's release identity, against the published release notes and fetched annotated tag object. It verifies the peeled template commit and its reviewed core compatibility record. Boundary-v2 releases also require a distinct `Reviewed deployer ci-fleet commit` line matching the nested deployer core pin; historical boundary-v1 releases retain their original identity contract. A missing release, rewritten tag, ambiguous identity, or malformed baseline stops the job before it pushes changes. New release identities become a shared baseline only after a maintainer reviews and merges the PR. These checks detect rewrites; they do not replace release review or prove authorship through a signature.

Updates use a three-way merge of the recorded template snapshot, the current adopter default branch, and the target snapshot. Fork ancestry is unnecessary. Adopter-only files and nonconflicting local edits survive. `fleet.json`, `engine-rollout-evidence.json`, and `next-engine-rollout-evidence.json` remain byte-for-byte unchanged, including their absence. This preserves fleet settings, engine pins, and the delivery inventory/policy inside `fleet.json`.

For delivery policy or other adopter-owned files outside those paths, commit `.github/template-updater.json` before enabling the job:

```json
{
  "preserve": ["delivery", "docs/LOCAL_POLICY.md"]
}
```

Entries are repository-relative file or directory paths, without trailing slashes or globs. This settings file is itself adopter-owned. Do not preserve template validators or schema files unless you intend to maintain them yourself.

A conflict, fleet schema migration, or change to the release's deployment policy boundary produces a draft PR containing only `.github/template-update-status.json`, with the verified identities and manual-handling reasons. It imports no partial update. Follow the manual update and migration procedures above, then validate and review the result before marking the PR ready. The next run rebuilds the reserved branch from the current default branch, so copy manual work to a separate branch or disable the updater while resolving it. Never use the reserved branch for other work. Ref updates use a lease to reject concurrent changes.

The updater never runs fetched scripts, migrations, or validators with its write token. Maintainers run the complete local suite against its proposed commit. If the separate hosted-validation flag is enabled, `pull_request` convenience validation also runs with the validation workflow's read-only token and hosted runner. A disabled or missing convenience job does not fulfill the updater's unchanged required-check gate. The updater neither merges nor enables auto-merge. Engine-pin changes and their two-commit evidence rollout remain separate work.

### Setup for new adopters

Current `main` prepares unpublished `v1.2.0` managed-image support. A repository
created from it must review that immutable source and its compatible suite in
addition to recording the last published release baseline. Do not mistake a
`TEMPLATE_RELEASE` entry for publication of the working tree's additional changes.

1. Create your repository from the template and initialize/review `fleet.json` as described in the README. Review the source revision you copy. Commit `TEMPLATE_RELEASE` with the last reviewed published tag and raw annotated tag object ID. For a repository created from `v1.1.0` or current template `main`, use:

   ```text
   v1.1.0 a963f867ca5f9a968d7cb57088870e7cd8f5824e
   ```

   Use the verification procedure above first. Repositories created from the older `v1.0.0` snapshot must retain that baseline until they import a reviewed update. A checkout of template `main` may include unpublished changes; record the published baseline and expect local edits to require review. Do not invent a release identity for `main`.
2. List any extra adopter-owned delivery files in `.github/template-updater.json`.
3. For scheduled updater use, configure the review/check gate and bot token below, then enable Actions. Scheduled jobs run from the default branch. Run **Update template** manually once to verify setup. If no release newer than your recorded baseline exists, it reports no update. This separate opt-in can use hosted execution even when configuration validation is disabled. For maintenance without Actions, use the verified manual import procedure above.

### Setup for existing adopters

Copy the reviewed `scripts/update_template.py`, `scripts/test_template_updater.py`, and `.github/workflows/template-update.yml` into your repository. The complete local suite includes the updater safety tests; copying only `scripts/validate.sh` does not. Review and commit the reviewed suite files without replacing fleet configuration or application delivery workflows. Preserve any existing required validation path until a deliberate policy migration. Keep the existing `TEMPLATE_RELEASE` history; if it is missing, establish and verify your baseline through the manual procedure above. Then follow steps 2 and 3 for new adopters.

### GitHub permissions and review gate

Use a dedicated bot account's fine-grained personal access token, or a separately managed GitHub App installation token, as the repository Actions secret `TEMPLATE_UPDATER_TOKEN`. Token provisioning/rotation is an operator task. Grant access only to the adopter repository, with these repository permissions:

| Permission | Access | Why |
|---|---|---|
| Contents | Read and write | Fetch the adopter and push the reserved branch |
| Pull requests | Read and write | Find, create, edit, and mark update PRs draft |
| Workflows | Read and write | Releases may update vendored workflow files |
| Administration | Read | Verify the default branch's protection |
| Metadata | Read | Read repository/default-branch metadata |

The sample workflow expects a token already stored in the secret. GitHub App tokens expire; an adopter using an App must mint its installation token in a trusted step before invoking the script. Keep token creation on the default branch and do not expose it to PR jobs. The workflow's built-in `GITHUB_TOKEN` has only `contents: read` and cannot be used for the updater. Events created with `GITHUB_TOKEN` generally do not start normal PR workflows; the separate bot token does.

Protect the default branch with at least one required approving review, stale-approval dismissal, enforcement for administrators, no review bypass allowances, and the required `validate` status check with "Require branches to be up to date". Give the bot no bypass role. The updater checks this classic branch-protection configuration before writing. Ruleset-only configurations are not supported by this version. If the repository's GitHub plan does not support these protections, or the token cannot read them, the updater stops. Do not weaken the gate to work around that limit.

This unchanged updater gate is stricter than the default local-validation
choice. Enabling `CI_FLEET_HOSTED_VALIDATION` alone does not create branch
protection, and its `hosted-validation` context does not satisfy the required
`validate` check. While that protection remains configured, the updater may
propose PRs, but a missing `validate` producer leaves those PRs blocked from
merging. Removing `validate` from protection during a local-only migration
makes the updater reject writes because its required configuration is absent.
Use manual verified imports after the authorized migration instead of bypassing
the gate. An updater policy redesign is separate work.

GitHub-hosted Ubuntu supplies Python 3, GitHub CLI, and Git with `merge-tree --merge-base` support. Local updater runs need those tools, a clean checkout, `GITHUB_REPOSITORY=owner/repository`, separately authorized authenticated GitHub CLI/Git, and Git 2.40 or newer. The explicit CLI entry point is `GITHUB_REPOSITORY=owner/repository python3 scripts/update_template.py`. It can push a branch and create or update a PR; it is not part of read-only local validation. It requires the same unchanged review/check gate and network access, but no Actions scheduler. Neither setup changes hosts, deploys infrastructure, or grants deployment authority.

## Managed-image and host-cache adoption

The development baseline supports the current schema-v3 managed-image contract.
Read [managed images](MANAGED-IMAGES.md) for fresh initialization, image-free
manager staging, retained runtime evidence, image activation and rollback.
This is a semantic migration within schema v3. The updater detects a changed
`template_contract.managed_images` or `managed_image_identity` declaration and leaves a draft/manual report
without importing a partial tree. A new engine pin alone is insufficient.

[APT-cache adoption](APT-CACHE.md) is optional host-local work. No cache field,
endpoint, bypass host or rendered APT configuration belongs in `fleet.json`.
Remove cache settings before selecting an engine or manager without support.

### Upgrade an image-enforced controller

Use the actual integrated predecessor for each change. Remove storage-retention
admission in an earlier integrated change and verify convergence before changing
`engine_ref`. The evidence format has no retention capability field. Re-admit
retention only after verifying the new engine and the dedicated daemon inventory.
Follow the [retention admission rules](#disposable-image-and-build-cache-retention).

1. Keep engine A selected in `fleet.json` and keep its active record in
   `engine-rollout-evidence.json`. Add the reviewed engine B record to the
   adopter-owned `next-engine-rollout-evidence.json` using the same
   schema-version-1 shape. Integrate this preparation change first, including
   for controllers without optional reporting or network blocks.
2. In a later integrated commit, change `engine_ref` to engine B, promote the
   exact matching pending record to `engine-rollout-evidence.json` and remove
   it from the sidecar. Remove the sidecar when no pending records remain.

Use the [managed-image procedure](MANAGED-IMAGES.md#image-identity) for the
target engine's reviewed image scalars. Use its [unused-pending procedure](MANAGED-IMAGES.md#cancel-or-replace-an-unused-pending-target)
when replacing a staged target.

## Retire a controller

Follow the pinned engine's [drain and retirement procedure](https://github.com/RandomDevelopment/ci-fleet/blob/840fb9be8a1c69404a5eebcf17855eff13c6c928/docs/DESIRED-STATE.md#drain-and-retirement).
Integrate `drained`, converge the host and verify it takes no new work and
has no active runner. Verify replacement capacity, remove only fleet-owned
residue, unregister the scale set and revoke the host's credentials. Disable
or remove the declaration in a later reviewed change before authorized machine
retirement. Removing a generic controller requires no app workflow change.

## Schema migrations are explicit tooling

When the engine introduces a new `schema_version`, the migration is a
reviewed, mechanical transformation — not a hand edit. Apply it inside
the pending template merge above so the new schema, validator, migration,
and migrated private configuration are validated and committed together:

1. Read the migration notes for the new schema version.
2. Start the template merge, restore the adopter's pre-merge
   `fleet.json`, and run the migration tooling shipped with that target
   engine/template release before committing the merge.
3. Run `./scripts/validate.sh --strict` and review the diff.
4. Roll out in two phases when controllers run the older engine. The
   vendored validator understands one schema version, so importing the
   new schema/validator and migrating `fleet.json` in the same change
   would reject the configuration still needed by un-upgraded hosts:
   - Phase 1 (old schema): advance each controller to the new reviewed
     engine while retaining the old `schema_version`. First remove and converge
     storage-retention admission. With remaining active reporting or network
     capabilities, first integrate next-engine evidence, then promote the
     matching active evidence with `engine_ref` in a second integrated commit.
     Without those active capabilities, the pin change can be one commit.
     Follow any separate engine-specific manager/bootstrap requirements and
     verify every deployed controller actually runs the new engine.
   - Phase 2 (new schema): once every still-deployed `active` or
     `drained` controller runs the new engine, merge the template update
     that imports the matching schema/validator and run the migration
     above.
   Retained `disabled` declarations have no running host and gate
   neither phase.

## Optional adopter registration, never telemetry

This project collects **no telemetry** and there is no phone-home of any
kind. If the community wants visibility into who operates a fleet, it is
strictly optional and opt-in: an `ADOPTERS.md` pull request or a
registration issue form on the public engine repository. Never a
requirement, never automatic.
