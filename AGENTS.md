# Working in this repository

- Request reviews only from Nick or bots, never teams. Assign nobody. Avoid unnecessary notifications.
- Keep credentials and host details out of Git. The only address exceptions are reviewed Docker `default_address_pools[].base` and `default_bridge_cidr` after engine support is staged.
- Preserve required checks, private adopter policy and release history. Accept the engine first, then review the template, import that revision and deploy only with authorization. Keep signing separate. Never run candidates on fleet hosts.
- Check documentation impact and report gaps. Keep scratch work outside Git.
- Run `./scripts/validate.sh --strict` before committing initialized configurations. Public examples use non-strict mode. After committing, run the complete suite on a disposable worker with independently reviewed suite and engine pins.
