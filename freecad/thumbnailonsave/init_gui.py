# SPDX-License-Identifier: LGPL-2.1-or-later
"""GUI start-up hook. FreeCAD imports this when the GUI starts; no macro run is needed."""

try:
    from . import thumbsave
    thumbsave.start()
except Exception as exc:
    import FreeCAD
    FreeCAD.Console.PrintWarning("ThumbnailOnSave: not started (%r)\n" % (exc,))
