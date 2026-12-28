# Starter Zero-Tab Site Adapters (`sites/*.yaml`)

MIT-licensed, secret-free starter adapters for `fmu site` (exempt from `CLA.md` — PRs adding new community YAML adapters are welcome under MIT).

The bundled starter pack contains 16 public adapters. Install it offline with `fmu site install --pack starter`.

## Import and run in 2 lines

```bash
fmu site import sites/linux.do.yaml
fmu site linux-do latest --limit 5 --json
```

Or import the whole pack:

```bash
for f in sites/*.yaml; do fmu site import "$f"; done
fmu site list
```

## Contributing a new adapter

1. Probe or capture a read-only JSON endpoint locally: `fmu headlessify probe https://example.com/api/items.json`
2. Export the secret-audited YAML: `fmu site export example-com -o sites/example.com.yaml`
3. Verify zero secrets or personal cookies/usernames, then open a PR against `sites/`. No CLA signature is required for PRs touching only `sites/*.yaml`.
