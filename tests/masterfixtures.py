"""Small synthetic master files in the same layout as the CERATIZIT sources (invented articles, no prices kept)."""
import io

import openpyxl

SCD_HDR = ["ARTICLE NO", "DC", "SHANK", "OAL", "LCF", "LU", "L/D", "DESCRIPTION", "Type", "PRICE"]
SCD = {
    "WTX UNI 3": [("9000003000", 3, 6, 62, 20, 14, 3, "1A0047-03000.m7.3XD.140", "SH", 100),
                  ("9000003300", 3.3, 6, 62, 20, 14, 3, "1A0047-03300.m7.3XD.140", "SH", 100),
                  ("9000005000", 5, 6, 66, 28, 20, 3, "1A0047-05000.m7.3XD.140", "SH", 100),
                  ("9000006000", 6, 6, 66, 28, 20, 3, "1A0047-06000.m7.3XD.140", "SH", 100),
                  ("9000008000", 8, 8, 79, 41, 29, 3, "1A0047-08000.m7.3XD.140", "SH", 100),
                  ("9000010000", 10, 10, 89, 47, 35, 3, "1A0047-10000.m7.3XD.140", "SH", 100)],
    "WTX UNI 5 IK": [("9000103000", 3, 6, 66, 28, 23, 5, "1B0047-03000.m7.5XD.140", "SH", 120),
                     ("9000105000", 5, 6, 82, 44, 36, 5, "1B0047-05000.m7.5XD.140", "SH", 120),
                     ("9000106600", 6.6, 8, 91, 53, 44, 5, "1B0047-06600.m7.5XD.140", "SH", 120),
                     ("9000108000", 8, 8, 91, 53, 44, 5, "1B0047-08000.m7.5XD.140", "SH", 120)],
    "WTX Deep UNI 16": [("9000205000", 5, 6, 135, 92, 84, 16, "1B0052-05000.h7.16XD", "SH", 300)],
    "VA 3": [("9000303000", 3, 6, 62, 20, 14, 3, "WTX-VA.3,00.R.3D.HA", "SD", 100),
             ("9000305000", 5, 6, 66, 28, 20, 3, "WTX-VA.5,00.R.3D.HA", "SD", 100)],
    "WTX Micro Pilot": [("9000400800", 0.8, 1.7, 4, 55, 2, None, "1A0046-00800.m6", "SH", 50)],
    "WTX Finish BR 3": [("9000504000", 4, 6, 66, 24, 17, 3, "WTX-FINISH-BR.4H7.R.3D.IK.HA", "SH", 200)],
}
EM_HDR = ["Product Family", "Article No.", "Description", "DC", "APMAX", "OAL", "LH", "LPR", "SHANK", "Z",
          "List Price (₹)", "Existing Remarks", "Tool Type", "Geometry Note"]
EM = [
    ("Silverline", "5097406200", "SL.N.H-SA.6,0.35°.Z4.HA.K DPB72S", 6, 13, 57, "—", "—", 6, 4, 4000, "EDGE CHAMFER", "Standard", None),
    ("Silverline", "5097410200", "SL.N.H-SA.10,0.35°.Z4.HA.K DPB72S", 10, 22, 72, "—", "—", 10, 4, 6000, None, "Standard", None),
    ("Silverline", "5097410400", "SL.N.H-SA.10,0.35°.Z4.HA.EL DPB72S", 10, 40, 100, "—", "—", 10, 4, 9000, None, "Standard", None),
    ("Silverline", "5097412200", "SL.N.H-SA.12,0.35°.Z4.HA.K DPB72S", 12, 26, 83, "—", "—", 12, 4, 8000, None, "Standard", None),
    ("Silverline", "5097004205", "SL.N.H-SA.4,0.35°.Z4.R0,5.HA.L DPB72S", 4, 11, 57, "—", "—", 6, 4, 5000, None, "Bullnose endmill", "R0,5"),
    ("Silverline", "5097010210", "SL.N.H-SA.10,0.35°.Z4.R1,0.HA.L DPB72S", 10, 22, 72, "—", "—", 10, 4, 7000, None, "Bullnose endmill", "R1,0"),
    ("Silverline", "5096306200", "SL.N.RD.6,0.30°.Z2.HA.L DPB72S", 6, 10, 57, "—", "—", 6, 2, 5000, None, "Ballnose endmill", "Dia 6,0"),
    ("Silverline", "5097403200", "SL.N.H-SA.3,0.35°.Z4.HA.L9 DPB72S", 3, 6.5, 55, "—", "—", 6, 4, 3000, None, "Standard", None),
    ("S-Cut", "5252308200", "SC-UNI.H-SA.8,0.17°.Z4.HB.L DPC72S", 8, 21, 63, "—", "—", 8, 4, 5000, "S-CUT", "Standard", None),
    ("ISO S", "5303410015", "ISO-S.SA.10,0.35°.Z4.R1,5.HB.L DPX22S", 10, 22, 72, "—", "—", 10, 4, 9000, "ISO-S", "Bullnose endmill", "R1,5"),
    ("HCR", "5360374002", "HCR.SA.4,0.30°.Z4.R0,2.HA.L24 DPX62U", 4, 24, 4.5, "—", "—", 6, 4, 6000, "HCR", "Bullnose endmill", "R0,2"),
    ("Micro", "52802201", "N.SA.2,0.30°.Z2.HA.K4,4/50 DPA72S", 2, 4.4, 10, "—", "—", 6, 2, 5000, "MCL", "Standard", None),
    ("PCR UNI", "5261305000", "PCR-UNI.H-SA.5,0.36°.Z4.HB.K APA72S", 5, 9, 54, "—", "—", 6, 4, 6000, "PCR", "Standard", None),
]
SILVERLINE_TEXT = """SilverLine – End milling cutter – N
DC e8 APMX DN LH LPR OAL DCONMS h6 ZEFP
50 974 ...mm mm mm mm mm mm mm
3,0 6,5 2,8 9 19 55 6 4 5097403200
10,0 22 9,7 30 32 72 10 4 5097410200
10,0 40 42 100 10 4 5097410400
"""


