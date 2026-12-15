Request reviews only from Nick or bots. Never request teams or assign anyone. Limit notifications.

Keep scratch work, credentials and host details out of Git. Allow only reviewed Docker addresses in `default_address_pools[].base` and `default_bridge_cidr` after engine support is staged.

Preserve required checks, private adopter policy and release history. Accept the engine before template review, then import the reviewed revision. Deploy only with authorization. Check documentation and report gaps.

Before committing, run `./scripts/validate.sh` for public examples and add `--strict` for initialized configs. After commit, run the full suite on a disposable worker with independently reviewed suite and engine pins. Never run candidates on fleet hosts. Keep signing separate.
