# Release checklist

- Update the manifest and branding version. Write one short sentence per language in release-notes.json describing what users can now do or what problem was fixed.
- Build and test the Blender ZIP. Publish a GitHub Release with a matching version tag and ZIP filename.
- Check that the Publish Blender update feed workflow succeeds and the download works. Keep only the newest release visible.

## Commit and release wording

Use short, user-facing descriptions in commit titles and release notes. Examples include "Make point classes easier to show and hide" and "Fix cloud visibility in renders". Keep implementation details in the commit body when needed.
