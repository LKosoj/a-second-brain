"""Prepare and validate a new PPTX without overwriting the draft."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree
from pptx import Presentation
from validation import PPTXSchemaValidator


def normalize(path):
    tree = etree.parse(path)
    root = tree.getroot()
    if path.name == "presentation.xml":
        # python-pptx creates the notes master relationship without listing it.
        notes = root.find("{*}notesMasterIdLst")
        master = root.find("{*}sldMasterIdLst")
        position = root.index(master) + 1 if master is not None else 0
        if notes is None:
            rels = etree.parse(path.parent / "_rels/presentation.xml.rels")
            r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
            rel = rels.find(f"{{*}}Relationship[@Type='{r}/notesMaster']")
            if rel is None:
                return
            ns = etree.QName(root).namespace
            notes = etree.Element(f"{{{ns}}}notesMasterIdLst")
            ref = etree.SubElement(notes, f"{{{ns}}}notesMasterId")
            ref.set(f"{{{r}}}id", rel.get("Id"))
        elif root.index(notes) == position:
            return
        else:
            # PptxGenJS can place the notes master after the slides.
            root.remove(notes)
        root.insert(position, notes)
    elif path.name == "[Content_Types].xml":
        missing = [
            part
            for part in root.findall("{*}Override")
            if part.get("PartName", "").startswith("/ppt/slideMasters/slideMaster")
            and not (path.parent / part.get("PartName")[1:]).exists()
        ]
        if not missing:
            return
        for part in missing:
            root.remove(part)
    else:
        # PowerPoint limits axis IDs to 2**31 - 1, even though XSD allows uint32.
        ns = {"c": "http://schemas.openxmlformats.org/drawingml/2006/chart"}
        axes = root.xpath("//c:axId | //c:crossAx", namespaces=ns)
        used = {int(axis.get("val")) for axis in axes}
        available = (i for i in range(1, 2**31) if i not in used)
        replacements = {
            value: next(available) for value in sorted(used) if not 0 <= value < 2**31
        }
        # PptxGenJS can emit a third, undefined axis on a 2D bar chart.
        defined = {
            a.get("val")
            for a in axes
            if a.tag.endswith("}axId") and a.getparent().tag.endswith("Ax")
        }
        changed = False
        for bar in root.xpath("//c:barChart", namespaces=ns):
            ids = bar.findall("{*}axId")
            if (
                len(ids) == 3
                and {a.get("val") for a in ids[:2]} == defined
                and ids[2].get("val") not in defined
            ):
                bar.remove(ids[2])
                changed = True
        if not replacements and not changed:
            return
        for axis in axes:
            value = int(axis.get("val"))
            if value in replacements:
                axis.set("val", str(replacements[value]))
    tree.write(path, encoding="UTF-8", xml_declaration=True, standalone=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("draft", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp, ZipFile(args.draft) as source:
        folder = Path(tmp) / "parts"
        source.extractall(folder)
        normalize(folder / "ppt/presentation.xml")
        normalize(folder / "[Content_Types].xml")
        for chart in (folder / "ppt/charts").glob("chart*.xml"):
            normalize(chart)
        if not PPTXSchemaValidator(folder, None).validate():
            raise SystemExit(1)
        result = Path(tmp) / "validated.pptx"
        with ZipFile(result, "w", ZIP_DEFLATED) as archive:
            for part in folder.rglob("*"):
                if part.is_file():
                    archive.write(part, part.relative_to(folder))
        print(f"Validated {len(Presentation(result).slides)} slides")
        with args.output.open("xb") as output:
            output.write(result.read_bytes())


if __name__ == "__main__":
    main()
