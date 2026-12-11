"""Tiny synthetic stand-ins for the Toolfinder pages and the Application Guide (no real data)."""
import json

DRILL_HTML = """<html><script>
const DATA = [{"n":"1060033000","d":3.3,"s":6.0,"o":62.0,"lc":20.0,"lu":14.0,"ld":3,"x":"WTX 3.3 3XD","tp":"SH","p":3257,"f":"WTX UNI","ik":0},
{"n":"1060033001","d":3.3,"s":6.0,"o":74.0,"lc":32.0,"lu":24.0,"ld":5,"x":"WTX 3.3 5XD","tp":"SH","p":3600,"f":"WTX UNI","ik":1},
{"n":"1060065000","d":6.5,"s":8.0,"o":79.0,"lc":36.0,"lu":28.0,"ld":3,"x":"WTX 6.5 3XD","tp":"SH","p":4100,"f":"WTX UNI","ik":1},
{"n":"1063032000","d":3.2,"s":6.0,"o":90.0,"lc":45.0,"lu":38.0,"ld":12,"x":"WTX Deep 3.2 12XD","tp":"SH","p":9000,"f":"WTX Deep UNI","ik":1},
{"n":"1065032000","d":3.2,"s":6.0,"o":57.0,"lc":12.0,"lu":8.0,"ld":2,"x":"WTX 180 3.2","tp":"SH","p":5000,"f":"WTX 180°","ik":1},
{"n":"1061065000","d":6.5,"s":8.0,"o":79.0,"lc":36.0,"lu":28.0,"ld":3,"x":"WTX VA 6.5","tp":"SH","p":4300,"f":"WTX VA","ik":1}];
const drillMaterialFamilyMap = {
  "General": { firstChoice: [], secondChoice: [], thirdChoice: [] },
  "M – Stainless Steel": { firstChoice: ['WTX VA'], secondChoice: ['WTX UNI'], thirdChoice: [] }
};
const APP_MODE_FAMILIES = { 'hfd': { label: 'High Feed Drilling', families: ['WTX Feed UNI'], badge: 'hfd' } };
</script></html>"""

ENDMILL_HTML = """<html><script>
const DATA = [{"f":"Silverline","d":6.0,"a":13.0,"o":57.0,"s":6.0,"z":4,"n":"50974060","x":"SC 6 Z4 VHVP","r":"SL","p":5100},
{"f":"Silverline","d":10.0,"a":22.0,"o":72.0,"s":10.0,"z":4,"n":"50974100","x":"SC 10 Z4 VHVP","r":"SL","p":7100},
{"f":"Silverline","d":10.0,"a":32.0,"o":100.0,"s":10.0,"z":4,"n":"50975100","x":"SC 10 Z4 VHVP long","r":"SL","p":9100},
{"f":"Silverline","d":4.0,"a":8.0,"o":57.0,"s":6.0,"z":6,"n":"50991040","x":"SC 4 Z6 finishing","r":"SL","p":5600},
{"f":"CCR UNI","d":6.0,"a":18.0,"o":63.0,"s":6.0,"z":6,"n":"53200060","x":"CCR UNI 6 Z6 R0,5","r":"CCR","p":6100},
{"f":"CCR VA","d":6.0,"a":18.0,"o":63.0,"s":6.0,"z":5,"n":"53210060","x":"CCR VA 6 Z5","r":"CCR","p":6300}];
const materialFamilyMap = {
  "General": { firstChoice: [], secondChoice: [], thirdChoice: [] },
  "P – Steel": { firstChoice: ["Silverline", "CCR UNI"], secondChoice: ["SCR"], thirdChoice: [] }
};
</script></html>"""

BUNDLE = {
    "subs": {"P.1.2": {"iso": "P", "Rm": 640, "kc11": 1700, "mc": 0.25},
             "M.1.1": {"iso": "M", "Rm": 610, "kc11": 1800, "mc": 0.21}},
    "vcenv": {"P.1.2": {"lo": 70, "hi": 200}},
    "cat": {"SilverLine · End mill": {"portfolio": "Silverline", "series": ["50974", "50975"],
                                      "len": {"std": {"P.1.2": {"vc": 180, "vcmin": 150, "vcmax": 210, "vcLong": 160, "apf": 1,
                                                                 "fz": {"6.0": [0.05, 0.04, 0.03], "10.0": [0.08, 0.064, 0.048]}}}}},
            "MonsterMill CCR-UNI · End mill": {"portfolio": "CCR UNI", "series": ["53200"],
                                               "len": {"std": {"P.1.2": {"vc": 250, "vcmin": 200, "vcmax": 300, "fz": {"6.0": [0.06, 0.05, 0.04]}}}}}},
    "seriesIndex": {"50974": [{"fam": "SilverLine · End mill", "lc": "std"}]},
    "famChoice": {"P – Steel": [["Silverline", "CCR UNI"], ["SCR"], []]},
    "troch": {"apMax": 2, "aeLo": 0.05, "aeHi": 0.2, "cutterMaxOfSlot": 0.7},
    "model": {"version": "CT-SCM test", "built": "2026-12-01", "bandMid": [0.15, 0.35, 0.8], "dcExp": 0.84},
    "mats": [["P", "P.1.2", "C45", "1.0503"]],
    "library": [
        {"id": "MTT-1", "src": "MTT", "vendor": "CERATIZIT", "iso": "P", "sub": "P.1.2", "regime": "Side milling",
         "fam": "Silverline", "portfolio": "Silverline", "art": "50974100", "D": "10", "Vc": "180", "fz": "0.06",
         "verdict": "Win", "notes": "Customer ACME paid 30 EUR per cutter", "mach": "DMG 1", "T": "120"},
        {"id": "MTT-2", "src": "MTT", "vendor": "Kennametal", "iso": "P", "sub": "P.1.2", "regime": "Side milling",
         "fam": "Kennametal Harvi", "portfolio": "Competitor / other", "art": "KC123", "D": "10", "Vc": "150",
         "verdict": "Reference (competitor)", "notes": "price 11 EUR"},
    ],
}
GUIDE_HTML = "<html><script>var B = " + json.dumps(BUNDLE) + ";\nfunction x(){}</script></html>"
