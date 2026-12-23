# PyInstaller recipe. Run build_app.bat in the project folder instead of calling this directly.
import os
from pathlib import Path

# Reading ultralytics during the build must not install extra packages or use the network.
os.environ["YOLO_AUTOINSTALL"] = "false"
os.environ["YOLO_OFFLINE"] = "true"

import torchvision
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

ROOT = Path(SPECPATH).parent

a = Analysis(
    [str(ROOT / "scripts" / "windows_app.py")],
    pathex=[str(ROOT)],
    # PyInstaller does not know this file name yet; without it every detection fails.
    binaries=[(str(Path(torchvision.__file__).parent / "_C_stable.pyd"), "torchvision")],
    datas=[
        (str(ROOT / "config" / "windows.yaml"), "config"),
        (str(ROOT / "backend" / "static"), "backend/static"),
        (str(ROOT / "data" / "models" / "yolo26n.pt"), "data/models"),
        (str(ROOT / "packaging" / "sensors.html"), "packaging"),
        (str(ROOT / "LICENSE"), "."),
        *collect_data_files("ultralytics", includes=["**/*.yaml"]),
        *copy_metadata("ultralytics"),
        *copy_metadata("torch"),
        *copy_metadata("torchvision"),
    ],
    hiddenimports=["ai_engine.main"],
    # Training, plotting, and data-table parts that detection never loads
    excludes=["polars", "_polars_runtime_32", "matplotlib", "tkinter", "IPython", "lap", "pytest", "tensorboard"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, exclude_binaries=True, name="EdgeSentinel", console=False, upx=False,
    icon=str(ROOT / "packaging" / "edgesentinel.ico"),
)
coll = COLLECT(exe, a.binaries, a.datas, name="EdgeSentinel", upx=False)
