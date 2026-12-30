<img src="assets/ctrl-space-logo.png" alt="Ctrl+Space Architecture" width="160">

# Ctrl+Space Architecture is loading…
## Geoportal LAZ importer for Blender

[Polska instrukcja](README_PL.md)

Import Polish Geoportal LAS and LAZ point clouds into Blender. Work with multiple tiles, show or hide point classes, and adjust how the cloud looks in the viewport and final render.

**Public beta 2.1** · Blender 5.2 · Windows x64 and Linux x64

Tobiasz Chwalibóg · Marcin Ciulkin

## Install

1. Download the ZIP from [Releases](https://github.com/TobiaszAnd/ctrl-space-laz-importer/releases).
2. In Blender, open **Edit → Preferences → Add-ons**, open the menu in the top right and choose **Install from Disk**.
3. Select the ZIP without extracting it and enable the add-on. Disable any older copy of the importer first.

## Geoportal map

1. Open **N → LAZ → Get from Geoportal** in the 3D viewport to open the map inside Blender. No separate Geoportal browser session is needed.
2. Search for an address or town and press Enter. Zoom the map with the mouse wheel.
3. Select tiles on the map, choose the scan year and density, then click **Download & import**.

Downloads are cached locally. You can return to the 3D view while the files download in the background. The LAZ sidebar shows progress and the finished files are imported into the original scene. Enable Online Access in Blender preferences. The map searches both PL-EVRF2007-NH and PL-KRON86-NH data. Tiles imported into a scene must share a horizontal coordinate system and vertical datum; the importer does not transform heights between datums. For an older scene with an unknown CRS, start a new scene. Download speed depends on Geoportal; building large clouds may temporarily block the viewport.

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

The importer supports scans from both Geoportal catalogues, **LIDAR PL-EVRF2007-NH** and **LIDAR PL-KRON86-NH**. Import was tested with real data from both datums. Use a common horizontal coordinate system and vertical datum in each scene. The importer does not transform coordinates between systems.

## Updates and help

The add-on can notify you of new versions in Blender when online access is enabled. Use **About and support → Check for updates** to check manually.

For problems, choose **Report a bug** in Blender or [open an issue](https://github.com/TobiaszAnd/ctrl-space-laz-importer/issues).

## Support

If the importer saves you time, you can [buy us a coffee](https://buycoffee.to/ctrl.space.architecture). For studio-specific features or optimization, contact us on [Instagram](https://www.instagram.com/ctrl.space.architecture/) or [Facebook](https://www.facebook.com/ctrl.space.architecture/).

[YouTube](https://www.youtube.com/@CtrlSpaceArchitecture) · [License GPL v3 or later](LICENSE.txt)

Free to use, including in commercial projects.
