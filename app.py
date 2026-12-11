import base64
import itertools
import json
import mimetypes
import os
import re
import sqlite3
import sys
import time
import unicodedata
import urllib.parse
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from capture_ocr import list_cameras, list_monitors, list_windows
from live_tracker import LiveBattleTracker

BASE_DIR = Path(__file__).resolve().parent
WORKSPACE_DIR = BASE_DIR.parent
DATA_DIR = BASE_DIR / "data"
STATIC_DIR = BASE_DIR / "static"
LOCAL_ICONS_DIR = DATA_DIR / "icons"
ICONS_DIR = WORKSPACE_DIR / "宝可梦冠军助手V6" / "web" / "icons"
DB_PATH = DATA_DIR / "battle_logger.db"
POKEDEX_PATH = DATA_DIR / "pokedex.json"

DEFAULT_PORT = 8765


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def norm_key(name: str) -> str:
    s = unicodedata.normalize("NFKC", (name or "").strip()).lower()
    return re.sub(r"[^a-z0-9\u4e00-\u9fff\u3040-\u30ff]", "", s)


def get_conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS my_parties (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                battle_format TEXT NOT NULL DEFAULT 'single',
                season TEXT NOT NULL DEFAULT 'Season 9',
                regulation TEXT NOT NULL DEFAULT 'Regulation M-C',
                pokemon_json TEXT NOT NULL DEFAULT '[]',
                raw_text TEXT NOT NULL DEFAULT '',
                strategy_notes TEXT NOT NULL DEFAULT '',
                is_active INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS opponent_teams (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                opponent_name TEXT NOT NULL DEFAULT '',
                battle_format TEXT NOT NULL DEFAULT 'single',
                season TEXT NOT NULL DEFAULT 'Season 9',
                regulation TEXT NOT NULL DEFAULT 'Regulation M-C',
                opponent_rating REAL,
                archetype TEXT NOT NULL DEFAULT '平衡',
                threat_level INTEGER NOT NULL DEFAULT 3,
                is_starred INTEGER NOT NULL DEFAULT 0,
                pokemon_json TEXT NOT NULL DEFAULT '[]',
                counter_notes TEXT NOT NULL DEFAULT '',
                tags_json TEXT NOT NULL DEFAULT '[]',
                raw_text TEXT NOT NULL DEFAULT '',
                encounter_count INTEGER NOT NULL DEFAULT 1,
                source_battle_id INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS battles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                battle_format TEXT NOT NULL DEFAULT 'single',
                season TEXT NOT NULL DEFAULT 'Season 9',
                regulation TEXT NOT NULL DEFAULT 'Regulation M-C',
                win_or_lose TEXT NOT NULL DEFAULT 'win',
                player_start_rating REAL,
                player_end_rating REAL,
                opponent_name TEXT NOT NULL DEFAULT '',
                opponent_rating REAL,
                my_party_id INTEGER,
                opponent_team_id INTEGER,
                your_team_json TEXT NOT NULL DEFAULT '[]',
                your_selected_json TEXT NOT NULL DEFAULT '[]',
                opponent_team_json TEXT NOT NULL DEFAULT '[]',
                opponent_selected_json TEXT NOT NULL DEFAULT '[]',
                opponent_revealed_json TEXT NOT NULL DEFAULT '{}',
                turns_json TEXT NOT NULL DEFAULT '[]',
                tags_json TEXT NOT NULL DEFAULT '[]',
                memo TEXT NOT NULL DEFAULT '',
                source_type TEXT NOT NULL DEFAULT 'manual',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (my_party_id) REFERENCES my_parties(id) ON DELETE SET NULL,
                FOREIGN KEY (opponent_team_id) REFERENCES opponent_teams(id) ON DELETE SET NULL
            );

            CREATE INDEX IF NOT EXISTS idx_battles_created ON battles(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_battles_format ON battles(battle_format);
            CREATE INDEX IF NOT EXISTS idx_opp_teams_updated ON opponent_teams(updated_at DESC);
            """
        )

        # Seed initial demo records ONLY if database is brand new
        b_cnt = conn.execute("SELECT COUNT(*) FROM battles").fetchone()[0]
        p_cnt = conn.execute("SELECT COUNT(*) FROM my_parties").fetchone()[0]
        o_cnt = conn.execute("SELECT COUNT(*) FROM opponent_teams").fetchone()[0]
        if b_cnt == 0 and p_cnt == 0 and o_cnt == 0:
            seed_demo_data(conn)


def seed_demo_data(conn: sqlite3.Connection) -> None:
    ts1 = "2026-12-09 20:15"
    ts2 = "2026-12-10 19:40"
    ts3 = "2026-12-10 21:10"

    my_party_mons = [
        {"species": "烈咬陆鲨", "item": "气势披带", "ability": "粗糙皮肤", "nature": "爽朗", "tera_type": "地面", "evs": "A252 / S252 / B4", "moves": ["地震", "逆鳞", "隐形岩", "剑舞"], "notes": "首发撒钉/破盾"},
        {"species": "钢铠鸦", "item": "凹凸头盔", "ability": "镜甲", "nature": "淘气", "tera_type": "水", "evs": "H252 / B252 / D4", "moves": ["勇鸟猛攻", "扑击", "羽栖", "急速折返"], "notes": "物盾中转"},
        {"species": "西狮海壬", "item": "突击背心", "ability": "湿润之声", "nature": "内敛", "tera_type": "草", "evs": "H252 / C252 / D4", "moves": ["泡影的咏叹调", "月亮之力", "冰冻光束", "水流喷射"], "notes": "特耐对攻"},
        {"species": "谜拟丘", "item": "生命宝珠", "ability": "画皮", "nature": "爽朗", "tera_type": "幽灵", "evs": "A252 / S252 / H4", "moves": ["剑舞", "暗影爪", "嬉闹", "影子偷袭"], "notes": "画皮兜底反杀"},
        {"species": "仆刀将军", "item": "黑色眼镜", "ability": "大将", "nature": "固执", "tera_type": "恶", "evs": "H252 / A252 / S4", "moves": ["仆刀", "突袭", "铁头", "剑舞"], "notes": "残局清场王牌"},
        {"species": "超级暴鲤龙", "item": "暴鲤龙进化石", "ability": "破格", "nature": "爽朗", "tera_type": "恶", "evs": "A252 / S252 / H4", "moves": ["龙之舞", "攀瀑", "咬碎", "挑衅"], "notes": "破受核心"},
    ]
    cur = conn.execute(
        """
        INSERT INTO my_parties (name, battle_format, season, regulation, pokemon_json, strategy_notes, is_active, created_at, updated_at)
        VALUES (?, 'single', 'Season 9', 'Regulation M-C', ?, ?, 1, ?, ?)
        """,
        (
            "冠军单打·龙钢妖平衡轴（示例）",
            json.dumps(my_party_mons, ensure_ascii=False),
            "烈咬陆鲨/西狮海壬抢节奏，钢铠鸦中转，仆刀将军与谜拟丘残局收割。",
            ts1,
            ts1,
        ),
    )
    party_id = cur.lastrowid

    opp1_mons = [
        {"species": "超级喷火龙Y", "item": "喷火龙进化石Y", "ability": "日照", "nature": "胆小", "tera_type": "火", "evs": "", "moves": ["日光束", "过热", "空气斩", "守住"], "notes": "晴天高爆发"},
        {"species": "妙蛙花", "item": "生命宝珠", "ability": "叶绿素", "nature": "内敛", "tera_type": "草", "evs": "", "moves": ["污泥炸弹", "能量球", "大地之力", "催眠粉"], "notes": "晴天叶绿素提速"},
        {"species": "快龙", "item": "厚底靴", "ability": "多重鳞片", "nature": "固执", "tera_type": "一般", "evs": "", "moves": ["神速", "龙之舞", "地震", "羽栖"], "notes": "常规神速龙舞"},
        {"species": "仆刀将军", "item": "吃剩的东西", "ability": "大将", "nature": "固执", "tera_type": "恶", "evs": "", "moves": ["突袭", "仆刀", "铁头", "剑舞"], "notes": "后排残局"},
        {"species": "洗翠大剑鬼", "item": "气势披带", "ability": "锋锐", "nature": "爽朗", "tera_type": "水", "evs": "", "moves": ["秘剑·千重涛", "贝壳刃", "圣剑", "水流喷射"], "notes": "首发撒菱"},
        {"species": "盐石巨灵", "item": "吃剩的东西", "ability": "洁净之盐", "nature": "慎重", "tera_type": "妖精", "evs": "", "moves": ["盐腌", "自我再生", "守住", "铁壁"], "notes": "消耗联防"},
    ]
    c1 = conn.execute(
        """
        INSERT INTO opponent_teams
        (name, opponent_name, battle_format, season, regulation, opponent_rating, archetype, threat_level, is_starred,
         pokemon_json, counter_notes, tags_json, encounter_count, created_at, updated_at)
        VALUES (?, ?, 'single', 'Season 9', 'Regulation M-C', 1742.5, '天气', 4, 1, ?, ?, ?, 2, ?, ?)
        """,
        (
            "喷Y晴天 + 快龙仆刀轴（示例）",
            "KantoSun_JP",
            json.dumps(opp1_mons, ensure_ascii=False),
            "优先用烈咬陆鲨撒隐形岩压喷Y血线；不要让西狮海壬直接吃妙蛙花污泥炸弹，留谜拟丘画皮反杀叶绿素。",
            json.dumps(["晴天", "高分段常见", "隐形岩有效"], ensure_ascii=False),
            ts1,
            ts3,
        ),
    )
    opp1_id = c1.lastrowid

    opp2_mons = [
        {"species": "超坏星", "item": "黑色污泥", "ability": "再生力", "nature": "大胆", "tera_type": "草", "evs": "", "moves": ["热水", "自我再生", "剧毒", "黑雾"], "notes": "经典物耐受"},
        {"species": "钢铠鸦", "item": "凹凸头盔", "ability": "压迫感", "nature": "淘气", "tera_type": "龙", "evs": "", "moves": ["铁壁", "扑击", "羽栖", "清除浓雾"], "notes": "铁壁扑击"},
        {"species": "幸福蛋", "item": "厚底靴", "ability": "自然回复", "nature": "温和", "tera_type": "恶", "evs": "", "moves": ["地球上投", "生蛋", "隐形岩", "电磁波"], "notes": "特耐盾"},
        {"species": "盐石巨灵", "item": "吃剩的东西", "ability": "洁净之盐", "nature": "慎重", "tera_type": "水", "evs": "", "moves": ["盐腌", "自我再生", "守住", "隐形岩"], "notes": "消耗核心"},
        {"species": "天蝎王", "item": "剧毒宝珠", "ability": "毒疗", "nature": "淘气", "tera_type": "水", "evs": "", "moves": ["守住", "替身", "地震", "拍落"], "notes": "毒疗消耗"},
        {"species": "多龙巴鲁托", "item": "讲究眼镜", "ability": "穿透", "nature": "胆小", "tera_type": "幽灵", "evs": "", "moves": ["暗影球", "流星群", "喷射火焰", "急速折返"], "notes": "高速游击"},
    ]
    c2 = conn.execute(
        """
        INSERT INTO opponent_teams
        (name, opponent_name, battle_format, season, regulation, opponent_rating, archetype, threat_level, is_starred,
         pokemon_json, counter_notes, tags_json, encounter_count, created_at, updated_at)
        VALUES (?, ?, 'single', 'Season 9', 'Regulation M-C', 1695.0, '受队', 5, 1, ?, ?, ?, 1, ?, ?)
        """,
        (
            "纯受循环 + 眼镜多龙（示例）",
            "StallMaster",
            json.dumps(opp2_mons, ensure_ascii=False),
            "必选超级暴鲤龙（破格+挑衅）破天蝎王与超坏星；注意多龙高速压制，保留仆刀将军突袭处理多龙。",
            json.dumps(["受队", "需要挑衅", "防盐腌"], ensure_ascii=False),
            ts2,
            ts2,
        ),
    )
    opp2_id = c2.lastrowid

    sample_battles = [
        (
            "single", "Season 9", "Regulation M-C", "win", 1680.0, 1696.4, "KantoSun_JP", 1742.5,
            party_id, opp1_id,
            ["烈咬陆鲨", "钢铠鸦", "西狮海壬", "谜拟丘", "仆刀将军", "超级暴鲤龙"],
            ["烈咬陆鲨", "谜拟丘", "仆刀将军"],
            ["超级喷火龙Y", "妙蛙花", "快龙", "仆刀将军", "洗翠大剑鬼", "盐石巨灵"],
            ["洗翠大剑鬼", "超级喷火龙Y", "快龙"],
            {"超级喷火龙Y": {"item": "喷火龙进化石Y", "moves": ["过热", "日光束"]}, "快龙": {"item": "厚底靴", "moves": ["神速", "龙之舞"]}},
            [
                {"turn": 1, "your_active": "烈咬陆鲨", "opp_active": "洗翠大剑鬼", "action": "烈咬陆鲨撒出隐形岩，吃秘剑保留气势披带", "fainted": ""},
                {"turn": 3, "your_active": "谜拟丘", "opp_active": "超级喷火龙Y", "action": "喷Y踩钉掉半血，谜拟丘画皮抗过热反杀", "fainted": "对手"},
                {"turn": 5, "your_active": "仆刀将军", "opp_active": "快龙", "action": "大将突袭二连收割快龙", "fainted": "对手"},
            ],
            ["示例对战", "顺风局"],
            "隐形岩对喷Y压制极大，首发烈咬陆鲨节奏完美。",
            ts1,
        ),
        (
            "single", "Season 9", "Regulation M-C", "lose", 1696.4, 1681.2, "StallMaster", 1695.0,
            party_id, opp2_id,
            ["烈咬陆鲨", "钢铠鸦", "西狮海壬", "谜拟丘", "仆刀将军", "超级暴鲤龙"],
            ["西狮海壬", "钢铠鸦", "仆刀将军"],
            ["超坏星", "钢铠鸦", "幸福蛋", "盐石巨灵", "天蝎王", "多龙巴鲁托"],
            ["天蝎王", "超坏星", "多龙巴鲁托"],
            {"天蝎王": {"item": "剧毒宝珠", "moves": ["守住", "替身", "拍落"]}, "多龙巴鲁托": {"item": "讲究眼镜", "moves": ["暗影球", "急速折返"]}},
            [
                {"turn": 1, "your_active": "西狮海壬", "opp_active": "天蝎王", "action": "天蝎王守住触发毒疗后换上超坏星", "fainted": ""},
                {"turn": 6, "your_active": "仆刀将军", "opp_active": "天蝎王", "action": "未选出超级暴鲤龙，被替身守住拖入消耗败北", "fainted": "己方"},
            ],
            ["示例对战", "选出失误"],
            "复盘：打纯受队必须选出带挑衅的超级暴鲤龙，不能只靠仆刀强拆。",
            ts2,
        ),
        (
            "single", "Season 9", "Regulation M-C", "win", 1681.2, 1698.8, "KantoSun_JP", 1751.0,
            party_id, opp1_id,
            ["烈咬陆鲨", "钢铠鸦", "西狮海壬", "谜拟丘", "仆刀将军", "超级暴鲤龙"],
            ["烈咬陆鲨", "西狮海壬", "仆刀将军"],
            ["超级喷火龙Y", "妙蛙花", "快龙", "仆刀将军", "洗翠大剑鬼", "盐石巨灵"],
            ["超级喷火龙Y", "妙蛙花", "仆刀将军"],
            {"妙蛙花": {"item": "生命宝珠", "moves": ["污泥炸弹", "大地之力"]}},
            [
                {"turn": 1, "your_active": "烈咬陆鲨", "opp_active": "超级喷火龙Y", "action": "对手直接喷Y首发，先撒钉后换西狮海壬吃招", "fainted": ""},
                {"turn": 6, "your_active": "仆刀将军", "opp_active": "仆刀将军", "action": "残局突袭猜拳获胜", "fainted": "对手"},
            ],
            ["示例对战", "二番战"],
            "二次遭遇同一晴天队，凭借数据库记录的配招提前防范了妙蛙花大地之力。",
            ts3,
        ),
    ]

    for row in sample_battles:
        conn.execute(
            """
            INSERT INTO battles (
                battle_format, season, regulation, win_or_lose,
                player_start_rating, player_end_rating, opponent_name, opponent_rating,
                my_party_id, opponent_team_id,
                your_team_json, your_selected_json, opponent_team_json, opponent_selected_json,
                opponent_revealed_json, turns_json, tags_json, memo, source_type, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'manual',?,?)
            """,
            (
                row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7],
                row[8], row[9],
                json.dumps(row[10], ensure_ascii=False),
                json.dumps(row[11], ensure_ascii=False),
                json.dumps(row[12], ensure_ascii=False),
                json.dumps(row[13], ensure_ascii=False),
                json.dumps(row[14], ensure_ascii=False),
                json.dumps(row[15], ensure_ascii=False),
                json.dumps(row[16], ensure_ascii=False),
                row[17], row[18], row[18],
            ),
        )


def parse_json_col(val: str, default):
    try:
        return json.loads(val) if val else default
    except Exception:
        return default


def serialize_battle(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "battle_format": row["battle_format"],
        "season": row["season"],
        "regulation": row["regulation"],
        "win_or_lose": row["win_or_lose"],
        "player_start_rating": row["player_start_rating"],
        "player_end_rating": row["player_end_rating"],
        "opponent_name": row["opponent_name"],
        "opponent_rating": row["opponent_rating"],
        "my_party_id": row["my_party_id"],
        "opponent_team_id": row["opponent_team_id"],
        "your_team": parse_json_col(row["your_team_json"], []),
        "your_selected": parse_json_col(row["your_selected_json"], []),
        "opponent_team": parse_json_col(row["opponent_team_json"], []),
        "opponent_selected": parse_json_col(row["opponent_selected_json"], []),
        "opponent_revealed": parse_json_col(row["opponent_revealed_json"], {}),
        "turns": parse_json_col(row["turns_json"], []),
        "tags": parse_json_col(row["tags_json"], []),
        "memo": row["memo"],
        "source_type": row["source_type"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def serialize_party(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "battle_format": row["battle_format"],
        "season": row["season"],
        "regulation": row["regulation"],
        "pokemon": parse_json_col(row["pokemon_json"], []),
        "raw_text": row["raw_text"],
        "strategy_notes": row["strategy_notes"],
        "is_active": bool(row["is_active"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def serialize_opp_team(row: sqlite3.Row, battle_stats: dict | None = None) -> dict:
    stats = battle_stats or {"battles": 0, "wins": 0, "losses": 0, "draws": 0}
    return {
        "id": row["id"],
        "name": row["name"],
        "opponent_name": row["opponent_name"],
        "battle_format": row["battle_format"],
        "season": row["season"],
        "regulation": row["regulation"],
        "opponent_rating": row["opponent_rating"],
        "archetype": row["archetype"],
        "threat_level": row["threat_level"],
        "is_starred": bool(row["is_starred"]),
        "pokemon": parse_json_col(row["pokemon_json"], []),
        "counter_notes": row["counter_notes"],
        "tags": parse_json_col(row["tags_json"], []),
        "raw_text": row["raw_text"],
        "encounter_count": row["encounter_count"],
        "source_battle_id": row["source_battle_id"],
        "battle_stats": stats,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def compute_opp_team_battle_stats(conn: sqlite3.Connection) -> dict[int, dict]:
    stats: dict[int, dict] = {}
    for row in conn.execute("SELECT opponent_team_id, win_or_lose FROM battles WHERE opponent_team_id IS NOT NULL"):
        oid = row["opponent_team_id"]
        st = stats.setdefault(oid, {"battles": 0, "wins": 0, "losses": 0, "draws": 0})
        st["battles"] += 1
        r = row["win_or_lose"]
        if r == "win":
            st["wins"] += 1
        elif r == "lose":
            st["losses"] += 1
        elif r == "draw":
            st["draws"] += 1
    return stats


def float_or_none(v):
    if v is None or str(v).strip() == "":
        return None
    try:
        return float(v)
    except Exception:
        return None


def upsert_opponent_team_from_battle(conn: sqlite3.Connection, battle_id: int, payload: dict) -> int:
    opp_team_names = [x.strip() for x in payload.get("opponent_team", []) if str(x).strip()]
    if not opp_team_names:
        opp_team_names = [x.strip() for x in payload.get("opponent_selected", []) if str(x).strip()]
    revealed = payload.get("opponent_revealed") or {}
    opp_name = (payload.get("opponent_name") or "").strip()
    fmt = payload.get("battle_format") or "single"
    season = payload.get("season") or "Season 9"
    reg = payload.get("regulation") or "Regulation M-C"
    opp_rating = float_or_none(payload.get("opponent_rating"))
    team_title = (payload.get("opponent_team_name") or "").strip()
    if not team_title:
        preview = " / ".join(opp_team_names[:3]) if opp_team_names else "未命名对手队"
        team_title = f"{opp_name} · {preview}" if opp_name else f"对手队伍 · {preview}"

    # Check if an existing opponent team matches exact same 6-set (or >=5 overlap with same format)
    target_set = {norm_key(x) for x in opp_team_names if x}
    matched_row = None
    if len(target_set) >= 3:
        for r in conn.execute("SELECT * FROM opponent_teams WHERE battle_format = ?", (fmt,)):
            mons = parse_json_col(r["pokemon_json"], [])
            s = {norm_key(m.get("species", "")) for m in mons if m.get("species")}
            if s and len(s & target_set) >= max(4, min(len(s), len(target_set))):
                matched_row = r
                break

    ts = now_iso()
    if matched_row:
        mons = parse_json_col(matched_row["pokemon_json"], [])
        by_key = {norm_key(m.get("species", "")): m for m in mons}
        for sp in opp_team_names:
            k = norm_key(sp)
            rev = revealed.get(sp) or {}
            if k in by_key:
                entry = by_key[k]
                if rev.get("item") and not entry.get("item"):
                    entry["item"] = rev["item"]
                if rev.get("ability") and not entry.get("ability"):
                    entry["ability"] = rev["ability"]
                if rev.get("tera_type") and not entry.get("tera_type"):
                    entry["tera_type"] = rev["tera_type"]
                if rev.get("moves"):
                    existing_moves = list(entry.get("moves") or [])
                    for mv in rev["moves"]:
                        if mv and mv not in existing_moves and len(existing_moves) < 4:
                            existing_moves.append(mv)
                    entry["moves"] = existing_moves
            elif len(mons) < 6:
                mons.append({
                    "species": sp,
                    "item": rev.get("item", ""),
                    "ability": rev.get("ability", ""),
                    "nature": rev.get("nature", ""),
                    "tera_type": rev.get("tera_type", ""),
                    "evs": rev.get("evs", ""),
                    "moves": list(rev.get("moves") or [])[:4],
                    "notes": "",
                })
        conn.execute(
            """
            UPDATE opponent_teams
            SET pokemon_json = ?, encounter_count = encounter_count + 1,
                opponent_rating = COALESCE(?, opponent_rating),
                opponent_name = CASE WHEN ? != '' THEN ? ELSE opponent_name END,
                updated_at = ?
            WHERE id = ?
            """,
            (json.dumps(mons, ensure_ascii=False), opp_rating, opp_name, opp_name, ts, matched_row["id"]),
        )
        conn.execute("UPDATE battles SET opponent_team_id = ? WHERE id = ?", (matched_row["id"], battle_id))
        return matched_row["id"]

    mons = []
    for sp in opp_team_names[:6]:
        rev = revealed.get(sp) or {}
        mons.append({
            "species": sp,
            "item": rev.get("item", ""),
            "ability": rev.get("ability", ""),
            "nature": rev.get("nature", ""),
            "tera_type": rev.get("tera_type", ""),
            "evs": rev.get("evs", ""),
            "moves": list(rev.get("moves") or [])[:4],
            "notes": "",
        })
    cur = conn.execute(
        """
        INSERT INTO opponent_teams (
            name, opponent_name, battle_format, season, regulation, opponent_rating,
            archetype, threat_level, is_starred, pokemon_json, counter_notes, tags_json,
            raw_text, encounter_count, source_battle_id, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,0,?,?,?,'',1,?,?,?)
        """,
        (
            team_title, opp_name, fmt, season, reg, opp_rating,
            payload.get("archetype") or "平衡",
            int(payload.get("threat_level") or 3),
            json.dumps(mons, ensure_ascii=False),
            (payload.get("counter_notes") or payload.get("memo") or "").strip(),
            json.dumps(payload.get("tags") or [], ensure_ascii=False),
            battle_id, ts, ts,
        ),
    )
    oid = cur.lastrowid
    conn.execute("UPDATE battles SET opponent_team_id = ? WHERE id = ?", (oid, battle_id))
    return oid


def insert_battle_record(body: dict) -> dict:
    ts = (body.get("created_at") or "").strip() or now_iso()
    upd = now_iso()
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO battles (
                battle_format, season, regulation, win_or_lose,
                player_start_rating, player_end_rating, opponent_name, opponent_rating,
                my_party_id, opponent_team_id,
                your_team_json, your_selected_json, opponent_team_json, opponent_selected_json,
                opponent_revealed_json, turns_json, tags_json, memo, source_type, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                body.get("battle_format") or "single",
                body.get("season") or "Season 9",
                body.get("regulation") or "Regulation M-C",
                body.get("win_or_lose") or "win",
                float_or_none(body.get("player_start_rating")),
                float_or_none(body.get("player_end_rating")),
                (body.get("opponent_name") or "").strip(),
                float_or_none(body.get("opponent_rating")),
                body.get("my_party_id") or None,
                body.get("opponent_team_id") or None,
                json.dumps(body.get("your_team") or [], ensure_ascii=False),
                json.dumps(body.get("your_selected") or [], ensure_ascii=False),
                json.dumps(body.get("opponent_team") or [], ensure_ascii=False),
                json.dumps(body.get("opponent_selected") or [], ensure_ascii=False),
                json.dumps(body.get("opponent_revealed") or {}, ensure_ascii=False),
                json.dumps(body.get("turns") or [], ensure_ascii=False),
                json.dumps(body.get("tags") or [], ensure_ascii=False),
                (body.get("memo") or "").strip(),
                body.get("source_type") or "manual",
                ts,
                upd,
            ),
        )
        bid = cur.lastrowid
        saved_opp_id = body.get("opponent_team_id") or None
        if body.get("save_opponent_to_db"):
            saved_opp_id = upsert_opponent_team_from_battle(conn, bid, body)
        row = conn.execute("SELECT * FROM battles WHERE id = ?", (bid,)).fetchone()
        out = serialize_battle(row)
        out["saved_opponent_team_id"] = saved_opp_id
    return out


def match_opponent_intelligence(query_mons: list[str], fmt: str = "") -> dict:
    clean_mons = [x.strip() for x in (query_mons or []) if str(x).strip()]
    qset = {norm_key(x) for x in clean_mons if x}
    if not qset:
        return {"saved_matches": [], "past_battles": []}

    with get_conn() as conn:
        stats_map = compute_opp_team_battle_stats(conn)
        saved_matches = []
        for r in conn.execute("SELECT * FROM opponent_teams"):
            if fmt in ("single", "double") and r["battle_format"] != fmt:
                continue
            mons = parse_json_col(r["pokemon_json"], [])
            mset = {norm_key(m.get("species", "")) for m in mons if m.get("species")}
            overlap = len(qset & mset)
            if overlap >= (2 if len(qset) >= 2 else 1):
                item = serialize_opp_team(r, stats_map.get(r["id"]))
                item["overlap"] = overlap
                saved_matches.append(item)
        saved_matches.sort(key=lambda x: (x["overlap"], x["threat_level"], x["encounter_count"]), reverse=True)

        past_battles = []
        for r in conn.execute("SELECT * FROM battles ORDER BY created_at DESC"):
            if fmt in ("single", "double") and r["battle_format"] != fmt:
                continue
            b = serialize_battle(r)
            bset = {norm_key(x) for x in b["opponent_team"] if x}
            overlap = len(qset & bset)
            if overlap >= (2 if len(qset) >= 2 else 1):
                b["overlap"] = overlap
                past_battles.append(b)
        past_battles.sort(key=lambda x: (x["overlap"], x["created_at"]), reverse=True)

    return {
        "saved_matches": saved_matches[:6],
        "past_battles": past_battles[:8],
    }


LIVE_TRACKER = LiveBattleTracker(
    pokedex_path=POKEDEX_PATH,
    commit_callback=insert_battle_record,
    match_callback=match_opponent_intelligence,
    templates_dir=DATA_DIR / "opp_templates",
    icons_dir=LOCAL_ICONS_DIR,
)


class BattleLoggerHandler(BaseHTTPRequestHandler):
    server_version = "PokeChampionsBattleLoggerCN/1.0"

    def log_message(self, fmt, *args):
        # Keep console concise
        pass

    def _send_json(self, data, status=HTTPStatus.OK):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(self, file_path: Path, cache_seconds: int = 0):
        if not file_path.exists() or not file_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        ctype, _ = mimetypes.guess_type(str(file_path))
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith(("text/", "application/javascript", "application/json")):
            ctype += "; charset=utf-8"
        data = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if cache_seconds > 0:
            self.send_header("Cache-Control", f"public, max-age={cache_seconds}")
        else:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path == "/" or path == "/index.html":
                return self._send_file(BASE_DIR / "index.html")
            if path.startswith("/static/"):
                rel = path[len("/static/"):].lstrip("/")
                target = (STATIC_DIR / rel).resolve()
                if not str(target).startswith(str(STATIC_DIR.resolve())):
                    return self.send_error(HTTPStatus.FORBIDDEN)
                return self._send_file(target)
            if path.startswith("/icons/"):
                rel = os.path.basename(path[len("/icons/"):])
                target = (LOCAL_ICONS_DIR / rel).resolve()
                if str(target).startswith(str(LOCAL_ICONS_DIR.resolve())) and target.exists():
                    return self._send_file(target, cache_seconds=86400)
                fallback = (ICONS_DIR / rel).resolve()
                if not str(fallback).startswith(str(ICONS_DIR.resolve())) or not fallback.exists():
                    return self.send_error(HTTPStatus.NOT_FOUND)
                return self._send_file(fallback, cache_seconds=86400)

            if path == "/api/pokedex":
                return self._send_file(POKEDEX_PATH, cache_seconds=3600)
            if path == "/api/dashboard":
                return self._handle_dashboard(qs)
            if path == "/api/battles":
                return self._handle_list_battles(qs)
            if re.fullmatch(r"/api/battles/\d+", path):
                bid = int(path.rsplit("/", 1)[1])
                return self._handle_get_battle(bid)
            if path == "/api/opponent-teams":
                return self._handle_list_opp_teams(qs)
            if re.fullmatch(r"/api/opponent-teams/\d+", path):
                oid = int(path.rsplit("/", 1)[1])
                return self._handle_get_opp_team(oid)
            if path == "/api/my-parties":
                return self._handle_list_parties()
            if path == "/api/analytics":
                return self._handle_analytics(qs)
            if path == "/api/export":
                return self._handle_export()
            if path == "/api/live/sources":
                return self._send_json({
                    "windows": list_windows(),
                    "monitors": list_monitors(),
                    "cameras": list_cameras(8, active_camera=LIVE_TRACKER.grabber.active_camera_info()),
                    "engine": {**LIVE_TRACKER.ocr.status(), "vit_model": LIVE_TRACKER.icon_matcher.model_status()},
                })
            if path == "/api/live/status":
                return self._send_json(LIVE_TRACKER.get_status())
            if path == "/api/live/frame.jpg":
                jpg = LIVE_TRACKER.get_preview_jpeg()
                if not jpg:
                    return self.send_error(HTTPStatus.NOT_FOUND, "No preview frame yet")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpg)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(jpg)
                return
            if path == "/api/live/stream.mjpg":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Pragma", "no-cache")
                self.end_headers()
                try:
                    while LIVE_TRACKER.running:
                        t0 = time.monotonic()
                        jpg = LIVE_TRACKER.grab_live_preview_jpeg(max_width=1280)
                        if jpg:
                            self.wfile.write(
                                b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                + str(len(jpg)).encode("ascii")
                                + b"\r\n\r\n"
                                + jpg
                                + b"\r\n"
                            )
                            self.wfile.flush()
                        pace = max(1.0 / 30.0, min(0.5, LIVE_TRACKER.interval_sec))
                        rem = pace - (time.monotonic() - t0)
                        if rem > 0.001:
                            time.sleep(rem)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                return

            return self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            return self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json_body()
            if path == "/api/battles":
                return self._handle_create_battle(body)
            if re.fullmatch(r"/api/battles/\d+/save-opponent-team", path):
                bid = int(path.split("/")[3])
                return self._handle_save_opp_from_battle(bid, body)
            if path == "/api/opponent-teams":
                return self._handle_create_opp_team(body)
            if path == "/api/opponent-teams/match":
                return self._handle_match_opp_team(body)
            if path == "/api/my-parties":
                return self._handle_create_party(body)
            if re.fullmatch(r"/api/my-parties/\d+/activate", path):
                pid = int(path.split("/")[3])
                return self._handle_activate_party(pid)
            if path == "/api/import":
                return self._handle_import(body)
            if path == "/api/live/start":
                return self._send_json(LIVE_TRACKER.start(body))
            if path == "/api/live/stop":
                return self._send_json(LIVE_TRACKER.stop())
            if path == "/api/live/config":
                return self._send_json(LIVE_TRACKER.update_config(body))
            if path == "/api/live/capture-once":
                return self._send_json(LIVE_TRACKER.capture_once(body))
            if path == "/api/live/upload-frame":
                b64 = body.get("image_base64") or ""
                if "," in b64:
                    b64 = b64.split(",", 1)[1]
                raw = base64.b64decode(b64)
                split_x = body.get("layout_split_x")
                return self._send_json(LIVE_TRACKER.process_image_bytes(raw, split_x=float(split_x) if split_x is not None else None))
            if path == "/api/live/commit":
                saved = LIVE_TRACKER.commit_now(body)
                return self._send_json({"ok": True, "battle": saved, "status": LIVE_TRACKER.get_status()})
            if path == "/api/live/reset":
                return self._send_json(LIVE_TRACKER.reset_battle())
            if path == "/api/live/stage":
                return self._send_json(LIVE_TRACKER.force_stage(body.get("stage") or "WAITING_FOR_MATCH"))
            if path == "/api/live/learn-slot":
                return self._send_json(LIVE_TRACKER.learn_opponent_slot(int(body.get("slot") or 0), body.get("species") or ""))

            return self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            return self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

    def do_PUT(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json_body()
            if re.fullmatch(r"/api/battles/\d+", path):
                bid = int(path.rsplit("/", 1)[1])
                return self._handle_update_battle(bid, body)
            if re.fullmatch(r"/api/opponent-teams/\d+", path):
                oid = int(path.rsplit("/", 1)[1])
                return self._handle_update_opp_team(oid, body)
            if re.fullmatch(r"/api/my-parties/\d+", path):
                pid = int(path.rsplit("/", 1)[1])
                return self._handle_update_party(pid, body)
            return self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            return self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if re.fullmatch(r"/api/battles/\d+", path):
                bid = int(path.rsplit("/", 1)[1])
                with get_conn() as conn:
                    conn.execute("DELETE FROM battles WHERE id = ?", (bid,))
                return self._send_json({"ok": True})
            if re.fullmatch(r"/api/opponent-teams/\d+", path):
                oid = int(path.rsplit("/", 1)[1])
                with get_conn() as conn:
                    conn.execute("DELETE FROM opponent_teams WHERE id = ?", (oid,))
                return self._send_json({"ok": True})
            if re.fullmatch(r"/api/my-parties/\d+", path):
                pid = int(path.rsplit("/", 1)[1])
                with get_conn() as conn:
                    conn.execute("DELETE FROM my_parties WHERE id = ?", (pid,))
                return self._send_json({"ok": True})
            return self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            return self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

    # ---------- Handlers ----------

    def _handle_dashboard(self, qs):
        fmt = (qs.get("format", [""])[0] or "").strip()
        with get_conn() as conn:
            sql = "SELECT * FROM battles"
            params = []
            if fmt in ("single", "double"):
                sql += " WHERE battle_format = ?"
                params.append(fmt)
            sql += " ORDER BY created_at ASC, id ASC"
            rows = conn.execute(sql, params).fetchall()
            opp_cnt = conn.execute("SELECT COUNT(*) FROM opponent_teams").fetchone()[0]
            party_cnt = conn.execute("SELECT COUNT(*) FROM my_parties").fetchone()[0]

        battles = [serialize_battle(r) for r in rows]
        wins = sum(1 for b in battles if b["win_or_lose"] == "win")
        losses = sum(1 for b in battles if b["win_or_lose"] == "lose")
        draws = sum(1 for b in battles if b["win_or_lose"] == "draw")
        decided = wins + losses
        win_rate = round(wins / decided * 100, 1) if decided > 0 else 0.0

        rating_history = []
        current_rating = None
        for idx, b in enumerate(battles, start=1):
            rval = b["player_end_rating"] if b["player_end_rating"] is not None else b["player_start_rating"]
            if rval is not None:
                current_rating = rval
                rating_history.append({
                    "index": idx,
                    "battle_id": b["id"],
                    "date": b["created_at"],
                    "rating": rval,
                    "result": b["win_or_lose"],
                    "opponent": b["opponent_name"],
                })

        streak_type, streak_len = "", 0
        for b in reversed(battles):
            r = b["win_or_lose"]
            if r not in ("win", "lose"):
                continue
            if not streak_type:
                streak_type = r
                streak_len = 1
            elif r == streak_type:
                streak_len += 1
            else:
                break

        self._send_json({
            "total_battles": len(battles),
            "wins": wins,
            "losses": losses,
            "draws": draws,
            "win_rate": win_rate,
            "current_rating": current_rating,
            "streak_type": streak_type,
            "streak_len": streak_len,
            "opponent_teams_count": opp_cnt,
            "my_parties_count": party_cnt,
            "rating_history": rating_history[-40:],
            "recent_battles": list(reversed(battles))[:8],
        })

    def _handle_list_battles(self, qs):
        fmt = (qs.get("format", [""])[0] or "").strip()
        result = (qs.get("result", [""])[0] or "").strip()
        q = (qs.get("q", [""])[0] or "").strip().lower()
        with get_conn() as conn:
            rows = conn.execute("SELECT * FROM battles ORDER BY created_at DESC, id DESC").fetchall()
        out = []
        for r in rows:
            b = serialize_battle(r)
            if fmt in ("single", "double") and b["battle_format"] != fmt:
                continue
            if result in ("win", "lose", "draw", "unknown") and b["win_or_lose"] != result:
                continue
            if q:
                blob = " ".join(
                    [b["opponent_name"], b["memo"], b["season"]]
                    + b["your_team"] + b["opponent_team"] + b["tags"]
                ).lower()
                if q not in blob:
                    continue
            out.append(b)
        self._send_json({"battles": out})

    def _handle_get_battle(self, bid: int):
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM battles WHERE id = ?", (bid,)).fetchone()
            if not row:
                return self._send_json({"error": "未找到该对战记录"}, HTTPStatus.NOT_FOUND)
            battle = serialize_battle(row)
            opp_team = None
            if battle["opponent_team_id"]:
                orow = conn.execute("SELECT * FROM opponent_teams WHERE id = ?", (battle["opponent_team_id"],)).fetchone()
                if orow:
                    opp_team = serialize_opp_team(orow)
            battle["linked_opponent_team"] = opp_team
        self._send_json(battle)

    def _handle_create_battle(self, body: dict):
        out = insert_battle_record(body)
        self._send_json(out, HTTPStatus.CREATED)

    def _handle_update_battle(self, bid: int, body: dict):
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM battles WHERE id = ?", (bid,)).fetchone()
            if not row:
                return self._send_json({"error": "未找到该对战记录"}, HTTPStatus.NOT_FOUND)
            conn.execute(
                """
                UPDATE battles SET
                    battle_format = ?, season = ?, regulation = ?, win_or_lose = ?,
                    player_start_rating = ?, player_end_rating = ?, opponent_name = ?, opponent_rating = ?,
                    your_team_json = ?, your_selected_json = ?, opponent_team_json = ?, opponent_selected_json = ?,
                    opponent_revealed_json = ?, turns_json = ?, tags_json = ?, memo = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    body.get("battle_format", row["battle_format"]),
                    body.get("season", row["season"]),
                    body.get("regulation", row["regulation"]),
                    body.get("win_or_lose", row["win_or_lose"]),
                    float_or_none(body.get("player_start_rating")) if "player_start_rating" in body else row["player_start_rating"],
                    float_or_none(body.get("player_end_rating")) if "player_end_rating" in body else row["player_end_rating"],
                    body.get("opponent_name", row["opponent_name"]),
                    float_or_none(body.get("opponent_rating")) if "opponent_rating" in body else row["opponent_rating"],
                    json.dumps(body["your_team"], ensure_ascii=False) if "your_team" in body else row["your_team_json"],
                    json.dumps(body["your_selected"], ensure_ascii=False) if "your_selected" in body else row["your_selected_json"],
                    json.dumps(body["opponent_team"], ensure_ascii=False) if "opponent_team" in body else row["opponent_team_json"],
                    json.dumps(body["opponent_selected"], ensure_ascii=False) if "opponent_selected" in body else row["opponent_selected_json"],
                    json.dumps(body["opponent_revealed"], ensure_ascii=False) if "opponent_revealed" in body else row["opponent_revealed_json"],
                    json.dumps(body["turns"], ensure_ascii=False) if "turns" in body else row["turns_json"],
                    json.dumps(body["tags"], ensure_ascii=False) if "tags" in body else row["tags_json"],
                    body.get("memo", row["memo"]),
                    now_iso(),
                    bid,
                ),
            )
            updated = conn.execute("SELECT * FROM battles WHERE id = ?", (bid,)).fetchone()
        self._send_json(serialize_battle(updated))

    def _handle_save_opp_from_battle(self, bid: int, body: dict):
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM battles WHERE id = ?", (bid,)).fetchone()
            if not row:
                return self._send_json({"error": "未找到该对战记录"}, HTTPStatus.NOT_FOUND)
            b = serialize_battle(row)
            merged = {
                "opponent_team": b["opponent_team"],
                "opponent_selected": b["opponent_selected"],
                "opponent_revealed": b["opponent_revealed"],
                "opponent_name": b["opponent_name"],
                "opponent_rating": b["opponent_rating"],
                "battle_format": b["battle_format"],
                "season": b["season"],
                "regulation": b["regulation"],
                "memo": b["memo"],
                "tags": b["tags"],
                **body,
            }
            oid = upsert_opponent_team_from_battle(conn, bid, merged)
            orow = conn.execute("SELECT * FROM opponent_teams WHERE id = ?", (oid,)).fetchone()
            stats = compute_opp_team_battle_stats(conn)
        self._send_json(serialize_opp_team(orow, stats.get(oid)))

    def _handle_list_opp_teams(self, qs):
        fmt = (qs.get("format", [""])[0] or "").strip()
        archetype = (qs.get("archetype", [""])[0] or "").strip()
        starred = (qs.get("starred", [""])[0] or "").strip()
        q = (qs.get("q", [""])[0] or "").strip().lower()
        with get_conn() as conn:
            rows = conn.execute("SELECT * FROM opponent_teams ORDER BY is_starred DESC, updated_at DESC, id DESC").fetchall()
            stats_map = compute_opp_team_battle_stats(conn)
        out = []
        for r in rows:
            item = serialize_opp_team(r, stats_map.get(r["id"]))
            if fmt in ("single", "double") and item["battle_format"] != fmt:
                continue
            if archetype and item["archetype"] != archetype:
                continue
            if starred == "1" and not item["is_starred"]:
                continue
            if q:
                mon_txt = " ".join(
                    " ".join([m.get("species", ""), m.get("item", ""), m.get("ability", ""), " ".join(m.get("moves") or [])])
                    for m in item["pokemon"]
                )
                blob = " ".join([item["name"], item["opponent_name"], item["archetype"], item["counter_notes"], mon_txt] + item["tags"]).lower()
                if q not in blob:
                    continue
            out.append(item)
        self._send_json({"teams": out})

    def _handle_get_opp_team(self, oid: int):
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM opponent_teams WHERE id = ?", (oid,)).fetchone()
            if not row:
                return self._send_json({"error": "未找到该对手队伍"}, HTTPStatus.NOT_FOUND)
            stats_map = compute_opp_team_battle_stats(conn)
            b_rows = conn.execute("SELECT * FROM battles WHERE opponent_team_id = ? ORDER BY created_at DESC", (oid,)).fetchall()
        data = serialize_opp_team(row, stats_map.get(oid))
        data["related_battles"] = [serialize_battle(b) for b in b_rows]
        self._send_json(data)

    def _handle_create_opp_team(self, body: dict):
        ts = now_iso()
        mons = body.get("pokemon") or []
        name = (body.get("name") or "").strip()
        if not name:
            sp_preview = " / ".join(m.get("species", "") for m in mons[:3] if m.get("species"))
            name = f"对手队伍 · {sp_preview}" if sp_preview else "未命名对手队伍"
        with get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO opponent_teams (
                    name, opponent_name, battle_format, season, regulation, opponent_rating,
                    archetype, threat_level, is_starred, pokemon_json, counter_notes,
                    tags_json, raw_text, encounter_count, source_battle_id, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    name,
                    (body.get("opponent_name") or "").strip(),
                    body.get("battle_format") or "single",
                    body.get("season") or "Season 9",
                    body.get("regulation") or "Regulation M-C",
                    float_or_none(body.get("opponent_rating")),
                    body.get("archetype") or "平衡",
                    int(body.get("threat_level") or 3),
                    1 if body.get("is_starred") else 0,
                    json.dumps(mons, ensure_ascii=False),
                    (body.get("counter_notes") or "").strip(),
                    json.dumps(body.get("tags") or [], ensure_ascii=False),
                    (body.get("raw_text") or "").strip(),
                    int(body.get("encounter_count") or 1),
                    body.get("source_battle_id") or None,
                    ts,
                    ts,
                ),
            )
            oid = cur.lastrowid
            row = conn.execute("SELECT * FROM opponent_teams WHERE id = ?", (oid,)).fetchone()
        self._send_json(serialize_opp_team(row), HTTPStatus.CREATED)

    def _handle_update_opp_team(self, oid: int, body: dict):
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM opponent_teams WHERE id = ?", (oid,)).fetchone()
            if not row:
                return self._send_json({"error": "未找到该对手队伍"}, HTTPStatus.NOT_FOUND)
            conn.execute(
                """
                UPDATE opponent_teams SET
                    name = ?, opponent_name = ?, battle_format = ?, season = ?, regulation = ?,
                    opponent_rating = ?, archetype = ?, threat_level = ?, is_starred = ?,
                    pokemon_json = ?, counter_notes = ?, tags_json = ?, raw_text = ?,
                    encounter_count = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    body.get("name", row["name"]),
                    body.get("opponent_name", row["opponent_name"]),
                    body.get("battle_format", row["battle_format"]),
                    body.get("season", row["season"]),
                    body.get("regulation", row["regulation"]),
                    float_or_none(body.get("opponent_rating")) if "opponent_rating" in body else row["opponent_rating"],
                    body.get("archetype", row["archetype"]),
                    int(body.get("threat_level", row["threat_level"])),
                    (1 if body["is_starred"] else 0) if "is_starred" in body else row["is_starred"],
                    json.dumps(body["pokemon"], ensure_ascii=False) if "pokemon" in body else row["pokemon_json"],
                    body.get("counter_notes", row["counter_notes"]),
                    json.dumps(body["tags"], ensure_ascii=False) if "tags" in body else row["tags_json"],
                    body.get("raw_text", row["raw_text"]),
                    int(body.get("encounter_count", row["encounter_count"])),
                    now_iso(),
                    oid,
                ),
            )
            updated = conn.execute("SELECT * FROM opponent_teams WHERE id = ?", (oid,)).fetchone()
            stats = compute_opp_team_battle_stats(conn)
        self._send_json(serialize_opp_team(updated, stats.get(oid)))

    def _handle_match_opp_team(self, body: dict):
        """Real-time opponent intelligence lookup across saved opponent_teams and historical battles."""
        res = match_opponent_intelligence(body.get("pokemon") or [], (body.get("battle_format") or "").strip())
        self._send_json(res)

    def _handle_list_parties(self):
        with get_conn() as conn:
            rows = conn.execute("SELECT * FROM my_parties ORDER BY is_active DESC, updated_at DESC").fetchall()
        self._send_json({"parties": [serialize_party(r) for r in rows]})

    def _handle_create_party(self, body: dict):
        ts = now_iso()
        is_active = 1 if body.get("is_active") else 0
        with get_conn() as conn:
            if is_active:
                conn.execute("UPDATE my_parties SET is_active = 0")
            cur = conn.execute(
                """
                INSERT INTO my_parties (name, battle_format, season, regulation, pokemon_json, raw_text, strategy_notes, is_active, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    (body.get("name") or "我的队伍").strip(),
                    body.get("battle_format") or "single",
                    body.get("season") or "Season 9",
                    body.get("regulation") or "Regulation M-C",
                    json.dumps(body.get("pokemon") or [], ensure_ascii=False),
                    body.get("raw_text") or "",
                    body.get("strategy_notes") or "",
                    is_active,
                    ts,
                    ts,
                ),
            )
            row = conn.execute("SELECT * FROM my_parties WHERE id = ?", (cur.lastrowid,)).fetchone()
        self._send_json(serialize_party(row), HTTPStatus.CREATED)

    def _handle_update_party(self, pid: int, body: dict):
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM my_parties WHERE id = ?", (pid,)).fetchone()
            if not row:
                return self._send_json({"error": "未找到该队伍"}, HTTPStatus.NOT_FOUND)
            if body.get("is_active"):
                conn.execute("UPDATE my_parties SET is_active = 0")
            conn.execute(
                """
                UPDATE my_parties SET
                    name = ?, battle_format = ?, season = ?, regulation = ?,
                    pokemon_json = ?, raw_text = ?, strategy_notes = ?, is_active = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    body.get("name", row["name"]),
                    body.get("battle_format", row["battle_format"]),
                    body.get("season", row["season"]),
                    body.get("regulation", row["regulation"]),
                    json.dumps(body["pokemon"], ensure_ascii=False) if "pokemon" in body else row["pokemon_json"],
                    body.get("raw_text", row["raw_text"]),
                    body.get("strategy_notes", row["strategy_notes"]),
                    (1 if body["is_active"] else 0) if "is_active" in body else row["is_active"],
                    now_iso(),
                    pid,
                ),
            )
            updated = conn.execute("SELECT * FROM my_parties WHERE id = ?", (pid,)).fetchone()
        self._send_json(serialize_party(updated))

    def _handle_activate_party(self, pid: int):
        with get_conn() as conn:
            conn.execute("UPDATE my_parties SET is_active = 0")
            conn.execute("UPDATE my_parties SET is_active = 1, updated_at = ? WHERE id = ?", (now_iso(), pid))
            row = conn.execute("SELECT * FROM my_parties WHERE id = ?", (pid,)).fetchone()
        if not row:
            return self._send_json({"error": "未找到该队伍"}, HTTPStatus.NOT_FOUND)
        self._send_json(serialize_party(row))

    def _handle_analytics(self, qs):
        fmt = (qs.get("format", [""])[0] or "").strip()
        with get_conn() as conn:
            sql = "SELECT * FROM battles"
            params = []
            if fmt in ("single", "double"):
                sql += " WHERE battle_format = ?"
                params.append(fmt)
            battles = [serialize_battle(r) for r in conn.execute(sql, params).fetchall()]
            opp_teams = [serialize_opp_team(r) for r in conn.execute("SELECT * FROM opponent_teams").fetchall()]

        your_stats = {}
        opp_stats = {}
        your_pair_stats = {}
        your_trio_stats = {}
        your_lead_stats = {}
        opp_team_pair_stats = {}
        opp_sel_pair_stats = {}
        move_counts = {}
        move_users = {}
        item_counts = {}

        total = len(battles)
        battles_with_your_sel = 0
        total_turns_sum = 0
        battles_with_turns = 0

        for b in battles:
            is_win = b["win_or_lose"] == "win"
            is_lose = b["win_or_lose"] == "lose"
            lead_n = 2 if b["battle_format"] == "double" else 1

            turns = b.get("turns") or []
            if turns:
                battles_with_turns += 1
                total_turns_sum += len(turns)

            your_sel = [sp for sp in dict.fromkeys(b["your_selected"]) if sp]
            if your_sel:
                battles_with_your_sel += 1

            for sp in set(b["your_team"]):
                st = your_stats.setdefault(sp, {"species": sp, "in_team": 0, "picked": 0, "lead": 0, "wins": 0, "losses": 0})
                st["in_team"] += 1
            for idx, sp in enumerate(your_sel):
                st = your_stats.setdefault(sp, {"species": sp, "in_team": 0, "picked": 0, "lead": 0, "wins": 0, "losses": 0})
                st["picked"] += 1
                if idx < lead_n:
                    st["lead"] += 1
                if is_win:
                    st["wins"] += 1
                elif is_lose:
                    st["losses"] += 1

            # 1) Your Lead combo (1 mon for singles, 2 mons for doubles)
            if len(your_sel) >= 1:
                lead_key = tuple(sorted(your_sel[:lead_n])) if lead_n > 1 and len(your_sel) >= lead_n else (your_sel[0],)
                ls = your_lead_stats.setdefault(lead_key, {"lead": list(lead_key), "count": 0, "wins": 0, "losses": 0})
                ls["count"] += 1
                if is_win:
                    ls["wins"] += 1
                elif is_lose:
                    ls["losses"] += 1

            # 2) Your Top 2-Pokemon Selected Core Pairs
            if len(your_sel) >= 2:
                for pair in itertools.combinations(sorted(your_sel), 2):
                    ps = your_pair_stats.setdefault(pair, {"pokemon": list(pair), "count": 0, "wins": 0, "losses": 0})
                    ps["count"] += 1
                    if is_win:
                        ps["wins"] += 1
                    elif is_lose:
                        ps["losses"] += 1

            # 3) Your Top 3-Pokemon Selected Trios
            if len(your_sel) >= 3:
                for trio in itertools.combinations(sorted(your_sel), 3):
                    ts = your_trio_stats.setdefault(trio, {"pokemon": list(trio), "count": 0, "wins": 0, "losses": 0})
                    ts["count"] += 1
                    if is_win:
                        ts["wins"] += 1
                    elif is_lose:
                        ts["losses"] += 1

            # Opponent single species & pairs
            opp_team_u = sorted({sp for sp in b["opponent_team"] if sp})
            opp_sel_u = sorted({sp for sp in b["opponent_selected"] if sp})

            for sp in opp_team_u:
                st = opp_stats.setdefault(sp, {"species": sp, "seen": 0, "picked": 0, "wins_vs": 0, "losses_vs": 0})
                st["seen"] += 1
                if is_win:
                    st["wins_vs"] += 1
                elif is_lose:
                    st["losses_vs"] += 1
            for sp in opp_sel_u:
                st = opp_stats.setdefault(sp, {"species": sp, "seen": 0, "picked": 0, "wins_vs": 0, "losses_vs": 0})
                st["picked"] += 1

            if len(opp_team_u) >= 2:
                for pair in itertools.combinations(opp_team_u, 2):
                    ps = opp_team_pair_stats.setdefault(pair, {"pokemon": list(pair), "count": 0, "wins_vs": 0, "losses_vs": 0})
                    ps["count"] += 1
                    if is_win:
                        ps["wins_vs"] += 1
                    elif is_lose:
                        ps["losses_vs"] += 1

            if len(opp_sel_u) >= 2:
                for pair in itertools.combinations(opp_sel_u, 2):
                    ps = opp_sel_pair_stats.setdefault(pair, {"pokemon": list(pair), "count": 0, "wins_vs": 0, "losses_vs": 0})
                    ps["count"] += 1
                    if is_win:
                        ps["wins_vs"] += 1
                    elif is_lose:
                        ps["losses_vs"] += 1

            # Revealed moves & items from battle logs
            for sp, info in (b.get("opponent_revealed") or {}).items():
                if not isinstance(info, dict):
                    continue
                it_name = (info.get("item") or "").strip()
                if it_name:
                    item_counts[it_name] = item_counts.get(it_name, 0) + 1
                for mv in info.get("moves") or []:
                    mv_c = (mv or "").strip()
                    if mv_c:
                        move_counts[mv_c] = move_counts.get(mv_c, 0) + 1
                        move_users.setdefault(mv_c, set()).add(sp)

        # Also incorporate moves/items stored in opponent_teams DB if battle reveals are sparse
        for t in opp_teams:
            if fmt in ("single", "double") and t["battle_format"] != fmt:
                continue
            for m in t.get("pokemon") or []:
                sp = (m.get("species") or "").strip()
                it_name = (m.get("item") or "").strip()
                if it_name:
                    item_counts[it_name] = item_counts.get(it_name, 0) + 1
                for mv in m.get("moves") or []:
                    mv_c = (mv or "").strip()
                    if mv_c:
                        move_counts[mv_c] = move_counts.get(mv_c, 0) + 1
                        if sp:
                            move_users.setdefault(mv_c, set()).add(sp)

        your_list = []
        for st in your_stats.values():
            dec = st["wins"] + st["losses"]
            st["pick_rate"] = round(st["picked"] / st["in_team"] * 100, 1) if st["in_team"] else 0.0
            st["win_rate"] = round(st["wins"] / dec * 100, 1) if dec else 0.0
            your_list.append(st)
        your_list.sort(key=lambda x: (x["picked"], x["win_rate"]), reverse=True)

        opp_list = []
        for st in opp_stats.values():
            dec = st["wins_vs"] + st["losses_vs"]
            st["seen_rate"] = round(st["seen"] / total * 100, 1) if total else 0.0
            st["win_rate_vs"] = round(st["wins_vs"] / dec * 100, 1) if dec else 0.0
            opp_list.append(st)
        opp_list.sort(key=lambda x: (x["seen"], -x["win_rate_vs"]), reverse=True)

        def finalize_combos(src_dict, denom, win_k="wins", lose_k="losses", rate_k="pick_rate", wr_k="win_rate", limit=12):
            arr = []
            for st in src_dict.values():
                dec = st[win_k] + st[lose_k]
                st[rate_k] = round(st["count"] / denom * 100, 1) if denom else 0.0
                st[wr_k] = round(st[win_k] / dec * 100, 1) if dec else 0.0
                arr.append(st)
            arr.sort(key=lambda x: (x["count"], x[wr_k]), reverse=True)
            return arr[:limit]

        your_top_pairs = finalize_combos(your_pair_stats, battles_with_your_sel or total, limit=12)
        your_top_trios = finalize_combos(your_trio_stats, battles_with_your_sel or total, limit=10)
        your_leads = finalize_combos(your_lead_stats, battles_with_your_sel or total, rate_k="lead_rate", limit=10)
        opp_top_pairs = finalize_combos(opp_team_pair_stats, total, win_k="wins_vs", lose_k="losses_vs", rate_k="seen_rate", wr_k="win_rate_vs", limit=12)
        opp_sel_pairs = finalize_combos(opp_sel_pair_stats, total, win_k="wins_vs", lose_k="losses_vs", rate_k="seen_rate", wr_k="win_rate_vs", limit=10)

        # Nemesis (lowest win rate vs opponent) & Favorable matchups (highest win rate vs opponent)
        min_dec = 2 if sum(1 for x in opp_list if (x["wins_vs"] + x["losses_vs"]) >= 2) >= 3 else 1
        decided_opps = [x for x in opp_list if (x["wins_vs"] + x["losses_vs"]) >= min_dec]
        nemesis_list = sorted(decided_opps, key=lambda x: (x["win_rate_vs"], -x["losses_vs"], -x["seen"]))[:6]
        favorable_list = sorted(decided_opps, key=lambda x: (-x["win_rate_vs"], -x["wins_vs"], -x["seen"]))[:6]

        top_moves = [
            {"move": mv, "count": cnt, "users": sorted(list(move_users.get(mv, set())))[:4]}
            for mv, cnt in sorted(move_counts.items(), key=lambda kv: kv[1], reverse=True)[:16]
        ]
        top_items = [
            {"item": it, "count": cnt}
            for it, cnt in sorted(item_counts.items(), key=lambda kv: kv[1], reverse=True)[:12]
        ]

        archetypes = {}
        for t in opp_teams:
            if fmt in ("single", "double") and t["battle_format"] != fmt:
                continue
            a = t["archetype"] or "其他"
            archetypes[a] = archetypes.get(a, 0) + 1

        self._send_json({
            "total_battles": total,
            "battles_with_selection": battles_with_your_sel,
            "avg_turns": round(total_turns_sum / battles_with_turns, 1) if battles_with_turns else 0.0,
            "your_top_pairs": your_top_pairs,
            "your_top_trios": your_top_trios,
            "your_leads": your_leads,
            "opp_top_pairs": opp_top_pairs,
            "opp_sel_pairs": opp_sel_pairs,
            "nemesis_pokemon": nemesis_list,
            "favorable_pokemon": favorable_list,
            "top_revealed_moves": top_moves,
            "top_revealed_items": top_items,
            "your_pokemon": your_list[:20],
            "opponent_pokemon": opp_list[:25],
            "archetype_counts": [{"archetype": k, "count": v} for k, v in sorted(archetypes.items(), key=lambda kv: kv[1], reverse=True)],
        })

    def _handle_export(self):
        with get_conn() as conn:
            stats = compute_opp_team_battle_stats(conn)
            payload = {
                "exported_at": now_iso(),
                "version": 1,
                "my_parties": [serialize_party(r) for r in conn.execute("SELECT * FROM my_parties")],
                "opponent_teams": [serialize_opp_team(r, stats.get(r["id"])) for r in conn.execute("SELECT * FROM opponent_teams")],
                "battles": [serialize_battle(r) for r in conn.execute("SELECT * FROM battles")],
            }
        self._send_json(payload)

    def _handle_import(self, body: dict):
        imported = {"my_parties": 0, "opponent_teams": 0, "battles": 0}
        ts = now_iso()
        with get_conn() as conn:
            for p in body.get("my_parties") or []:
                conn.execute(
                    """
                    INSERT INTO my_parties (name, battle_format, season, regulation, pokemon_json, raw_text, strategy_notes, is_active, created_at, updated_at)
                    VALUES (?,?,?,?,?,?,?,0,?,?)
                    """,
                    (
                        p.get("name") or "导入队伍",
                        p.get("battle_format") or "single",
                        p.get("season") or "Season 9",
                        p.get("regulation") or "Regulation M-C",
                        json.dumps(p.get("pokemon") or [], ensure_ascii=False),
                        p.get("raw_text") or "",
                        p.get("strategy_notes") or "",
                        p.get("created_at") or ts,
                        ts,
                    ),
                )
                imported["my_parties"] += 1
            for t in body.get("opponent_teams") or []:
                conn.execute(
                    """
                    INSERT INTO opponent_teams (
                        name, opponent_name, battle_format, season, regulation, opponent_rating,
                        archetype, threat_level, is_starred, pokemon_json, counter_notes,
                        tags_json, raw_text, encounter_count, created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        t.get("name") or "导入对手队伍",
                        t.get("opponent_name") or "",
                        t.get("battle_format") or "single",
                        t.get("season") or "Season 9",
                        t.get("regulation") or "Regulation M-C",
                        float_or_none(t.get("opponent_rating")),
                        t.get("archetype") or "平衡",
                        int(t.get("threat_level") or 3),
                        1 if t.get("is_starred") else 0,
                        json.dumps(t.get("pokemon") or [], ensure_ascii=False),
                        t.get("counter_notes") or "",
                        json.dumps(t.get("tags") or [], ensure_ascii=False),
                        t.get("raw_text") or "",
                        int(t.get("encounter_count") or 1),
                        t.get("created_at") or ts,
                        ts,
                    ),
                )
                imported["opponent_teams"] += 1
            for b in body.get("battles") or []:
                conn.execute(
                    """
                    INSERT INTO battles (
                        battle_format, season, regulation, win_or_lose,
                        player_start_rating, player_end_rating, opponent_name, opponent_rating,
                        your_team_json, your_selected_json, opponent_team_json, opponent_selected_json,
                        opponent_revealed_json, turns_json, tags_json, memo, source_type, created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'import',?,?)
                    """,
                    (
                        b.get("battle_format") or "single",
                        b.get("season") or "Season 9",
                        b.get("regulation") or "Regulation M-C",
                        b.get("win_or_lose") or "unknown",
                        float_or_none(b.get("player_start_rating")),
                        float_or_none(b.get("player_end_rating")),
                        b.get("opponent_name") or "",
                        float_or_none(b.get("opponent_rating")),
                        json.dumps(b.get("your_team") or [], ensure_ascii=False),
                        json.dumps(b.get("your_selected") or [], ensure_ascii=False),
                        json.dumps(b.get("opponent_team") or [], ensure_ascii=False),
                        json.dumps(b.get("opponent_selected") or [], ensure_ascii=False),
                        json.dumps(b.get("opponent_revealed") or {}, ensure_ascii=False),
                        json.dumps(b.get("turns") or [], ensure_ascii=False),
                        json.dumps(b.get("tags") or [], ensure_ascii=False),
                        b.get("memo") or "",
                        b.get("created_at") or ts,
                        ts,
                    ),
                )
                imported["battles"] += 1
        self._send_json({"ok": True, "imported": imported})


def main():
    init_db()
    port = int(os.environ.get("PORT", str(DEFAULT_PORT)))
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        port = int(sys.argv[1])
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), BattleLoggerHandler)
    except OSError as exc:
        print(f"提示：端口 {port} 已被现有对战记录仪占用（{exc}）。请直接访问 http://127.0.0.1:{port} 或先关闭旧的黑框窗口。", flush=True)
        return
    print(f"宝可梦 Champions 对战记录仪已启动: http://127.0.0.1:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
