# spokares-static

The website of Spokane County ARES-ACS, <https://spokares.org/>: a static
site limited to content that changes about once a year.

- Every commit to `main` that passes the checks is published to
  <https://spokares.org/> (Verpex hosting, behind Cloudflare).
- To change content: [MAINTAINING.md](MAINTAINING.md).
- Design decisions: `docs/superpowers/specs/2026-11-14-stable-static-site-design.md`.

Built with Hugo 0.164.0 and Python 3 (standard library only). Build and
check everything with `site/tools/build.sh`; preview locally with
`hugo server --source site`.