def _xlsx(sheets: dict) -> bytes:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(list(r))
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def scd_xlsx() -> bytes:
    return _xlsx({k: [SCD_HDR] + v for k, v in SCD.items()})


def endmill_xlsx() -> bytes:
    return _xlsx({"Family Summary": [["CERATIZIT"]], "Unified Portfolio": [EM_HDR] + EM})


def advisor_xlsx() -> bytes:
    guide = [["SHEET 2 - ENDMILL APPLICATION GUIDE"], ["ISO group", "Operation", "1st choice family", "2nd choice family", "Note"]]
    for iso, rows in {"P": [("Peripheral", "S-Cut UNI  |  SilverLine", "S-Cut  |  CCR UNI"),
                            ("Full Slot", "S-Cut UNImax  |  S-Cut UNI", "SilverLine  |  PCR UNI"),
                            ("Helical Plunge", "PCR UNI  |  S-Cut UNI", "SilverLine"),
                            ("Plunge", "PCR UNI", "SilverLine"), ("3D Profile", "S-Cut UNI  |  SilverLine", "CCR UNI"),
                            ("Trochoidal", "CCR UNI", "S-Cut UNI"), ("Deburring", "SilverLine", "S-Cut UNI"),
                            ("Ramping", "PCR UNI", "SilverLine")],
                      "S": [("Peripheral", "ISO-S", "TCR"), ("Full Slot", "ISO-S", "TCR"), ("Helical Plunge", "ISO-S", "TCR"),
                            ("3D Profile", "ISO-S", "TCR")],
                      "H2": [("Peripheral", "HCR  |  CCR H", "-"), ("3D Profile", "HCR", "-")]}.items():
        for op, a, b in rows:
            guide.append([iso, op, a, b, None])
    guide += [["PART B - TOOL FAMILY MASTER"],
              ["Family", "Full designation", "Flutes", "Helix", "Grade", "USP", "P", "M", "K", "N", "S", "H1", "H2", "O", "Lifecycle"],
              ["SilverLine", "SilverLine (50973-50991)", "3-5", "35°", "DPB72S", "Workhorse", "●", "●", "●", "○", "○", None, None, None, "Current"]]
    params = [["SHEET 3"], ["Material", "ISO", "Application", "Tool family", "Dc", "Z", "Vc", "fz", "ap", "ae", "Coolant", "Confidence", "Source", "Note"],
              ["C45", "P", "Full Slot", "SilverLine", 20, 4, 220, 0.09, 20, 20, "Air", "Validated", "MTT-11649", "benchmark"],
              ["Chart", "P", "Trochoidal", "CCR UNI", "any", "-", "200-300", "0.1", "1.5xDc", "10%", "-", "Chart-fallback", "none", ""]]
    return _xlsx({"Application Guide": guide, "Parameters & Strategy": params})
