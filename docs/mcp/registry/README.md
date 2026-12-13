# MCP Registry entry (draft)

`server.json` is a **draft**. It is not published. Publishing puts the server in the public
MCP Registry, so it happens only after the owner approves it.

## Before publishing

1. The release for the version in `server.json` exists, with `Elanero-<version>-x64.mcpb` attached.
2. Replace `fileSha256` with the SHA-256 of that exact bundle. Compute it from the downloaded
   release asset, not from a local build:

   ```sh
   sha256sum Elanero-<version>-x64.mcpb
   ```

3. Check that `version` and the `v<version>` in `identifier` match the release tag, and that the
   identifier contains "mcp".
4. Check the file against the current `server.schema.json` at the `$schema` URL. The schema version
   in this draft was not verified against the live registry (see the PR that added this file).

## Publishing (owner only)

1. Owner approval is given on GitHub (the M3.5 PR or issue #881). No agent or CI job publishes.
2. Install the Registry's publisher tool and log in with a GitHub account that can publish under
   `io.github.linguagraph`. The tool name (`mcp-publisher`) and its login flow are not verified in the
   design note; confirm them in the registry's own docs before running anything.
3. From this folder, run the publish command the docs give for `server.json`, for example
   `mcp-publisher publish`.
4. Check the entry on the registry site, then tick M3.5 in `docs/mcp/plan.md` in a separate PR.
