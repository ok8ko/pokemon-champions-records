import json
import os
import re
import zipfile
import xml.etree.ElementTree as ET

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WORKSPACE_DIR = os.path.dirname(BASE_DIR)
V6_HTML = os.path.join(WORKSPACE_DIR, "宝可梦冠军助手V6", "web", "index.html")
V6_ICON_MAP = os.path.join(WORKSPACE_DIR, "宝可梦冠军助手V6", "web", "icon-map.json")
ROLES_JSON = os.path.join(WORKSPACE_DIR, "宝可梦Champions_13类单打角色名单.json")
DEX_XLSX = os.path.join(WORKSPACE_DIR, "口袋图鉴_属性克制关系_特性修正123.xlsm")
if not os.path.exists(DEX_XLSX):
    DEX_XLSX = os.path.join(WORKSPACE_DIR, "口袋图鉴_属性克制关系_特性修正.xlsx")
DEX_1025_JSON = os.path.join(BASE_DIR, "data", "dex_1025.json")
OUT_JSON = os.path.join(BASE_DIR, "data", "pokedex.json")


def norm_id(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def extract_v6_tables():
    if not os.path.exists(V6_HTML):
        return {}, [], [], [], []
    txt = open(V6_HTML, encoding="utf-8").read()
    dec = json.JSONDecoder()
    tables = {}
    for var_name in ("P", "M", "A", "IT", "N"):
        m = re.search(r"(?:const\s+|,\s*)" + var_name + r"\s*=\s*\[", txt[:712000])
        if m:
            arr_pos = txt.index("[", m.start())
            arr, _ = dec.raw_decode(txt, arr_pos)
            tables[var_name] = arr
    return (
        tables.get("P", []),
        tables.get("M", []),
        tables.get("A", []),
        tables.get("IT", []),
        tables.get("N", []),
    )


def load_xlsx_species():
    """Also merge all 1,039 species from our workspace 口袋图鉴_属性克制关系_特性修正.xlsx."""
    if not os.path.exists(DEX_XLSX):
        return []
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    out = []
    with zipfile.ZipFile(DEX_XLSX, "r") as z:
        ss = ET.fromstring(z.read("xl/sharedStrings.xml"))
        strings = ["".join(si.itertext()) for si in ss.findall("m:si", ns)]
        s1 = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        for r in s1.findall(".//m:sheetData/m:row", ns)[1:]:
            rm = {}
            for c in r.findall("m:c", ns):
                col = "".join(ch for ch in c.attrib["r"] if ch.isalpha())
                if len(col) == 1 and col <= "N":
                    t = c.attrib.get("t", "")
                    v = c.find("m:v", ns)
                    val = v.text if (v is not None and v.text is not None) else ""
                    if t == "s" and val != "":
                        val = strings[int(val)]
                    rm[col] = val.strip()
            name = rm.get("B", "")
            if not name:
                continue
            types = [rm["C"]] + ([rm["D"]] if rm.get("D") else [])
            abilities = list(dict.fromkeys([rm.get(k, "") for k in ("E", "F", "G") if rm.get(k, "")]))
            out.append({
                "id": norm_id(name),
                "dex": rm.get("A", ""),
                "name": name,
                "types": types,
                "abilities": abilities,
            })
    return out


def main():
    p_list, m_list, a_list, it_list, n_list = extract_v6_tables()
    icon_map = json.load(open(V6_ICON_MAP, encoding="utf-8")) if os.path.exists(V6_ICON_MAP) else {}

    roles_zh = {}
    if os.path.exists(ROLES_JSON):
        rdata = json.load(open(ROLES_JSON, encoding="utf-8"))
        for role in rdata.get("roles", []):
            for pk in role.get("pokemon", []):
                roles_zh[norm_id(pk.get("name_en", ""))] = (pk.get("name_zh", ""), pk.get("name_ja", ""))

    merged = {}
    for p in p_list:
        pid = p["id"]
        icon_file = icon_map.get(pid, "")
        merged[pid] = {
            "id": pid,
            "name": p.get("name", ""),
            "nameZh": p.get("nameZh") or p.get("name", ""),
            "nameJa": p.get("nameJa") or "",
            "types": p.get("types", []),
            "abilities": p.get("abilities", []),
            "baseStats": p.get("baseStats", {}),
            "icon": f"/icons/{icon_file}" if icon_file else "",
        }

    dex_1025 = {}
    if os.path.exists(DEX_1025_JSON):
        for entry in json.load(open(DEX_1025_JSON, encoding="utf-8")):
            dex_1025[int(entry["dex"])] = entry

    # Supplement with any additional National Dex species from workspace xlsx + dex_1025.json
    for sp in load_xlsx_species():
        pid = sp["id"]
        if pid not in merged:
            dex_int_str = sp["dex"].split(".")[0]
            dex_num = int(dex_int_str) if dex_int_str.isdigit() else 0
            d1025 = dex_1025.get(dex_num, {})
            zh, ja = roles_zh.get(pid, ("", ""))
            zh = zh or d1025.get("zh", "")
            ja = ja or d1025.get("ja", "")
            icon_candidate = icon_map.get(pid) or (f"{dex_int_str}.png" if dex_int_str.isdigit() else "")
            icon_path = os.path.join(WORKSPACE_DIR, "宝可梦冠军助手V6", "web", "icons", icon_candidate)
            has_icon = bool(icon_candidate and os.path.exists(icon_path))
            merged[pid] = {
                "id": pid,
                "name": sp["name"],
                "nameZh": zh or sp["name"],
                "nameJa": ja,
                "types": sp["types"],
                "abilities": sp["abilities"],
                "baseStats": {},
                "icon": f"/icons/{icon_candidate}" if has_icon else "",
            }

    pokemon_out = sorted(merged.values(), key=lambda x: (0 if x["icon"] else 1, x["name"]))
    moves_out = [{"id": x["id"], "name": x["name"], "nameZh": x.get("nameZh", x["name"]), "nameJa": x.get("nameJa", ""), "type": x.get("type", "")} for x in m_list]
    abilities_out = [{"id": x["id"], "name": x["name"], "nameZh": x.get("nameZh", x["name"]), "nameJa": x.get("nameJa", "")} for x in a_list]
    items_out = [{"id": x["id"], "name": x["name"], "nameZh": x.get("nameZh", x["name"]), "nameJa": x.get("nameJa", "")} for x in it_list]
    natures_out = [{"name": x["name"], "nameZh": x.get("nameZh", x["name"]), "plus": x.get("plus"), "minus": x.get("minus")} for x in n_list]

    os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)
    payload = {
        "pokemon": pokemon_out,
        "moves": moves_out,
        "abilities": abilities_out,
        "items": items_out,
        "natures": natures_out,
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))

    print(
        f"Built {OUT_JSON}: pokemon={len(pokemon_out)} (V6={len(p_list)}), "
        f"moves={len(moves_out)}, abilities={len(abilities_out)}, "
        f"items={len(items_out)}, natures={len(natures_out)}"
    )


if __name__ == "__main__":
    main()
