Chronos is a public infrastructure repository. All code, documentation, examples, workflows, and committed configuration must be safe for public disclosure.

- Never commit credentials, tokens, private keys, Terraform state, or sensitive plan output.
- Use placeholders for production-specific IP addresses, hostnames, bucket names, account identifiers, and credential references.
- Document provisioning and recovery procedures without exposing actual production values.
- Treat workflow logs, artifacts, pull requests, and commit history as publicly accessible.
- Never expose production secrets to untrusted code or pull requests.

## Git and GitHub Actions

- Chronos uses Git SHA-256. Full commit IDs are 64 hexadecimal characters. Use Git to resolve revisions and avoid hard-coded 40-character checks.
- For event-triggered checkouts of Chronos, set `GIT_DEFAULT_HASH: sha256` and omit `ref`. The pinned `actions/checkout` treats an explicit `ref: ${{ github.sha }}` as a branch or tag when the SHA is 64 characters long.
- Pin third-party actions to the full commit ID used by their own repository.
