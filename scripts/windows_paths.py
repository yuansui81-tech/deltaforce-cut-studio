"""Validate names shared by the scanner, published files and Jianying projects."""
import os
from pathlib import PureWindowsPath


def valid_folder_name(name):
    if not name.strip() or name.endswith((" ", ".")) or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name):
        return False
    if hasattr(os.path, "isreserved"):
        return not os.path.isreserved(name)
    return not PureWindowsPath(name).is_reserved()
