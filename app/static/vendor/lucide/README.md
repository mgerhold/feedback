# Lucide icons

Icons from [Lucide](https://lucide.dev), ISC license (see `LICENSE`), taken from the npm package
`lucide-static` version 1.83.0 (`icons/<name>.svg`). Only the icons the application uses are kept here.

The SVG shapes are embedded in `app/templates/components/icons.html` (macro `lucide`), which the
`icon()` macro in `app/templates/components/ui.html` uses. The files in this directory are the
originals for reference and updates; the browser never requests them. To add an icon, copy its SVG here
and add its shapes to `icons.html` under a name.
