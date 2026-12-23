# telltale spec

This folder is the standard that every telltale package implements: the API, the data model and the rules for what may be stored. The Python and Node packages follow it, and the conformance suite checks that they do. If you change how telltale behaves, change the spec here first, then the packages.

The contract itself is in these files:

- [SPEC.md](SPEC.md): the rules, in prose. Other files cite its sections, as in "SPEC 6.1".
- [openapi.yaml](openapi.yaml): every path and shape of the API.
- [data-model.schema.json](data-model.schema.json): the stored records, as JSON Schema.
- [sql/](sql/): the reference tables for Postgres, MySQL and SQLite.

Three files are shared test cases rather than rules. The Python, Node and JavaScript tests all read them, so the ports stay the same case for case:

- `scrub_cases.json`: text in, scrubbed text out.
- `ua_cases.json`: request headers in, client label out.
- `probe_cases.json`: paths that count as probes from scanners, and paths that do not.

The [conformance suite](conformance/README.md) tests any implementation of the API from the outside, against a running server.
