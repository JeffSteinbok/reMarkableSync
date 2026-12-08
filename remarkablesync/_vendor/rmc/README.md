# Vendored rmc SVG exporter

The SVG exporter and its writing tools come from
[rmc v0.3.0](https://github.com/ricklupton/rmc/tree/v0.3.0) at commit
`630f72e69b6537da989e26a694991d3e58181d18`, distributed under the MIT license in
this directory.

The only source changes redirect imports to the bundled rmscene. Bundling the
exporter lets reMarkableSync use rmscene 0.8.0 because the PyPI rmc release
requires rmscene below 0.7.
