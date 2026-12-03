"""Synthetic smoke test. Creates new local files only; no CAD/Office application calls."""
from importlib.metadata import version
from math import isclose
from pathlib import Path
from tempfile import mkdtemp

import ezdxf
import numpy as np
from docx import Document
from openpyxl import Workbook, load_workbook
from shapely.geometry import LineString


def require(condition, label):
    if not condition:
        raise RuntimeError(f"FAIL: {label}")
    print(f"PASS: {label}")


def main():
    for name in ("ezdxf", "numpy", "shapely", "python-docx", "openpyxl"):
        print(f"{name}=={version(name)}")
    start, end = (0, 0), (3, 4)
    length = float(np.linalg.norm(np.array(end) - np.array(start)))
    require(isclose(length, 5.0), "NumPy length = 5 m")
    require(isclose(LineString([start, end]).length, length), "Shapely length = 5 m")

    folder = Path(mkdtemp(prefix="cad-agent-smoke-", dir=Path.home()))
    print(f"Output directory: {folder}")
    dxf = folder / "test.dxf"
    drawing = ezdxf.new("R2013", units=6)  # metres
    drawing.layers.new("TEST_NETWORK")
    drawing.modelspace().add_line(start, end, dxfattribs={"layer": "TEST_NETWORK"})
    drawing.saveas(dxf)
    loaded = ezdxf.readfile(dxf)
    lines = list(loaded.modelspace().query('LINE[layer=="TEST_NETWORK"]'))
    require(len(lines) == 1 and loaded.units == 6 and
            isclose(lines[0].dxf.start.distance(lines[0].dxf.end), length) and
            not loaded.audit().errors, "DXF write/read and audit")

    docx = folder / "test.docx"
    heading = "Техническое испытание — вымышленные данные"
    doc = Document()
    doc.add_heading(heading, level=1)
    doc.add_paragraph(f"Длина условной линии: {length:g} м")
    doc.save(docx)
    read_doc = Document(docx)
    require([p.text for p in read_doc.paragraphs] ==
            [heading, "Длина условной линии: 5 м"], "DOCX write/read")

    xlsx = folder / "test.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "Тест"
    sheet.append(["Параметр", "Значение", "Единица"])
    sheet.append(["Длина условной линии", length, "м"])
    book.save(xlsx)
    book.close()
    read_book = load_workbook(xlsx, read_only=True, data_only=True)
    try:
        values = list(read_book["Тест"].values)
        require(values == [("Параметр", "Значение", "Единица"),
                           ("Длина условной линии", 5, "м")], "XLSX write/read")
    finally:
        read_book.close()
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
