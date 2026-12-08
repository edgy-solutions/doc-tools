"""Build formula-omml.pptx: native equations and a typed formula, for the extraction fix.

    python make_formula_deck.py <out_dir>   # run through the doc-tools repo venv only

Test material only (synthetic, built here; no customer content). Content is
deterministic; BYTES are not (zip member timestamps), as with
tests/fixtures/training/make_decks.py.

Slides:
  1  Shape-level ``mc:AlternateContent``, the form PowerPoint writes for an
     equation: the Choice is the text box holding a label run and an ``a14:m``
     equation (E = mc^2, an ``m:sSup``); the Fallback is the same box drawn as a
     picture (``a:blipFill``) with its text blanked. python-pptx does not see the
     wrapper as a shape, so the label is lost with the equation.
     CASE "text box dropped".
  2  Paragraph-level ``mc:AlternateContent`` inside an ordinary text box: a label
     run, then the wrapper holding v = d/t (an ``m:f``) with a plain-run
     Fallback. The box and label survive; the equation does not.
     CASE "equation dropped".
  3  A typed formula whose exponent and subscript are raised and lowered runs
     (``baseline``): "E = mc" + sup "2", "H" + sub "2" + "O". Today it reads
     "E = mc2" and "H2O".
Slides 1 and 2 each carry a plain control sentence, which survives today.

The slide-1 form follows the OOXML / PowerPoint file format; it was not taken
from a PowerPoint-saved file (none is held).
"""
import copy
import io
import sys
from pathlib import Path

from lxml import etree
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

A = "http://schemas.openxmlformats.org/drawingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
A14 = "http://schemas.microsoft.com/office/drawing/2010/main"
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
BLANK = 6


def _mr(t: str) -> str:
    return (f'<m:r><a:rPr lang="en-US" i="1"><a:latin typeface="Cambria Math"/></a:rPr>'
            f'<m:t>{t}</m:t></m:r>')


def omml_e_mc2() -> str:
    return (f'<m:oMath xmlns:m="{M}" xmlns:a="{A}">{_mr("E")}{_mr("=")}{_mr("m")}'
            f'<m:sSup><m:e>{_mr("c")}</m:e><m:sup>{_mr("2")}</m:sup></m:sSup></m:oMath>')


def omml_v_d_over_t() -> str:
    return (f'<m:oMath xmlns:m="{M}" xmlns:a="{A}">{_mr("v")}{_mr("=")}'
            f'<m:f><m:num>{_mr("d")}</m:num><m:den>{_mr("t")}</m:den></m:f></m:oMath>')


def fallback_png(text: str) -> io.BytesIO:
    img = Image.new("RGB", (600, 90), "white")
    ImageDraw.Draw(img).text((10, 35), text, fill="black")
    out = io.BytesIO()
    img.save(out, format="PNG")
    out.seek(0)
    return out


def control(slide, text: str) -> None:
    slide.shapes.add_textbox(Inches(1), Inches(0.5), Inches(8), Inches(0.8)).text_frame.text = text


def slide_shape_level(prs) -> None:
    s = prs.slides.add_slide(prs.slide_layouts[BLANK])
    control(s, "Slide one control sentence.")
    box = s.shapes.add_textbox(Inches(1), Inches(2), Inches(8), Inches(1))
    box.text_frame.text = "Mass-energy relation: "
    sp = box._element
    tree = sp.getparent()

    choice_sp = copy.deepcopy(sp)
    choice_sp.find(f".//{{{A}}}p").append(
        etree.fromstring(f'<a14:m xmlns:a14="{A14}"><m:oMathPara xmlns:m="{M}">'
                         f'{omml_e_mc2()}</m:oMathPara></a14:m>'))

    _, rid = s.part.get_or_add_image_part(fallback_png("Mass-energy relation: E = mc^2"))
    fb_sp = copy.deepcopy(sp)
    spPr = fb_sp.find(f"{{http://schemas.openxmlformats.org/presentationml/2006/main}}spPr")
    for old in spPr.findall(f"{{{A}}}noFill"):
        spPr.remove(old)
    blip = etree.fromstring(
        f'<a:blipFill xmlns:a="{A}" xmlns:r="{R}"><a:blip r:embed="{rid}"/>'
        f'<a:stretch><a:fillRect/></a:stretch></a:blipFill>')
    geom = spPr.find(f"{{{A}}}prstGeom")
    geom.addnext(blip)
    for t in fb_sp.iter(f"{{{A}}}t"):
        t.text = " "

    ac = etree.Element(f"{{{MC}}}AlternateContent", nsmap={"mc": MC})
    ch = etree.SubElement(ac, f"{{{MC}}}Choice", nsmap={"a14": A14})
    ch.set("Requires", "a14")
    ch.append(choice_sp)
    etree.SubElement(ac, f"{{{MC}}}Fallback").append(fb_sp)
    sp.addprevious(ac)
    tree.remove(sp)


def slide_paragraph_level(prs) -> None:
    s = prs.slides.add_slide(prs.slide_layouts[BLANK])
    control(s, "Slide two control sentence.")
    box = s.shapes.add_textbox(Inches(1), Inches(2), Inches(8), Inches(1))
    box.text_frame.text = "Average speed: "
    box._element.find(f".//{{{A}}}p").append(etree.fromstring(
        f'<mc:AlternateContent xmlns:mc="{MC}" xmlns:a="{A}">'
        f'<mc:Choice xmlns:a14="{A14}" Requires="a14"><a14:m>'
        f'<m:oMathPara xmlns:m="{M}">{omml_v_d_over_t()}</m:oMathPara></a14:m></mc:Choice>'
        f'<mc:Fallback><a:r><a:rPr lang="en-US"/><a:t>v = d/t</a:t></a:r></mc:Fallback>'
        f'</mc:AlternateContent>'))


def slide_typed(prs) -> None:
    s = prs.slides.add_slide(prs.slide_layouts[BLANK])
    p = s.shapes.add_textbox(Inches(1), Inches(1), Inches(10), Inches(1)).text_frame.paragraphs[0]
    for text, baseline in (("E = mc", None), ("2", "30000"), ("; water is H", None),
                           ("2", "-25000"), ("O.", None)):
        r = p.add_run()
        r.text = text
        if baseline:
            r.font._rPr.set("baseline", baseline)


def main(out: Path) -> Path:
    prs = Presentation()
    prs.core_properties.title = "Formula extraction fixture"
    slide_shape_level(prs)
    slide_paragraph_level(prs)
    slide_typed(prs)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "formula-omml.pptx"
    prs.save(path)
    return path


if __name__ == "__main__":
    print(main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent))
