#!/usr/bin/env bash
set -Eeuo pipefail
cd "${CI_FLEET_VALIDATION_ROOT:?source checkout is required}"
BASE_SHA=${CI_FLEET_VALIDATION_BASE:?base commit or no-prior-state sentinel is required}
NO_PRIOR_STATE=0000000000000000000000000000000000000000
validator="${CI_FLEET_VALIDATOR_ROOT:?trusted validator checkout is required}/scripts/validate.py"
temporary_directory=$(mktemp -d)
trap 'rm -rf "$temporary_directory"' EXIT

if [[ ${CI_FLEET_INITIALIZER_ONLY:-false} != true ]]; then
for variable in "${!GIT_@}"; do unset "$variable"; done
export GIT_NO_REPLACE_OBJECTS=1 GIT_GRAFT_FILE=/dev/null GIT_OPTIONAL_LOCKS=0
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null GIT_TERMINAL_PROMPT=0
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=advice.graftFileDeprecated GIT_CONFIG_VALUE_0=false
if [[ "$BASE_SHA" == "$NO_PRIOR_STATE" ]]; then
  printf '{"controllers":{}}\n' >"$temporary_directory/previous-fleet.json"
elif ! git cat-file blob "$BASE_SHA:fleet.json" >"$temporary_directory/previous-fleet.json"; then
  echo 'nonzero base is missing its committed fleet.json' >&2
  exit 1
else
  # A symlink's blob contains its target text, which can itself be valid JSON.
  git ls-tree "$BASE_SHA" -- fleet.json engine-rollout-evidence.json next-engine-rollout-evidence.json |
    while read -r mode _ _ path; do
      if [[ $mode != 100644 && $mode != 100755 ]]; then
        echo "previous $path must be a regular file" >&2
        exit 1
      fi
    done
fi
git ls-tree -rz --name-only HEAD >"$temporary_directory/tree-paths"
args=(--config "$PWD/fleet.json" --tree-paths "$temporary_directory/tree-paths")
if [[ ${CI_FLEET_TEMPLATE_FIXTURES:?fixture identity is required} != true ]]; then args+=(--strict); fi
for evidence in engine-rollout-evidence.json next-engine-rollout-evidence.json; do
  if [[ -L $evidence || ( -e $evidence && ! -f $evidence ) ]]; then
    echo "$evidence must be a regular file, not a symlink or directory" >&2
    exit 1
  fi
done
if [[ -f engine-rollout-evidence.json ]]; then args+=(--rollout-evidence "$PWD/engine-rollout-evidence.json"); fi
if [[ -f next-engine-rollout-evidence.json ]] || { [[ "$BASE_SHA" != "$NO_PRIOR_STATE" ]] && git cat-file -e "$BASE_SHA:next-engine-rollout-evidence.json" 2>/dev/null; }; then
  if ! python3 -I "$validator" --help | grep -q -- --next-engine-rollout-evidence; then
    echo 'Pinned validator lacks next-engine transition support; keep adoption gated until a reviewed supporting engine exists.' >&2
    exit 1
  fi
fi
if [[ -f next-engine-rollout-evidence.json ]]; then
  args+=(--next-engine-rollout-evidence "$PWD/next-engine-rollout-evidence.json")
fi
if [[ ${CI_FLEET_STATIC_ENGINE_POLICY:-false} != true ||
      ( ${CI_FLEET_TEMPLATE_FIXTURES} != true && "$BASE_SHA" != "$NO_PRIOR_STATE" ) ]]; then
args+=(--previous-config "$temporary_directory/previous-fleet.json")
if [[ "$BASE_SHA" != "$NO_PRIOR_STATE" ]] && git cat-file -e "$BASE_SHA:engine-rollout-evidence.json" 2>/dev/null; then
  git show "$BASE_SHA:engine-rollout-evidence.json" >"$temporary_directory/previous-rollout-evidence.json"
  args+=(--previous-rollout-evidence "$temporary_directory/previous-rollout-evidence.json")
fi
if [[ "$BASE_SHA" != "$NO_PRIOR_STATE" ]] && git cat-file -e "$BASE_SHA:next-engine-rollout-evidence.json" 2>/dev/null; then
  git show "$BASE_SHA:next-engine-rollout-evidence.json" >"$temporary_directory/previous-next-engine-rollout-evidence.json"
  args+=(--previous-next-engine-rollout-evidence "$temporary_directory/previous-next-engine-rollout-evidence.json")
fi
fi
python3 -I "$validator" "${args[@]}"
python3 -I "$validator" --config "$PWD/examples/multi-host/fleet.json" --tree-paths "$temporary_directory/tree-paths"

fi
if [[ ${CI_FLEET_CONFIG_ONLY:-false} == true ]]; then exit 0; fi

engine_ref=$(python3 -I -c 'import json; print(next(iter(json.load(open("fleet.json", encoding="utf-8"))["controllers"].values()))["engine_ref"])')
image_args=(--architecture amd64 --controller-image-digest "sha256:$(printf 'a%.0s' {1..64})" --runner-image-digest "sha256:$(printf 'b%.0s' {1..64})")
if ./scripts/init.sh --organization test-company --project test-app "${image_args[@]}" \
    --output "$temporary_directory/missing-engine.json" 2>"$temporary_directory/missing-engine-errors"; then
  echo 'initializer accepted a missing engine revision' >&2
  exit 1
fi
grep -F 'the following arguments are required: --engine-ref' "$temporary_directory/missing-engine-errors"
test ! -e "$temporary_directory/missing-engine.json"
if ./scripts/init.sh --organization test-company --project test-app --registry ghcr.io --engine-ref "$engine_ref" "${image_args[@]}" \
    --output "$temporary_directory/invalid.json" 2>"$temporary_directory/registry-errors"; then
  echo 'initializer accepted an invalid registry' >&2
  exit 1
fi
grep -F '$.organization.registry: must be a registry namespace' "$temporary_directory/registry-errors"
test ! -e "$temporary_directory/invalid.json"
./scripts/init.sh --organization test-company --project test-app --engine-ref "$engine_ref" "${image_args[@]}" --output "$temporary_directory/fleet.json"
test "$(stat -c '%a' "$temporary_directory/fleet.json")" = 644
python3 -I "$validator" --strict --skip-path-scan --config "$temporary_directory/fleet.json"
python3 -I -c 'import json,sys; value=json.load(open(sys.argv[1], encoding="utf-8")); next(iter(value["controllers"].values()))["docker_network_policy"]={"networks_per_runner": 1, "reserve_subnets": 1, "default_address_pools": [{"base": "198.51.100.0/24", "size": 28}]}; json.dump(value, open(sys.argv[2], "w", encoding="utf-8"), indent=2)' "$temporary_directory/fleet.json" "$temporary_directory/rfc-5737.json"
if python3 -I "$validator" --strict --skip-path-scan --config "$temporary_directory/rfc-5737.json" 2>"$temporary_directory/strict-errors"; then
  echo 'RFC 5737 fixture unexpectedly passed strict validation' >&2
  exit 1
fi
grep -F 'reviewed operational Docker pool CIDR' "$temporary_directory/strict-errors"
