# connector mirror

this directory is a mirror of the live bidipoqo connector at
`~/workspace/custom-connectors/custom.bidipoqo/`, which is the
canonical location. the mirror exists so the code survives vm
replacement — the connector previously had no git home.

contents mirror the canonical layout:

- `bin/bidipoqo.py` — submit/status helper (local key-signed spool
  injection, `--type` flag included)
- `bin/payload_server.py` — loopback payload server (stdlib only)
- `CONNECTOR.md` — connector documentation
- `connector.yaml` — connector manifest

when the canonical connector changes, re-copy it here and commit.
