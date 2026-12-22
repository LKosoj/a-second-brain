"""Native PowerPoint effects for new python-pptx slides."""

from pptx.oxml import parse_xml
from pptx.oxml.ns import nsdecls


def fade(slide):
    """Fade into this slide without setting an automatic advance time."""
    if slide.element.xpath(".//p:transition"):
        raise ValueError("Slide already has a transition")
    transition = parse_xml(
        f'<p:transition {nsdecls("p")} spd="fast"><p:fade/></p:transition>'
    )
    slide.element.insert_element_before(transition, "p:timing", "p:extLst")


def morph(slide):
    """Morph into this slide, falling back to fade in older viewers."""
    if slide.element.xpath(".//p:transition"):
        raise ValueError("Slide already has a transition")
    transition = parse_xml(f"""
    <mc:AlternateContent {nsdecls("p")}
        xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">
      <mc:Choice xmlns:p159="http://schemas.microsoft.com/office/powerpoint/2015/09/main"
                 Requires="p159">
        <p:transition spd="slow"><p159:morph option="byObject"/></p:transition>
      </mc:Choice>
      <mc:Fallback><p:transition spd="slow"><p:fade/></p:transition></mc:Fallback>
    </mc:AlternateContent>""")
    slide.element.insert_element_before(transition, "p:timing", "p:extLst")


def appear_series(slide, frame):
    """Reveal each data series of a native chart on a separate click."""
    if not frame.has_chart or frame.element not in {s.element for s in slide.shapes}:
        raise ValueError("Expected a chart frame on this slide")
    count = len(frame.chart.series)
    if not count:
        raise ValueError("Chart has no data series")
    _sequence(slide, [frame.shape_id] * count, by_series=True)


def appear(slide, *shapes):
    """Reveal each top-level shape or group on a separate click, in order."""
    members = {shape.element for shape in slide.shapes}
    ids = [shape.shape_id for shape in shapes]
    if not ids or len(set(ids)) != len(ids) or any(
        shape.element not in members for shape in shapes
    ):
        raise ValueError("Provide distinct shapes from this slide")
    _sequence(slide, ids)


def _sequence(slide, ids, by_series=False):
    if slide.element.xpath(".//p:timing"):
        raise ValueError("Slide already has timing or media controls")
    build = ""
    group = ""
    if by_series:
        group = 'grpId="0"'
        build = f"""
        <p:bldLst><p:bldGraphic spid="{ids[0]}" grpId="0">
          <p:bldSub><a:bldChart bld="series" animBg="0"/></p:bldSub>
        </p:bldGraphic></p:bldLst>"""
    steps = []
    for index, shape_id in enumerate(ids):
        start = 3 + 4 * index
        target = ""
        if by_series:
            target = (
                f'<p:graphicEl><a:chart bldStep="series" seriesIdx="{index}"/>'
                '</p:graphicEl>'
            )
        steps.append(f"""
        <p:par><p:cTn id="{start}" fill="hold">
          <p:stCondLst><p:cond delay="indefinite"/></p:stCondLst>
          <p:childTnLst><p:par><p:cTn id="{start+1}" fill="hold">
            <p:stCondLst><p:cond delay="0"/></p:stCondLst>
            <p:childTnLst><p:par>
              <p:cTn id="{start+2}" presetID="1" presetClass="entr" presetSubtype="0"
                     fill="hold" nodeType="clickEffect" {group}>
                <p:stCondLst><p:cond delay="0"/></p:stCondLst>
                <p:childTnLst><p:set><p:cBhvr>
                  <p:cTn id="{start+3}" dur="1" fill="hold">
                    <p:stCondLst><p:cond delay="0"/></p:stCondLst>
                  </p:cTn>
                  <p:tgtEl><p:spTgt spid="{shape_id}">{target}</p:spTgt></p:tgtEl>
                  <p:attrNameLst><p:attrName>style.visibility</p:attrName></p:attrNameLst>
                </p:cBhvr><p:to><p:strVal val="visible"/></p:to></p:set></p:childTnLst>
              </p:cTn>
            </p:par></p:childTnLst>
          </p:cTn></p:par></p:childTnLst>
        </p:cTn></p:par>""")
    timing = parse_xml(f"""
    <p:timing {nsdecls("p", "a")}><p:tnLst><p:par>
      <p:cTn id="1" dur="indefinite" restart="never" nodeType="tmRoot">
        <p:childTnLst><p:seq concurrent="1" nextAc="seek">
          <p:cTn id="2" dur="indefinite" nodeType="mainSeq">
            <p:childTnLst>{''.join(steps)}</p:childTnLst>
          </p:cTn>
          <p:prevCondLst><p:cond evt="onPrev" delay="0">
            <p:tgtEl><p:sldTgt/></p:tgtEl>
          </p:cond></p:prevCondLst>
          <p:nextCondLst><p:cond evt="onNext" delay="0">
            <p:tgtEl><p:sldTgt/></p:tgtEl>
          </p:cond></p:nextCondLst>
        </p:seq></p:childTnLst>
      </p:cTn>
    </p:par></p:tnLst>{build}</p:timing>""")
    slide.element.insert_element_before(timing, "p:extLst")
