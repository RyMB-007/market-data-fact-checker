# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the
project uses [Semantic Versioning](https://semver.org/): `v1.x.y` releases never break the
`@v1` contract (inputs, outputs, settings file, rule names).

## [Unreleased]

## [1.0.0] - 2027-01-01

First release.

### Added
- GitHub Action and `factcheck` CLI that check CSV, Parquet and JSON price datasets for
  outliers, gaps, format drift, corporate-action errors and rewritten history.
- Sticky PR comment, job summary, JSON report and line annotations.
- `.factcheck.yml` for per-dataset settings and documented exceptions.

[Unreleased]: https://github.com/RyMB-007/market-data-fact-checker/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/RyMB-007/market-data-fact-checker/releases/tag/v1.0.0
