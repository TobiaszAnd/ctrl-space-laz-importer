<img src="assets/ctrl-space-logo.png" alt="Ctrl+Space Architecture" width="160">

# Ctrl+Space Architecture is loading…
## Geoportal LAZ importer for Blender

[Polska instrukcja](README_PL.md)

Import Polish Geoportal LAS and LAZ point clouds into Blender. Work with multiple tiles, show or hide point classes, and adjust how the cloud looks in the viewport and final render.

**Public beta 1** · Blender 5.2 · Windows x64

Tobiasz Chwalibóg · Marcin Ciulkin

## Install

1. Download the ZIP from [Releases](https://github.com/TobiaszAnd/ctrl-space-laz-importer/releases).
2. In Blender, open **Edit → Preferences → Add-ons**, open the menu in the top right and choose **Install from Disk**.
3. Select the ZIP without extracting it and enable the add-on. Disable any older copy of the importer first.

## Import and explore

1. Choose **File → Import → Geoportal Point Cloud**, or open **N → LAZ** in the 3D View and click **Import LAS / LAZ**.
2. Select one or more files. Each tile is organized into collections by point class.
3. Open the **LAZ** panel to control cloud visibility and appearance.

Keep tiles in the same coordinate system to preserve their relative positions.

## Control the cloud

- **Layer visibility** — use **Classes across all tiles** to show or hide point classes such as ground, vegetation or buildings. To hide a collection in just one tile, use the Outliner.
- **Viewport [%]** and **Render [%]** set point density separately. Set Render to 0% to hide the cloud in the render.
- **Diameter [m]** adjusts point size.
- **Viewport shading** and **Render shading** control how scene lighting affects the cloud. Use Material Preview or Rendered view to see shading in the viewport.
- **Brightness**, **Contrast** and **Saturation** adjust RGB colors when available.

For large clouds, reduce viewport density. You can also switch to manual refresh and click **Apply** when ready.

## Coordinate systems

The importer has been tested with **LIDAR PL-EVRF2007-NH**. Compatibility with **LIDAR PL-KRON86-NH** is not guaranteed. If you need support for PL-KRON86-NH, [get in touch](https://www.instagram.com/ctrl.space.architecture/) with a sample or a description of your data.

## Updates and help

The add-on can notify you of new versions in Blender when online access is enabled. Use **About and support → Check for updates** to check manually.

For problems, choose **Report a bug** in Blender or [open an issue](https://github.com/TobiaszAnd/ctrl-space-laz-importer/issues).

## Support

If the importer saves you time, you can [buy us a coffee](https://buycoffee.to/ctrl.space.architecture). For studio-specific features or optimization, contact us on [Instagram](https://www.instagram.com/ctrl.space.architecture/) or [Facebook](https://www.facebook.com/ctrl.space.architecture/).

[YouTube](https://www.youtube.com/@CtrlSpaceArchitecture) · [License GPL v3 or later](LICENSE.txt)

Free to use, including in commercial projects.
