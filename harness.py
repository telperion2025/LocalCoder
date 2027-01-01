#!/usr/bin/env python3
# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""LocalCoder launcher. The implementation lives in the localcoder
package; run this file to start the GUI."""
try:
    from localcoder.gui import main
except ImportError as exc:
    # tkinter missing must be named plainly, not as a raw ImportError
    # stack the user has to decode (2026-12-05 review, cycle 2)
    print("LocalCoder cannot start: its GUI needs tkinter, which this "
          "Python does not provide.")
    print(f"Details: {exc}")
    print("On Debian/Ubuntu: sudo apt install python3-tk")
    print("On macOS (python.org builds include it): reinstall Python.")
    raise SystemExit(1)

if __name__ == "__main__":
    main()
