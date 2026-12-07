# ThumbnailOnSave

A FreeCAD add-on that writes a proper thumbnail into every `.FCStd` file when you save it.

FreeCAD’s built-in **Add thumbnail** option only captures the 3D view. If the file is a TechDraw drawing and the 3D body is hidden, the thumbnail comes out black or blank. This add-on fills `thumbnails/Thumbnail.png` itself:

- **Drawings** — the first TechDraw page (template and views) on a white background
- **Models** — an isometric, view-fit render on a white background

The rest of the file is left byte-identical, including the zip comment. Preferences are not changed. If the render fails the quality check, FreeCAD’s own thumbnail is left alone and one line is written to the Report view.

![Contact sheet of model and drawing thumbnails](docs/images/contact_sheet.png)

Left to right, top to bottom: a box model, the box drawing, a cylinder model, the cylinder drawing, and a document that has both a visible body and a TechDraw page (treated as a model).

## Requirements

- FreeCAD 1.1 or later (tested on FreeCAD 26.3, Qt6 / PySide6)
- No extra Python packages

## Install

**Later, from the Addon Manager** (once the add-on is listed): Tools → Addon Manager → search for *ThumbnailOnSave* → Install → restart FreeCAD.

**Until then, by hand:**

1. Close FreeCAD.
2. Copy the `ThumbnailOnSave` folder into your Mod directory:

   | System | Path |
   | --- | --- |
   | Windows (FreeCAD 26.3) | `%APPDATA%\FreeCAD\v26-3\Mod\` |
   | Windows (1.1 / older layout) | `%APPDATA%\FreeCAD\Mod\` |
   | Linux | `~/.local/share/FreeCAD/Mod/` |
   | macOS | `~/Library/Application Support/FreeCAD/Mod/` |

   You should end up with `…/Mod/ThumbnailOnSave/package.xml` and `…/Mod/ThumbnailOnSave/freecad/thumbnailonsave/`.
3. Start FreeCAD. There is nothing else to run.

## Use

Save any document as usual (Save, Save As, or Save a Copy). The thumbnail is updated after the save finishes.

A tick in **Tools → Auto thumbnails on save** turns the hook on or off. The same setting is the parameter

`BaseApp/Preferences/Mod/ThumbnailOnSave` → `Enabled` (bool, default on).

Two commands can be dragged onto a toolbar from Tools → Customize:

- `ThumbnailOnSave_Toggle`
- `ThumbnailOnSave_Now` — rewrite the thumbnail of the active document’s already-saved file, even if the toggle is off

## How a file is classified

A document is treated as a **drawing** if its file name contains `_drawing` (any case), or if it has a TechDraw page and no visible solid. Everything else is a **model**. If the first method produces a black or blank image, the other method is tried.

The thumbnail size follows Preferences → General → Document → thumbnail size (default 256). The image is 8-bit RGB with no alpha.

## Limitations

- A model needs an open 3D view. Drawings do not need their page tab open.
- If the Origin (axis cross) is visible in the 3D view, it appears in the model thumbnail. The add-on does not change object visibility in the document.
- TechDraw views that have not been recomputed render empty, the same as they do on the page.
- Explorer and other file managers cache thumbnails; a changed file usually refreshes on its own, but you may need to refresh the folder once.
- On Windows, if Explorer or a sync tool holds the `.FCStd` open, the rewrite is retried a few times and then left alone with a Report-view warning.

## Licence

- Code: [LGPL-2.1-or-later](LICENSE-Code)
- Icons and screenshots: [CC-BY-SA-4.0](LICENSE-Assets)

## Credits

Written by David Marshall. Tested on FreeCAD 26.3 (Windows and Linux).
