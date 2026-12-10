# spokares-static

A static version of spokares.org (Spokane County ARES-ACS): the same design
as the WordPress build, limited to content that changes about once a year.

- Every commit to `main` is published twice: a review preview on GitHub
  Pages at <https://seantmalone.github.io/spokares-static/>, and the real
  site on the Verpex host that will serve spokares.org once its DNS points
  there.
- To change content: [MAINTAINING.md](MAINTAINING.md).
- Design decisions: `docs/superpowers/specs/2026-11-14-stable-static-site-design.md`.

Built with Hugo 0.164.0 and Python 3 (standard library only). Build and
check everything with `site/tools/build.sh`; preview locally with
`hugo server --source site`.
