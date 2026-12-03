from importlib.metadata import distribution
from pathlib import Path
import shutil
import sys

from PySide6.QtCore import qVersion


def main() -> None:
    bundle = Path(sys.argv[1])
    licenses = bundle / "licenses"
    licenses.mkdir(exist_ok=True)
    python_version = ".".join(map(str, sys.version_info[:3]))
    qt_version = qVersion()
    qt_series = qt_version.rsplit(".", 1)[0]
    pyside_version = distribution("PySide6").version
    versions = [
        f"CPython {python_version} - https://www.python.org/ftp/python/{python_version}/",
        f"Qt {qt_version} - https://download.qt.io/archive/qt/{qt_series}/{qt_version}/single/",
        f"Qt for Python {pyside_version} - https://code.qt.io/cgit/pyside/pyside-setup.git/tree/?h=v{pyside_version}",
    ]
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", licenses / "CPython.txt")

    for name in (
        "PySide6", "PySide6-Essentials", "PySide6-Addons", "shiboken6",
        "pyqtgraph", "numpy", "colorama", "PyInstaller",
    ):
        package = distribution(name)
        versions.append(f"{name} {package.version} - https://pypi.org/project/{name}/{package.version}/")
        for entry in package.files or ():
            folder, *relative = entry.parts
            if not folder.endswith(".dist-info") or not relative:
                continue
            if relative[0] == "licenses" or entry.name.upper().startswith(("LICENSE", "COPYING", "NOTICE")):
                target = licenses.joinpath(name, *relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(package.locate_file(entry), target)

    (bundle / "THIRD_PARTY_VERSIONS.txt").write_text("\n".join(versions) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
