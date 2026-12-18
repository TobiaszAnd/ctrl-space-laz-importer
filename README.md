<img src="assets/ctrl-space-logo.png" alt="Ctrl+Space Architecture logo" width="160">

# Ctrl+Space  Architecture is loading…
# Geoportal LAZ importer

[Polska instrukcja](README_PL.md)

**Beta · 1.0.0-beta.12**<br>
**Authors**<br>
Tobiasz Chwalibóg<br>
Marcin Ciulkin

A Blender extension built for LAS and LAZ point clouds from the Polish Geoportal. Compatibility with LAS/LAZ files from other sources may vary. We built it for our own projects and share it free of charge, including for commercial work.

## Installation

1. Download `ctrl_space_laz_importer-1.0.0-beta.12.zip` from **Releases**.
2. If you have an earlier standalone LAZ importer enabled, disable it in Preferences to avoid conflicting import operators.
3. In Blender, go to **Edit → Preferences → Add-ons**, open the menu in the upper-right corner, and choose **Install from Disk**.
4. Select the ZIP without extracting it and make sure the extension is enabled.

This beta targets Blender 5.2 on Windows x64. The ZIP includes laspy and lazrs, so installing from the downloaded package works offline.

## Language

The extension uses Polish when Blender's interface language is Polish and English otherwise. With automatic language selection enabled, Blender follows the system language. **Open README** in **About and support** opens the corresponding language version.

## Import a point cloud

1. Get your local `.laz` or `.las` files.
2. Choose **File → Import → Geoportal Point Cloud** or press **N** in the 3D View, open the **LAZ** tab, and click **Import LAS / LAZ**.
3. Select one or more files. Each file gets a collection organized by point classification. When the source includes RGB, the extension stores it in the `Col` attribute.
4. Use the **LAZ** tab to control class visibility, point size and color, and separate point densities for the viewport and final render.

The first file sets the local origin for subsequent imports. Prepare files in the same coordinate system to preserve the relative positions of multiple tiles.

For large datasets, start with one tile. If the viewport becomes slow, reduce **Viewport [%]** or switch to manual refresh. The full point cloud remains in the scene.

## Point display and shading

- **Viewport [%]** controls the display density while you work. **Render [%]** controls the density in the final render. Set **Render [%]** to 0% to hide the cloud from the render while keeping it visible in the viewport.
- After import, use **Viewport shading** and **Render shading** to control whether scene lighting affects the RGB colors. In the 3D View, use Material Preview or Rendered mode to see the effect.
- In manual refresh mode, click **Apply** after changing the density.

## Updates through Blender

Use **About and support → Technical help → Check for updates** to compare your installed version against the latest published release. The button also works with a ZIP installation and respects Blender’s online access setting. If access is disabled, use **Allow and check for updates** or enable **Preferences → System → Network → Allow Online Access**. If Blender was started with `--offline-mode`, restart it without that option to check inside Blender.

For update notifications, follow the [extension repository setup](https://tobiaszand.github.io/ctrl-space-laz-importer/) and install the extension from that repository. If you already installed the standalone ZIP, disable it before enabling the repository copy. Keep only one copy enabled.

## Bug reports

Click **Report a bug** in **About and support**, or use the button under **Import LAS / LAZ** after an import failure. Blender opens a public [GitHub Issues](https://github.com/TobiaszAnd/ctrl-space-laz-importer/issues) draft with basic diagnostics. Review the draft and submit it when ready. The extension prepares a local diagnostic report when it catches an error. **Include the latest session log** adds recent diagnostic events to the issue body. **Open diagnostic report** shows the full shareable report for the current session. Diagnostic reports exclude local paths, project file names and raw log messages.

Include your Blender version, the number and size of the input files, and the steps to reproduce the issue. The document icon next to **Import LAS / LAZ** opens the logs folder in Blender's extension user data. Check for local file paths before sharing a log.

## Support the project

The support invitation appears after the fifth successful import and at each multiple of 50 (50, 100, 150, and so on). It displays your total successful imports and offers **BuyCoffee.to** and **Not now**. An operation that imports at least one file counts once. The total is stored locally across Blender sessions.

If the importer saved you time on a project or visualization, you can buy us a virtual coffee. Your support helps us test larger point clouds, fix bugs, and publish updates.

[Buy us a coffee on BuyCoffee.to](https://buycoffee.to/ctrl.space.architecture)

For project-specific optimization, batch import automation, or a new feature for your studio, get in touch on Instagram or Facebook.

[YouTube](https://www.youtube.com/@CtrlSpaceArchitecture) · [Instagram](https://www.instagram.com/ctrl.space.architecture/) · [Facebook](https://www.facebook.com/ctrl.space.architecture/)

## License

The extension code is licensed under the [GNU GPL v3 or later](LICENSE.txt). The laspy and lazrs packages include their own license texts in their `.dist-info/licenses` directories. The Ctrl+Space Architecture logo identifies the authors and the project.

## Publishing an update

Build the ZIP and publish it as a GitHub Release with a matching tag, for example `v1.0.0-beta.12`. Attach `ctrl_space_laz_importer-1.0.0-beta.12.zip` before publishing. The **Publish Blender update feed** workflow publishes the highest available version to GitHub Pages, including betas.


### Update notifications

The importer checks for updates after Blender starts when online access is enabled. The update popup shows the English or Polish release summary and offers **Update now**, **Skip version**, and **Never show again**. Updating installs the verified package into the same Blender repository. You can still check manually from **About and support**. Failed network checks stay silent.

For each release, update the version and the one-sentence English and Polish descriptions in `release-notes.json` before building the ZIP. The publishing workflow copies these notes to the update feed.
